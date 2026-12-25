// @vitest-environment jsdom
import React from 'react'
import {afterEach,expect,test,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {QueryClient,QueryClientProvider} from '@tanstack/react-query'
import ResearchConfigurationEditor from '../src/components/ResearchConfigurationEditor'

afterEach(()=>{cleanup();vi.unstubAllGlobals()})

test('a follow-up preserves source choices and waits for explicit preview and creation',async()=>{
  const posted:Array<{url:string;body:Record<string,any>}>=[]
  vi.stubGlobal('fetch',vi.fn(async(url:string,options?:RequestInit)=>{
    if(!options?.body)return new Response(JSON.stringify({items:[]}),{status:200})
    posted.push({url,body:JSON.parse(String(options.body))})
    return new Response(JSON.stringify(url.endsWith('/understanding')?{
      ready:true,interpretation_id:'preview',query_type:'general_research',
      slots:{entities:[],modules:[],purpose:'comprehensive'},temporal:{as_of_date:null},
      delivery:{template:'markdown-v1',formats:['markdown']},clarifications:[],notes:[]
    }:{detail:{category:'research_method_configuration_required',method:'self_rag'}}),
      {status:url.endsWith('/understanding')?200:409})
  }))
  const started=vi.fn()
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}>
    <ResearchConfigurationEditor query="Compare experiments" parameters={{query:'Compare experiments',
      query_options:{self_rag:{max_passages:3}},channels:['web']}} followupQuestion="Which memory limit was reported?" onStarted={started}/>
  </QueryClientProvider>)
  const query=screen.getByRole('textbox',{name:'研究问题'}) as HTMLTextAreaElement
  expect(query.value).toContain('Compare experiments')
  expect(query.value).toContain('Which memory limit was reported?')
  expect(posted).toHaveLength(0)
  fireEvent.click(screen.getByRole('button',{name:'预览计划'}))
  await waitFor(()=>expect(posted).toHaveLength(1))
  expect(posted[0].body.channels).toEqual(['web'])
  expect(posted[0].body.query_options.self_rag.max_passages).toBe(3)
  await waitFor(()=>expect((screen.getByRole('button',{name:'创建新研究'}) as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByRole('button',{name:'创建新研究'}))
  expect(await screen.findByText('所选研究方法需要配置固定版本的专用模型。请在模型设置中完成路由配置，或取消该选项后开始研究。')).toBeTruthy()
  expect(posted[1].body.query_preview_id).toBe('preview')
  expect(started).not.toHaveBeenCalled()
})
