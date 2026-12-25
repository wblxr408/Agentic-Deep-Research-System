// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {QueryClient,QueryClientProvider} from '@tanstack/react-query'
import LLMConfigPanel from '../src/components/LLMConfigPanel'
import DocumentTextPanel from '../src/components/DocumentTextPanel'

vi.mock('../src/components/Toast',()=>({useToast:()=>({notify:vi.fn()})}))
afterEach(()=>{cleanup();vi.unstubAllGlobals()})
const wrap=(children:React.ReactNode)=>render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>{children}</QueryClientProvider>)

test('save optional Jev and document permission without sending a model probe',async()=>{
  const posted:Array<{url:string;body:any}>=[]
  let config:any={provider:'deepseek',model:'deepseek-chat',api_key_masked:'saved',api_base:null,temperature:.7,
    max_tokens:8192,fallback_provider:null,fallback_model:null,has_fallback_api_key:false,updated_at:null,routing:{}}
  vi.stubGlobal('fetch',vi.fn(async(url:string,options?:RequestInit)=>{
    if(options?.method==='POST'){
      const body=JSON.parse(String(options.body));posted.push({url,body})
      config={...config,decision:{...body.decision,api_key:undefined,has_api_key:true}}
      return new Response(JSON.stringify(config))
    }
    const value=url.endsWith('/providers')?{providers:[{id:'deepseek',name:'DeepSeek',description:'Text research',api_base_default:'',recommended:true,models:[{id:'deepseek-chat',name:'DeepSeek Chat',description:'Chat'}]}]}:
      url.endsWith('/profiles')?{profiles:[]}:url.endsWith('/status')?{is_configured:true,provider:'deepseek',model:'deepseek-chat',has_api_key:true}:config
    return new Response(JSON.stringify(value))
  }))
  wrap(<LLMConfigPanel/>)
  fireEvent.click(await screen.findByLabelText('启用 Jev 语义比较'))
  fireEvent.change(screen.getByLabelText('Jev API Key'),{target:{value:'my-private-test-key'}})
  fireEvent.click(screen.getByLabelText('允许把所选内部资料片段发送给 TypeSafe'))
  fireEvent.change(screen.getByLabelText('最低置信度'),{target:{value:'0.9'}})
  fireEvent.click(screen.getByRole('button',{name:'保存配置'}))
  await waitFor(()=>expect(posted).toHaveLength(1))
  expect(posted[0].url).toBe('/api/v1/config/llm')
  expect(posted[0].body.decision).toEqual({enabled:true,model:'jev-1.14.0',api_key:'my-private-test-key',allow_private:true,min_confidence:.9})
  await waitFor(()=>expect((screen.getByLabelText('Jev API Key') as HTMLInputElement).value).toBe(''))
  expect(posted.some(row=>row.url.endsWith('/test'))).toBe(false)
})

test('a low-confidence comparison stays uncertain and shows its actual model',async()=>{
  const operation={operation_id:'decision-1',kind:'semantic_comparison',status:'completed',parse_version:'v1',lifecycle_revision:1,
    model_name:'jev-1.14.0',model_provider:'typesafe',input:{},usage:{status:'reported',total_tokens:202},error_category:null,
    result:{relation:'uncertain',decision_backend:'typesafe',decision_model:'jev-1.14.0',confidence:.6,
      decision_status:'low_confidence',explanation:'置信度低于当前设置，请结合两段原文判断。',automatically_merged:false}}
  const calls:string[]=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string,options?:RequestInit)=>{
    calls.push(options?.method||'GET')
    return new Response(JSON.stringify({items:[operation]}))
  }))
  wrap(<DocumentTextPanel sourceId="one" parseVersion="v1" lifecycleRevision={1} structure={{blocks:[]}}/>)
  fireEvent.click(await screen.findByRole('button',{name:'比较相似内容 · 已完成'}))
  expect(screen.getByText('无法判断')).toBeTruthy()
  expect(screen.getByText('模型置信度 60%')).toBeTruthy()
  expect(screen.getByText('typesafe / jev-1.14.0')).toBeTruthy()
  expect(screen.queryByRole('button',{name:'应用并生成新版本'})).toBeNull()
  expect(calls).toEqual(['GET'])
})
