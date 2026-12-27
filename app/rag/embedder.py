"""
BGE Embedder: generates vector embeddings for queries and documents.

Loads the configured SentenceTransformer artifact; quantization is not inferred
from a repository name.
"""

from __future__ import annotations

import logging
import asyncio
import importlib.metadata
import re
from threading import Lock
from typing import TYPE_CHECKING

from app.config import get_settings

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_SHARED_LOCK = Lock()
_SHARED_EMBEDDERS: dict[tuple[str, str | None, str, bool], "Embedder"] = {}


def _default_device() -> str:
    # Both API and research workers register document routes even for
    # public-only research. Load the runtime only for local embedding.
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def _resolve_query_instruction(model_name: str, configured: str = "") -> str:
    if configured:
        return configured
    lower = (model_name or "").lower()
    if "bge-m3" in lower:
        return ""
    if "e5-" in lower or "/e5" in lower:
        return "query: "
    if "bge-" in lower and "-zh" in lower:
        return "为这个句子生成表示以用于检索相关文章："
    if "bge-" in lower and "-en" in lower:
        return "Represent this sentence for searching relevant passages: "
    return ""


def get_shared_embedder(
    model_name: str | None = None,
    device: str | None = None,
    *,
    local_files_only: bool = False,
) -> "Embedder":
    """Return a process-wide cached Embedder to avoid repeated multi-GB model reloads."""
    settings = get_settings()
    resolved_model = model_name or settings.rag.embed_model
    resolved_revision = settings.rag.embed_revision
    resolved_device = device or _default_device()
    key = (resolved_model, resolved_revision, resolved_device, bool(local_files_only))
    with _SHARED_LOCK:
        inst = _SHARED_EMBEDDERS.get(key)
        if inst is None:
            inst = Embedder(model_name=resolved_model, device=resolved_device, local_files_only=local_files_only)
            _SHARED_EMBEDDERS[key] = inst
        return inst


class Embedder:
    """
    Generates vector embeddings using BGE / multilingual embedding models.

    Design decisions:
    - Lazy loading to avoid startup latency
    - Automatic device detection (CUDA/CPU)
    - Batch processing for document embedding with single-pass tokenization
    - Asymmetric query instruction prefix when appropriate
    - Explicit artifact revision and observed encoding metadata
    """

    def __init__(self, model_name: str | None = None, device: str | None = None, *, local_files_only: bool = False):
        settings = get_settings()
        self.model_name = model_name or settings.rag.embed_model
        self.revision = settings.rag.embed_revision
        self.query_instruction = _resolve_query_instruction(
            self.model_name, getattr(settings.rag, "embed_query_instruction", "") or ""
        )
        self.local_files_only = local_files_only
        self.device = device or _default_device()
        self._model: SentenceTransformer | None = None
        self._load_lock=Lock()
        self.last_profile:dict|None=None
        self.last_batch_coverage:list[dict]=[]
        logger.info(f"Embedder: using model={self.model_name}, device={self.device}")

    @property
    def model(self):
        with self._load_lock:
            if self._model is not None:return self._model
            try:
                from sentence_transformers import SentenceTransformer
            except ModuleNotFoundError as exc:
                raise ModuleNotFoundError(
                    "sentence_transformers is required to load the embedder model"
                ) from exc
            kwargs = {"device": self.device, "trust_remote_code": False, "local_files_only": self.local_files_only}
            if self.revision:
                kwargs["revision"] = self.revision
            self._model = SentenceTransformer(self.model_name, **kwargs)
            logger.info("Embedder: model loaded successfully")
        return self._model

    async def embed(self, text: str) -> list[float]:
        """
        Embed a single text query using asymmetric query instruction if applicable.
        """
        query_text = text or ""
        if self.query_instruction and not query_text.startswith(self.query_instruction):
            query_text = self.query_instruction + query_text
        return (await self.embed_batch([query_text]))[0]

    async def embed_batch(
        self,
        texts: list[str],
        batch_size: int = 32,
        *,
        compute_token_coverage: bool = False,
    ) -> list[list[float]]:
        """
        Embed multiple texts in batches without redundant full re-tokenization.
        """
        if not texts:
            self.last_batch_coverage=[]
            return []
        def encode():
            import torch
            from app.retrieval_features import identity,VERSION
            model=self.model
            vectors=model.encode(texts,batch_size=batch_size,normalize_embeddings=True,
                show_progress_bar=False,convert_to_numpy=True).tolist()
            default_prompt_name=getattr(model,'default_prompt_name',None)
            prompt=(getattr(model,'prompts',{}) or {}).get(default_prompt_name,'')
            profile={'schema_version':VERSION,'model':self.model_name,'requested_revision':self.revision,
                'dimension':len(vectors[0]),'normalization':'l2','encoder_method':'SentenceTransformer.encode',
                'sentence_transformers_version':importlib.metadata.version('sentence-transformers'),
                'torch_version':torch.__version__,'transformers_version':importlib.metadata.version('transformers'),
                'maximum_sequence_tokens':getattr(model,'max_seq_length',None),
                'default_prompt_name':default_prompt_name,'default_prompt_digest':identity(prompt),
                'model_reference_kind':'pinned_commit' if self.revision else 'unfrozen_reference',
                'quantization':'not_inferred_from_model_name'}
            profile['encoding_profile_id']=identity(profile)
            coverage=[]
            tokenizer=getattr(model,'tokenizer',None) if compute_token_coverage else None
            maximum=profile['maximum_sequence_tokens']
            for text in texts:
                if tokenizer is not None:
                    try:
                        tokens=tokenizer(prompt+text,add_special_tokens=True,truncation=False,return_attention_mask=False,return_token_type_ids=False)['input_ids']
                        token_count=len(tokens)
                        coverage.append({'input_characters':len(text),'input_tokens_with_default_prompt':token_count,
                            'maximum_sequence_tokens':maximum,'truncated':token_count>maximum if isinstance(maximum,int) else None,
                            'status':'tokenizer_length_observed',
                            'offset_semantics':'encoder_input_length_not_original_text_remapping'})
                    except (TypeError,ValueError,KeyError,AttributeError):
                        coverage.append({'input_characters':len(text),'status':'token_length_unknown','truncated':None})
                else:
                    est=self.estimate_tokens(prompt+text)
                    coverage.append({'input_characters':len(text),'estimated_tokens':est,
                        'maximum_sequence_tokens':maximum,'truncated':est>maximum if isinstance(maximum,int) else None,
                        'status':'estimated_single_pass_no_retokenize',
                        'offset_semantics':'encoder_input_length_not_original_text_remapping'})
            self.last_profile=profile;self.last_batch_coverage=coverage
            return vectors
        return await asyncio.to_thread(encode)

    @property
    def dimension(self) -> int:
        """Get the embedding dimension."""
        return self.model.get_sentence_embedding_dimension()

    def estimate_tokens(self, text: str) -> int:
        """Estimate token count accounting for CJK (~1.5 chars/token) vs Latin (~4 chars/token)."""
        if not text:
            return 0
        cjk_chars = len(_CJK_RE.findall(text))
        other_chars = len(text) - cjk_chars
        return max(1, int(round(cjk_chars / 1.5 + other_chars / 4.0)))
