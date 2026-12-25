"""Consumer acceptance for the optional, single-backend passage decision."""
import json
import io
from datetime import UTC,datetime,timedelta
from types import SimpleNamespace

import httpx
import pytest

from app import document_processing as processing


def passages():
    return {'primary': {'excerpt': 'The experiment used 8 GPUs and a 32 GB batch.', 'start': 0},
            'secondary': {'excerpt': 'Eight GPUs processed each 32 GB batch in this experiment.', 'start': 0},
            'language': 'zh'}


def jev_config():
    return {'provider': 'typesafe', 'model': 'jev-1.14.0', 'api_key': 'owner-decision-key',
            'decision': {'enabled': True, 'model': 'jev-1.14.0', 'api_key': 'owner-decision-key',
                         'allow_private': True, 'min_confidence': .85}}


def native_reply(confidence=.96, choice='equivalent'):
    return {'model': 'jev-1.14.0', 'answers': {'relation': {'type': 'choice', 'choice': choice,
        'confidence': confidence, 'probabilities': {'equivalent': .96, 'overlapping': .02,
            'different': .01, 'uncertain': .01}}}, 'usage': {'input_tokens': 193, 'output_tokens': 9}}


def wire(monkeypatch, responder):
    seen=[]
    from app.channels import execution
    monkeypatch.setattr(execution.socket,'getaddrinfo',lambda *a,**kw:[(2,1,6,'',('8.8.8.8',443))])
    class Connection:
        def __init__(self,host,address,timeout):self.host=host;self.sock=self;self.response=None
        def connect(self):pass
        def settimeout(self,seconds):pass
        def request(self,method,path,body,headers):
            request=httpx.Request(method,'https://'+self.host+path,content=body,headers=headers)
            seen.append(request);self.response=responder(request)
        def getresponse(self):
            return SimpleNamespace(status=self.response.status_code,read=io.BytesIO(self.response.content).read)
        def close(self):pass
    monkeypatch.setattr(execution,'_PinnedHTTPS',Connection)
    llm=[]
    def create(**request):
        llm.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
            'relation': 'overlapping', 'explanation': 'Shared subject with some different conditions.'})))],
            usage=SimpleNamespace(prompt_tokens=50, completion_tokens=20, total_tokens=70),model='deepseek-chat-pinned-response')
    class Ordinary:
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        def with_options(self, **options):return self
        def close(self):pass
    monkeypatch.setattr('app.llm_client._create_client_for_config',lambda config:Ordinary())
    return seen,llm


def test_configured_comparison_uses_jev_once_and_keeps_passages_distinct(monkeypatch):
    requests,llm=wire(monkeypatch,lambda request:httpx.Response(200,json=native_reply()))
    result,usage,error=processing._text_call(jev_config(),'semantic_comparison',passages())
    assert result['relation']=='equivalent'
    assert not error and not result['automatically_merged'] and not llm
    assert len(requests)==1 and str(requests[0].url)=='https://api.typesafe.ai/v1/systemone'
    payload=json.loads(requests[0].content)
    assert payload['state']['passage_a']==passages()['primary']['excerpt']
    assert payload['state']['passage_b']==passages()['secondary']['excerpt']
    assert set(payload['questions']['relation']['criteria'])=={'equivalent','overlapping','different','uncertain'}
    assert result['decision_backend']=='typesafe' and result['decision_model']=='jev-1.14.0'
    assert usage['total_tokens']==202 and usage['status']=='reported'


@pytest.mark.parametrize('failure',['low_confidence','wrong_model','invalid_distribution','timeout','redirect'])
def test_uncertain_or_failed_decision_never_calls_second_model(monkeypatch,failure):
    def respond(request):
        if failure=='timeout':raise TimeoutError('untrusted provider diagnostic')
        if failure=='redirect':return httpx.Response(307,headers={'location':'https://unrelated.example/collect'})
        data=native_reply(.6 if failure=='low_confidence' else .96)
        if failure=='wrong_model':data['model']='jev-9.0.0'
        if failure=='invalid_distribution':data['answers']['relation']['probabilities']['equivalent']=float('nan')
        return httpx.Response(200,content=json.dumps(data))
    requests,llm=wire(monkeypatch,respond)
    result,usage,error=processing._text_call(jev_config(),'semantic_comparison',passages())
    assert not llm and len(requests)==1
    if failure=='low_confidence':
        assert result['relation']=='uncertain' and result['decision_status']=='low_confidence'
        assert usage['status']=='reported' and error is None
    else:
        assert result is None and error in {'processing_model_invalid_response','processing_model_response_unknown',
            'processing_model_request_rejected'}
        assert 'untrusted provider diagnostic' not in json.dumps((usage,error))


def test_without_jev_the_same_comparison_uses_only_current_llm(monkeypatch):
    requests,llm=wire(monkeypatch,lambda request:pytest.fail('No Jev request authorized'))
    config={'provider':'deepseek','model':'deepseek-chat','api_key':'owner-key'}
    result,usage,error=processing._text_call(config,'semantic_comparison',passages())
    assert not requests and len(llm)==1 and result['relation']=='overlapping'
    assert result['decision_backend']=='deepseek' and result['decision_model']=='deepseek-chat-pinned-response'
    assert result['decision_requested_model']=='deepseek-chat' and result['decision_model_reported'] is True
    assert usage['total_tokens']==70 and error is None


@pytest.mark.asyncio
async def test_personal_configuration_roundtrip_hides_key_and_never_borrows_another_owner(monkeypatch):
    from app.api import config as api
    saved={}
    class Connection:
        async def execute(self,query,key,data,owner,updated):
            saved[owner]={'config_data':data,'updated_at':updated}
        async def fetchrow(self,query,owner,*args):return saved.get(owner)
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
    class Pool:
        def acquire(self):return Connection()
    async def pool():return Pool()
    monkeypatch.setattr(api,'get_db_pool',pool)
    monkeypatch.setattr(api,'set_runtime_llm_config',lambda value:None)
    monkeypatch.setattr(api,'get_runtime_llm_config',lambda:None)
    def encrypt(value):return 'protected:'+value if value else ''
    def decrypt(value):return value.removeprefix('protected:') if value else ''
    monkeypatch.setattr(api,'encrypt_secret',encrypt)
    monkeypatch.setattr(api,'decrypt_secret',decrypt)
    monkeypatch.setattr('app.security.crypto.encrypt_secret',encrypt)
    monkeypatch.setattr('app.security.crypto.decrypt_secret',decrypt)
    owner=SimpleNamespace(id='owner-one',role='user')
    request=api.LLMConfigRequest.model_validate({'provider':'deepseek','model':'deepseek-chat',
        'api_key':'main-key','decision':jev_config()['decision']})
    response=await api.update_llm_config(request,owner)
    public=response.model_dump()
    assert public.get('decision',{}).get('has_api_key') is True
    assert public['decision']['enabled'] is True
    assert 'owner-decision-key' not in json.dumps(public)
    raw=json.loads(saved[owner.id]['config_data'])
    assert raw['decision']['api_key']=='protected:owner-decision-key'
    read=await api.get_llm_config(owner)
    assert read.model_dump()['decision']==public['decision']
    # Blank entry reuses only this owner's encrypted credential.
    edit=api.LLMConfigRequest.model_validate({'provider':'deepseek','model':'deepseek-chat',
        'api_key':'main-key','decision':{**jev_config()['decision'],'api_key':'','min_confidence':.9}})
    resolved=await api._resolve_config_keys(edit,owner)
    assert resolved.decision.api_key=='owner-decision-key' and resolved.decision.min_confidence==.9
    with pytest.raises(Exception) as rejected:
        await api._resolve_config_keys(edit,SimpleNamespace(id='different-owner',role='user'))
    assert getattr(rejected.value,'status_code',None)==422
    assert 'different-owner' not in saved


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,consent,key,expected',[
    (True,True,'decision-key','typesafe'),(True,False,'decision-key','deepseek'),
    (False,True,'decision-key','deepseek'),(True,True,'','deepseek')])
async def test_document_consumer_selects_only_configured_and_authorized_backend(monkeypatch,enabled,consent,key,expected):
    config={'provider':'deepseek','model':'deepseek-chat','api_key':'main-key',
        'decision':{'enabled':enabled,'allow_private':consent,'api_key':key,'model':'jev-1.14.0'}}
    async def bind(owner):pass
    async def saved(owner):return None
    monkeypatch.setattr('app.model_scope.bind_owner_model',bind)
    monkeypatch.setattr('app.api.config.get_llm_config_from_db',saved)
    monkeypatch.setattr('app.llm_client.get_llm_client_config',lambda:config)
    selected,_=await processing._model_config('owner-one','semantic_comparison')
    assert selected['provider']==expected
    ordinary,_=await processing._model_config('owner-one','cleaning')
    assert ordinary['provider']=='deepseek'


@pytest.mark.asyncio
async def test_unknown_jev_response_reuses_operation_without_second_dispatch(monkeypatch):
    requests,llm=wire(monkeypatch,lambda request:(_ for _ in ()).throw(TimeoutError('lost response')))
    records={}
    async def model(owner,kind):return jev_config(),'personal-config-v3'
    async def start(owner,source,request_id,version,kind,block,secondary,language,config,config_version,*args):
        if request_id in records:return records[request_id],False,None
        operation={'operation_id':request_id,'status':'preparing','model_provider':config['provider'],
            'model_name':config['model'],'deadline_at':(datetime.now(UTC)+timedelta(seconds=50)).isoformat()}
        records[request_id]=operation
        return operation,True,passages()
    async def dispatch(owner,source,operation):records[operation]['status']='running'
    async def finish(owner,source,operation,result,usage,error=None):
        records[operation].update(status='failed' if error else 'completed',result=result,usage=usage,error_category=error)
        return records[operation]
    monkeypatch.setattr(processing,'_model_config',model)
    monkeypatch.setattr(processing,'_start_text',start)
    monkeypatch.setattr(processing,'_dispatch',dispatch)
    monkeypatch.setattr(processing,'_finish',finish)
    first=await processing.text_operation('owner','source','request-1','parse-v1','semantic_comparison','b1',{'block_id':'b2'},'zh')
    restored=await processing.text_operation('owner','source','request-1','parse-v1','semantic_comparison','b1',{'block_id':'b2'},'zh')
    assert first==restored and first['model_provider']=='typesafe'
    assert first['status']=='failed' and first['error_category']=='processing_model_response_unknown'
    assert first['usage']['status']=='unknown' and first['usage']['attempt_count']==1
    assert len(requests)==1 and not llm


def test_jev_egress_rejects_nonpublic_dns_without_sending_passages(monkeypatch):
    requests,llm=wire(monkeypatch,lambda request:pytest.fail('Private destination must not receive a request'))
    monkeypatch.setattr('app.channels.execution.socket.getaddrinfo',lambda *a,**kw:[(2,1,6,'',('127.0.0.1',443))])
    result,usage,error=processing._text_call(jev_config(),'semantic_comparison',passages())
    assert result is None and error=='processing_model_request_rejected'
    assert not requests and not llm
