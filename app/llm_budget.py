"""Root-derived model allowances at the provider boundary, with no prompt authority."""
from __future__ import annotations

import json
import math
import random
import ssl
import threading
import time
from uuid import uuid4
from types import SimpleNamespace
from typing import Any

from app.llm_usage import price_usage, usage_from_response
from app.workflow_errors import ExecutionBudgetExceeded, ExecutionControlSignal

# Agnes counts reasoning and visible text against the same completion limit.
# These bounds describe one model request, never the whole research job.
_AGNES_PRO_CONTEXT = 1_000_000
_AGNES_PRO_MAX_OUTPUT = 256_000
_REASONING_ATTEMPTS = 3
_REASONING_POLICY = 'agnes-pro-reasoning-v2'


def _reasoning_headroom(operation, requested, prompt_bound, source_count, calls, route, model,
                        review_claims=0):
    """Plan the first dispatch using only local workload metadata and settled usage."""
    floor = 16384
    # These are completion allowances, not billed tokens. One source can
    # require several cross-references in a full draft. A verification prompt
    # has fewer passages but much more reasoning per token of input.
    scale = 2
    source_allowance = 0
    if operation in {'long_editing', 'long_editing_repair'}:
        floor = 98304
        source_allowance = source_count * 1024
    elif operation == 'research_gap_review' or (operation == 'analysis' and requested >= 8192):
        floor = 49152
    elif operation == 'fact_review' and review_claims > 1:
        # The reviewer can divide independent judgments. Shared passages
        # increase prompt size without requiring a proportionally larger
        # verdict. Retain the ordinary four-claim floor, scaled for pairs.
        floor = 12288 * review_claims
    elif operation == 'fact_review':
        floor = 49152 if requested >= 1600 else floor
        scale = 6
    elif operation in {'long_evidence_comparison', 'publication_revision'}:
        floor = 32768
    workload = max(floor, requested + 12288, requested + scale * prompt_bound + source_allowance)

    # Keep near-size requests even when a different batch size changed the
    # visible answer allowance. Ignore other routes and concurrent reservations.
    def comparable(value, current):
        return type(value) is int and current <= value * 2 and value <= current * 2

    def route_key(info):
        return tuple((info or {}).get(key) for key in ('provider', 'route_id', 'model_revision', 'stage'))

    current_route = route_key(route)
    samples = []
    for previous in reversed(calls):
        if (previous.get('operation') != operation or previous.get('model') != model
                or previous.get('output_policy') != _REASONING_POLICY
                or previous.get('status') != 'settled' or previous.get('estimated') is not False
                or not previous.get('response_received') or (previous.get('provider_usage') or {}).get('usage_issues')
                or route_key(previous.get('routing')) != current_route
                or not comparable(previous.get('prompt_bound'), prompt_bound)
                or not comparable(previous.get('requested_output_tokens'), requested)
                or not comparable(previous['output_preflight']['source_count'], source_count)
                or previous['output_preflight'].get('review_claims', 0) != review_claims):
            continue
        if previous.get('finish_reason') == 'length':
            # A failed grouped response will be divided by the audit layer.
            # It is not a capacity sample for the next independent batch.
            if review_claims <= 1:
                samples.append(previous['output_cap'] * 2)
        elif previous.get('finish_reason') == 'stop':
            # The native completion count already includes hidden reasoning.
            samples.append(math.ceil(previous['completion_tokens'] * 1.25))
        if len(samples) == 16:
            break
    history = sorted(samples)[math.ceil(len(samples) * .9) - 1] if samples else 0
    return {'source_count': source_count, **({'review_claims': review_claims} if review_claims else {}),
            'workload_tokens': workload, 'history_samples': len(samples),
            'history_tokens': history, 'predicted_tokens': max(workload, history)}


class TokenBudgetExceeded(ExecutionBudgetExceeded):
    """Budget/model-admission stop signal; inherits BaseException via ExecutionControlSignal
    so generic `except RuntimeError:` blocks in tools/agents can never swallow it."""

    def __init__(self, reason: str = 'token_budget_exhausted'):
        super().__init__(reason)


def operation_dispatch_status(receipts: list[dict], content_unit_id: str) -> str | None:
    """Reduce this operation's receipt evidence without granting a replay.

    None means no matching receipt, not proof of non-dispatch. Any matching
    receipt not explicitly blocked before dispatch remains possibly dispatched.
    Callers retain their own saved-intent and paid-response recovery rules.
    """
    status = None
    for row in receipts:
        if row.get('content_unit_id') != content_unit_id:
            continue
        if row.get('status') != 'blocked_before_dispatch' and row.get('dispatch_status') != 'not_dispatched':
            return 'dispatch_attempted'
        status = 'not_dispatched'
    return status


def request_token_bound(messages: list[dict], **extra: Any) -> int:
    """Conservative dual-script token admission avoiding 3x-4x UTF-8 byte overestimation (WFL-13).

    English/ASCII averages ~3.8-4.0 chars/token (conservatively /3.2); CJK/non-ASCII
    averages ~0.7-1.1 tokens/char (conservatively *1.15). Never exceeds raw UTF-8 bytes.
    Multimodal calls require their own admission adapter before using this path.
    """
    for message in messages:
        if not isinstance(message.get('content'), (str, type(None))):
            raise TokenBudgetExceeded('unsupported_token_accounting_input')
    encoded = json.dumps({'messages': messages, **extra}, ensure_ascii=False)
    ascii_chars = sum(1 for ch in encoded if ord(ch) < 128)
    non_ascii_chars = len(encoded) - ascii_chars
    estimated = math.ceil(ascii_chars / 3.2 + non_ascii_chars * 1.15) + 128 + 32 * len(messages)
    byte_cap = len(encoded.encode('utf-8')) + 128 + 32 * len(messages)
    return max(64, min(estimated, byte_cap))


class ModelTokenBudget:
    def __init__(self, limit: int | None, *, audit_reserve: int = 0,
                 deadline: float | None = None, audit_seconds: float = 0):
        self.limit = None if limit is None else max(0, int(limit))
        self.audit_reserve = min(self.limit or 0, max(0, int(audit_reserve)))
        self.deadline = deadline
        self.audit_seconds = max(0, audit_seconds)
        self.initial_audit_reserve = self.audit_reserve
        self.initial_audit_seconds = self.audit_seconds
        self._audit_intervals: list[tuple[float, float]] = []
        self.calls: list[dict] = []
        self.spent = 0
        self.inflight = 0
        self.stop_reason: str | None = None
        self.context_limit: int | None = None
        self.upgrade_history:list[dict]=[]
        self.capability_upgrades:list[dict]=[]
        self.routing_decisions:list[dict]=[]
        self.phase_events:list[dict]=[]
        self.data_events:list[dict]=[]
        self.data_governance:dict|None=None
        from app.execution_control import current_control
        self.execution_control=current_control()
        self.stage=None
        self.skill_packet:dict|None=None
        self.skill_tracking=False
        self.skill_guidance=False
        self.resource_scheduler=None
        self.resource_scheduler_released=False
        self._lock = threading.Lock()

    def available(self, purpose: str = 'research') -> int:
        if self.limit is None:
            # A single input must still fit the provider. Before model routing,
            # use the largest context the route schema permits for one request.
            return self.context_limit or 2_000_000
        if self.resource_scheduler and not self.resource_scheduler_released:
            self.resource_scheduler(self)
        held = self.remaining_audit_tokens() if purpose != 'audit' else 0
        remaining=max(0, self.limit - self.spent - self.inflight - held)
        return min(remaining,self.context_limit) if self.context_limit else remaining

    def call_deadline(self, purpose: str) -> float | None:
        if self.resource_scheduler and not self.resource_scheduler_released:
            self.resource_scheduler(self)
        return None if self.deadline is None else self.deadline - (self.remaining_audit_seconds() if purpose != 'audit' else 0)

    def remaining_audit_tokens(self) -> int:
        accounted = sum(row['reserved_tokens'] if row['status']=='inflight' else row.get('total_tokens', 0)
                        for row in self.calls if row['purpose']=='audit')
        return max(0, self.audit_reserve-accounted)

    def remaining_audit_seconds(self) -> float:
        # Union actual audit intervals, including a dispatched call still in
        # flight. Concurrent audit calls must not double-spend wall time.
        now = time.monotonic()
        intervals = list(self._audit_intervals)
        for row in self.calls:
            start = row.get('started_monotonic')
            if row['purpose']=='audit' and row['status']=='inflight' and row.get('dispatch_status')=='dispatch_attempted' and start is not None:
                intervals.append((start, now))
        used, latest = 0.0, None
        for start, end in sorted(intervals):
            used += max(0.0, end-max(start, latest if latest is not None else start))
            latest = max(end, latest if latest is not None else end)
        return max(0.0, self.audit_seconds-used)

    def complete_audit(self,audit:dict) -> bool:
        """Release a finished phase's hold; never add allowance or move deadline."""
        if (not audit or audit.get('needs_review',True) or audit.get('audit_incomplete')
                or audit.get('budget_incomplete')):return False
        with self._lock:
            if self.inflight:return False
            if self.audit_reserve or self.audit_seconds:
                self.phase_events.append({'phase':'audit','status':'completed_reservation_released',
                    'released_tokens':self.remaining_audit_tokens(),'released_seconds':self.remaining_audit_seconds(),
                    'limit_unchanged':True,'original_deadline_unchanged':True})
                self.audit_reserve=0;self.audit_seconds=0
                self.resource_scheduler_released=True
        return True

    def reserve(self, request: dict, purpose: str, route: dict | None = None, *,
                reasoning_attempt: int = 0, previous_cap: int = 0, operation: str | None = None,
                source_count: int = 0, review_claims: int = 0) -> tuple[dict, dict]:
        if self.execution_control:self.execution_control.check()
        request = dict(request)
        if request.get('n', 1) != 1:
            raise TokenBudgetExceeded('unsupported_multiple_completions')
        prompt_bound = request_token_bound(request.get('messages') or [],
            **{key:request[key] for key in ('tools','response_format') if key in request})
        if route and route.get('context_tokens') and prompt_bound+int(request.get('max_tokens') or 1024)>route['context_tokens']:
            raise TokenBudgetExceeded('model_context_capability_exceeded')
        with self._lock:
            if self.stop_reason == 'provider_usage_exceeded_reservation':
                raise TokenBudgetExceeded(self.stop_reason)
            deadline = self.call_deadline(purpose)
            if deadline is not None and time.monotonic() >= deadline:
                self.stop_reason = 'model_time_reservation_exhausted'
                raise TokenBudgetExceeded(self.stop_reason)
            available = self.available(purpose)
            requested = int(request.get('max_tokens') or 1024)
            room = available - prompt_bound
            completion_cap = min(requested, room)
            if reasoning_attempt:
                context = min(_AGNES_PRO_CONTEXT, (route or {}).get('context_tokens') or _AGNES_PRO_CONTEXT)
                room = min(room, context - prompt_bound, _AGNES_PRO_MAX_OUTPUT)
                if requested > min(context - prompt_bound, _AGNES_PRO_MAX_OUTPUT):
                    raise TokenBudgetExceeded('model_context_capability_exceeded')
                # Keep the application's original visible-answer allowance.
                # For finite task budgets, ask for more only on actual truncation.
                forecast = _reasoning_headroom(operation, requested, prompt_bound, source_count,
                                               self.calls, route, request.get('model'), review_claims)
                initial = requested if self.limit is not None else forecast['predicted_tokens']
                target = previous_cap * 2 if previous_cap else initial
                completion_cap = min(room, target)
                forecast['decision'] = ('truncation_retry' if previous_cap else 'explicit_budget'
                                        if self.limit is not None else 'history'
                                        if forecast['history_tokens'] > forecast['workload_tokens'] else 'workload')
                forecast['clamped'] = completion_cap < target
                if previous_cap and completion_cap <= previous_cap:
                    raise TokenBudgetExceeded('model_output_limit')
            minimum_output = min(int(request.get('max_tokens') or 1024),128 if purpose == 'audit' else 1024)
            if completion_cap < minimum_output:
                self.stop_reason = 'token_budget_exhausted'
                raise TokenBudgetExceeded(self.stop_reason)
            request['max_tokens'] = completion_cap
            reservation = prompt_bound + completion_cap
            self.inflight += reservation
            record = {'call_id':str(uuid4()),'started_monotonic':time.monotonic(),
                'purpose':purpose, 'model':request.get('model'), 'prompt_bound':prompt_bound,
                'agent':self.stage,'output_cap':completion_cap,'reserved_tokens':reservation,'status':'inflight',
                'dispatch_status':'admitted_possible_dispatch'}
            if self.skill_tracking:record['skill_tracking_version']='adrs-method-use-v1'
            if reasoning_attempt:
                record.update(output_policy=_REASONING_POLICY, output_attempt=reasoning_attempt,
                              output_preflight=forecast, requested_output_tokens=requested)
            if route:record['routing']=dict(route)
            price=(route or {}).get('price') or {}
            input_rates=[price.get(key) for key in ('input_per_million','cache_read_per_million','cache_write_per_million')]
            input_rates.extend((price.get('cache_write_per_million_by_ttl') or {}).values())
            input_bound_rate=max((value for value in input_rates if isinstance(value,(int,float))),default=0)
            record['reserved_known_cost_usd']=(prompt_bound*input_bound_rate+completion_cap*price['output_per_million'])/1000000 if (
                price.get('source') and price.get('input_per_million') is not None and price.get('output_per_million') is not None) else None
            self.calls.append(record)
        return request, record

    def reject_before_dispatch(self,record,reason):
        with self._lock:
            if record.get('status')!='inflight':return
            self.inflight-=record['reserved_tokens']
            started=record.pop('started_monotonic',None)
            record.update(status='blocked_before_dispatch',dispatch_status='not_dispatched',reason=reason,
                total_tokens=0,reported_tokens=0,prompt_tokens=0,completion_tokens=0,estimated=False,
                cost_known=True,cost_usd=0.,cost_basis='no_dispatch_no_provider_charge',
                duration_ms=round((time.monotonic()-started)*1000) if started is not None else None)
        if self.execution_control:self.execution_control.model_receipt(record)

    def settle(self, record: dict, response: Any = None, *, interrupted: bool = False):
        usage = usage_from_response(response)
        prompt, completion, total = (usage[key] for key in ('prompt_tokens','completion_tokens','total_tokens'))
        valid = usage['usage_valid']
        from app.llm_client import MODEL_PRICING_USD_PER_1K
        with self._lock:
            if record['status'] != 'inflight':
                return
            started=record.pop('started_monotonic',None)
            finished=time.monotonic()
            record['duration_ms']=max(0,round((finished-started)*1000)) if started is not None else None
            if started is not None and record['purpose']=='audit':
                self._audit_intervals.append((started,finished))
            charge = total if total is not None and not interrupted else max(total or 0, record['reserved_tokens'])
            self.inflight -= record['reserved_tokens']
            self.spent += charge
            price=(record.get('routing') or {}).get('price')
            if not price and record['model'] in MODEL_PRICING_USD_PER_1K:
                input_rate,output_rate=MODEL_PRICING_USD_PER_1K[record['model']]
                price={'input_per_million':input_rate*1000,'output_per_million':output_rate*1000,
                    'source':'legacy_model_reference_not_endpoint_quote','basis':'static_reference'}
            cost=price_usage(usage,price,interrupted=interrupted)
            record.update(status='unknown' if interrupted or not valid else 'settled',
                response_received=not interrupted,
                total_tokens=charge, reported_tokens=total, prompt_tokens=prompt if valid else record['prompt_bound'],
                completion_tokens=completion if valid else record['output_cap'], estimated=interrupted or not valid,
                provider_usage=usage,**cost)
            # A reservation predicts usage. Without an explicit token allowance,
            # SDK overhead above that prediction must not stop subsequent batches.
            exceeded = self.limit is not None and (
                self.spent > self.limit
                or (total is not None and total > int(record['reserved_tokens'] * 1.25) + 256)
            )
            if exceeded:
                self.stop_reason = 'provider_usage_exceeded_reservation'
        if self.execution_control:self.execution_control.model_receipt(record)
        if exceeded:raise TokenBudgetExceeded(self.stop_reason)

    def usage(self) -> dict:
        settled = [row for row in self.calls if row['status'] != 'inflight']
        return {'total_tokens':self.spent,'capability_upgrades':list(self.capability_upgrades),
            'audit_reservation':{'initial_tokens':self.initial_audit_reserve,
                'remaining_tokens':self.remaining_audit_tokens(),'initial_seconds':self.initial_audit_seconds,
                'remaining_seconds':self.remaining_audit_seconds()},
            'phase_events':list(self.phase_events),
            'data_governance_events':list(self.data_events[-64:]),
            'routing_decisions':list(self.routing_decisions[-32:]),'prompt_tokens':sum(row['prompt_tokens'] for row in settled),
            'completion_tokens':sum(row['completion_tokens'] for row in settled),
            'reported_total_tokens':sum(row['reported_tokens'] or 0 for row in settled),
            'cost_usd':sum(row['cost_usd'] for row in settled),
            'cost_known':bool(settled) and all(row['cost_known'] for row in settled),
            'estimated':any(row['estimated'] for row in settled),
            'model_requests':[dict(row) for row in self.calls],
            'model_stop_reason':self.stop_reason}


class BudgetedClient:
    def __init__(self, client: Any, budget: ModelTokenBudget, purpose: str, *, skill_packet:dict|None=None,
                 operation:str|None=None,content_unit_id:str|None=None,source_count:int=0,
                 review_claims:int=0):
        if type(source_count) is not int or source_count < 0:
            raise ValueError('invalid_source_count')
        self.route_info=getattr(client,'route_info',None)
        self._client = client._client if isinstance(client, BudgetedClient) else client
        self.budget, self.purpose = budget, purpose
        self.skill_packet=skill_packet
        self.operation=operation or (client.operation if isinstance(client,BudgetedClient) else None)
        self.source_count = (client.source_count if isinstance(client, BudgetedClient) and operation is None
                             else source_count)
        self.review_claims = (client.review_claims if isinstance(client, BudgetedClient) and operation is None
                              else review_claims)
        if type(self.review_claims) is not int or self.review_claims < 0 or (
                self.review_claims and self.operation != 'fact_review'):
            raise ValueError('invalid_review_claim_count')
        self.content_unit_id=content_unit_id if content_unit_id is not None else (
            client.content_unit_id if isinstance(client,BudgetedClient) else None)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def __getattr__(self, name):
        return getattr(self._client, name)

    def with_options(self, **options):
        client = self._client.with_options(**options) if hasattr(self._client,'with_options') else self._client
        result=BudgetedClient(client,self.budget,self.purpose,skill_packet=self.skill_packet,
            operation=self.operation,content_unit_id=self.content_unit_id,source_count=self.source_count,
            review_claims=self.review_claims)
        result.route_info=self.route_info
        return result

    def with_operation(self,operation,*,content_unit_id=None,source_count=0,review_claims=0):
        result=BudgetedClient(self,self.budget,self.purpose,skill_packet=self.skill_packet,
            operation=operation,content_unit_id=content_unit_id,source_count=source_count,
            review_claims=review_claims)
        # An enclosing operation may have a unit, but a new unscoped operation does not.
        result.content_unit_id=content_unit_id
        return result

    def create(self, **request):
        # Only repeat synchronous generations with an explicit truncation
        # signal. Never replay a stream that might already have been consumed.
        adapt = (request.get('model') == 'agnes-3.0-pro' and not request.get('stream')
                 and not request.get('tools') and not request.get('functions')
                 and (request.get('max_tokens') or 0) > 0)
        if adapt:
            from app.llm_client import get_llm_client_config
            adapt = ((self.route_info or {}).get('provider') or get_llm_client_config().get('provider')) == 'agnes'
        if not adapt:
            return self._create_once(request)[0]

        previous = 0
        for attempt in range(1, _REASONING_ATTEMPTS + 1):
            # Always start from the same source input. A truncated response
            # is neither evidence nor a continuation prompt. Each new request
            # needs an independent budget reservation, authorization and receipt.
            reply, record = self._create_once(request, reasoning_attempt=attempt, previous_cap=previous)
            if record.get('finish_reason') != 'length':
                return reply
            if record.get('status') != 'settled':
                break
            if self.review_claims > 1:
                # The audit caller owns the split. Return the settled length
                # signal (including usage), never an unmetered partial verdict.
                return reply
            previous = record['output_cap']
        raise TokenBudgetExceeded('model_output_limit')

    def _create_once(self, request, *, reasoning_attempt=0, previous_cap=0):
        control=self.budget.execution_control
        if control:control.check()
        validator=getattr(self._client,'validate_dispatch',None)
        if validator is not None:validator()
        # The previous chat configuration uses non-thinking completions. Keep
        # that contract with the current official Flash name: hidden thinking
        # must not consume the phase's entire structured-output reservation.
        if request.get('model')=='deepseek-flash':
            from app.llm_client import get_llm_client_config
            provider=(self.route_info or {}).get('provider') or get_llm_client_config().get('provider')
            if provider=='deepseek':
                request={**request,'extra_body':{**(request.get('extra_body') or {})}}
                request['extra_body'].setdefault('thinking',{'type':'disabled'})
        from app.data_governance import provider_request
        try:
            from app.model_routing import prepare_prompt_cache
            request,cache_request=prepare_prompt_cache(request,self.route_info,control.binding if control else None)
            request,admission=provider_request(request,self.budget.data_governance,self.route_info)
        except TokenBudgetExceeded as error:
            self.budget.data_events.append({'stage':(self.route_info or {}).get('stage',self.purpose),
                'status':'blocked_before_dispatch','reason':error.reason})
            raise
        self.budget.data_events.append({**admission,'stage':(self.route_info or {}).get('stage',self.purpose),'status':'admitted'})
        stage=(self.route_info or {}).get('stage') or self.budget.stage
        operation=self.operation or {'planner':'planning','analyst':'analysis',
            'reflection':'research_gap_review','report':'writing','render':'figure_plan'}.get(stage,self.purpose)
        request, record = self.budget.reserve(request, self.purpose, self.route_info,
            reasoning_attempt=reasoning_attempt, previous_cap=previous_cap, operation=operation,
            source_count=self.source_count, review_claims=self.review_claims)
        record['provider_cache_request']=cache_request
        record['operation']=operation
        if self.content_unit_id is not None:record['content_unit_id']=self.content_unit_id
        if request.get('model')=='deepseek-flash' and isinstance(request.get('extra_body'),dict):
            record['model_options']={'thinking':(request['extra_body'].get('thinking') or {}).get('type')}
        record['data_governance']=admission
        if self.skill_packet:
            from app.data_governance import scrub_urls
            marker=scrub_urls(self.skill_packet.get('marker') or '')
            if marker and any(isinstance(item.get('content'),str) and marker in item['content']
                              for item in request.get('messages') or [] if isinstance(item,dict)):
                record['method_context']={key:self.skill_packet[key] for key in ('stage','compilation_id','methods')}
        deadline = self.budget.call_deadline(self.purpose)
        reasoning_timeout = None
        if reasoning_attempt and hasattr(self._client, 'with_options') and 'timeout' not in request:
            from app.llm_client import _llm_timeout_and_retries
            reasoning_timeout, _ = _llm_timeout_and_retries(reasoning_output=record['output_cap'])
            record['read_timeout_seconds'] = reasoning_timeout.read
        if control:
            try:
                if not control.model_receipt(record,admission=True,deadline=deadline):
                    raise TokenBudgetExceeded('root_model_admission_denied')
                control.check()
            except BaseException as error:
                self.budget.reject_before_dispatch(record,getattr(error,'reason','model_admission_persistence_unavailable'))
                raise
        options: dict = {'max_retries':0}
        if deadline is not None and reasoning_timeout is None:
            options['timeout'] = max(0.1,deadline-time.monotonic())
        client = self._client
        try:
            if hasattr(client,'with_options'):
                client = client.with_options(**options)
            if control:control.check()
            if deadline is not None and time.monotonic()>=deadline:
                raise TokenBudgetExceeded('model_time_reservation_exhausted')
            validator=getattr(client,'validate_dispatch',None)
            if validator is not None:validator()
        except BaseException as error:
            self.budget.reject_before_dispatch(record,getattr(error,'reason','client_configuration_failed_before_dispatch'))
            raise
        try:
            record['dispatch_status'] = 'dispatch_attempted'
            if request.get('stream'):
                request['stream_options'] = {'include_usage': True}
                response = client.chat.completions.create(**request)
            else:
                response = self._call_with_bounded_retry(client, request, deadline, control, reasoning_timeout)
        except BaseException:
            self.budget.settle(record, interrupted=True)
            raise
        if not request.get('stream'):
            if reasoning_attempt:
                choices = getattr(response, 'choices', None)
                finish = getattr(choices[0], "finish_reason", None) if choices else None
                record["finish_reason"] = finish if finish in ("length", "stop", "content_filter") else "other"
            self.budget.settle(record,response)
            if control:control.check()
            return response, record

        def abort_stream():
            try:
                close=getattr(response,'close',None)
                if close:close()
            finally:self.budget.settle(record,interrupted=True)
        if control:control.add_closer(record['call_id'],abort_stream)
        def stream():
            last_usage = None
            try:
                for event in response:
                    if control:control.check()
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TokenBudgetExceeded('model_time_reservation_exhausted')
                    if getattr(event,'usage',None) is not None:
                        last_usage = event
                    yield event
                self.budget.settle(record,last_usage)
            except BaseException:
                self.budget.settle(record,last_usage,interrupted=True)
                raise
            finally:
                if control:control.remove_closer(record['call_id'])
                close = getattr(response,'close',None)
                if close:
                    close()
        return stream(), record

    @staticmethod
    def _call_with_bounded_retry(client, request: dict, deadline: float | None, control,
                                 reasoning_timeout=None):
        """Bounded jittered transport retry (max 2 retries) for transient 429/5xx/network errors (WFL-13).

        Never retries billing rejections, auth/permission errors, 4xx client errors, TLS errors,
        or control-plane signals.
        """
        from app.model_provider_errors import billing_rejected, provider_error_details

        max_attempts = 3
        for attempt in range(max_attempts):
            if control:
                control.check()
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                raise TokenBudgetExceeded('model_time_reservation_exhausted')
            sender = client
            if reasoning_timeout is not None:
                import httpx
                # Recompute after each transport backoff without mutating the shared pool.
                times = reasoning_timeout.as_dict()
                if remaining is not None:
                    times = {key: min(value, remaining) for key, value in times.items()}
                sender = client.with_options(timeout=httpx.Timeout(**times))
                validator = getattr(sender, 'validate_dispatch', None)
                if validator is not None:
                    validator()
            sent_at = time.monotonic()
            try:
                return sender.chat.completions.create(**request)
            except ExecutionControlSignal:
                raise
            except Exception as exc:
                if attempt + 1 >= max_attempts:
                    raise
                cause = exc
                for _ in range(6):
                    if isinstance(cause, ssl.SSLCertVerificationError):
                        raise
                    cause = getattr(cause, '__cause__', None)
                    if cause is None:
                        break
                details = provider_error_details(exc)
                if billing_rejected(details):
                    raise
                exc_name = type(exc).__name__
                status_code = getattr(exc, 'status_code', None) or details.get('http_status')
                retryable = (
                    exc_name in {'APIConnectionError', 'APITimeoutError', 'RemoteProtocolError', 'ConnectError', 'ReadTimeout'}
                    or status_code in {429, 500, 502, 503, 504}
                )
                if not retryable:
                    raise
                retry_after = 0.0
                headers = getattr(getattr(exc, 'response', None), 'headers', None)
                if headers:
                    raw_ra = headers.get('retry-after')
                    try:
                        retry_after = float(raw_ra) if raw_ra is not None else 0.0
                    except (TypeError, ValueError):
                        retry_after = 0.0
                if retry_after > 15.0:
                    raise
                delay = max(retry_after, min(5.0, (1.0 if attempt == 0 else 2.5) * random.uniform(0.85, 1.15)))
                if status_code in {500, 502, 503, 504}:
                    # Pace an overloaded upstream by its observed response time.
                    # Keep the dispatch count, server backoff and deadline intact.
                    latency = max(0.0, time.monotonic() - sent_at)
                    delay = max(delay, min(15.0, latency * random.uniform(0.5, 1.0)))
                if deadline is not None and time.monotonic() + delay + 1.0 >= deadline:
                    raise
                if control:
                    control.event.wait(delay)
                    control.check()
                else:
                    time.sleep(delay)
        raise RuntimeError('unreachable_retry_exit')


def budgeted_client(client, budget: ModelTokenBudget | None, purpose: str, *, operation:str|None=None,
                    content_unit_id:str|None=None):
    return BudgetedClient(client,budget,purpose,operation=operation,content_unit_id=content_unit_id) if budget is not None else client


def skill_context_client(client,packet=None):
    """Mark only a known method-bearing request; never send metadata to a provider."""
    if not isinstance(client,BudgetedClient):return client
    selected=packet if packet is not None else client.budget.skill_packet
    if not selected:return client
    marked=BudgetedClient(client._client,client.budget,client.purpose,skill_packet=selected,
        operation=client.operation,content_unit_id=client.content_unit_id,source_count=client.source_count,
        review_claims=client.review_claims)
    marked.route_info=client.route_info
    return marked
