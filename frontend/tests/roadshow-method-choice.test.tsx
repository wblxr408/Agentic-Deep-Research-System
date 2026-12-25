// @vitest-environment jsdom
import React,{useState} from 'react'
import {afterEach,expect,test} from 'vitest'
import {cleanup,fireEvent,render,screen} from '@testing-library/react'
import {QueryClient,QueryClientProvider} from '@tanstack/react-query'
import {ExtraFields} from '../src/components/ResearchExtraFields'
import {setupFromRequest,setupRequest} from '../src/components/researchSetup'

afterEach(cleanup)

test('the researcher can opt into bounded learning and restore the choice',()=>{
  let request:Record<string,any>={}
  function Editor(){
    const [value,setValue]=useState(()=>setupFromRequest({},'Compare experiments'))
    return <><ExtraFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>{request=setupRequest(value)}}>Save research choice</button></>
  }
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{enabled:false,retry:false}}})}><Editor/></QueryClientProvider>)
  fireEvent.click(screen.getByRole('checkbox',{name:'从取证经历归纳可复用方法'}))
  fireEvent.change(screen.getByRole('spinbutton',{name:'保留反思条数'}),{target:{value:'3'}})
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.learning.max_episodes).toBe(3)
  expect(setupRequest(setupFromRequest(request)).query_options.learning).toEqual(request.query_options.learning)
})

test('native acquisition round choice is saved independently from reflection scoring',()=>{
  let request:Record<string,any>={}
  function Editor(){
    const [value,setValue]=useState(()=>setupFromRequest({query_options:{self_rag:{max_passages:4}}},'Find evidence'))
    return <><ExtraFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>{request=setupRequest(value)}}>Save research choice</button></>
  }
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{enabled:false,retry:false}}})}><Editor/></QueryClientProvider>)
  fireEvent.click(screen.getByRole('checkbox',{name:'用专用模型提出补证问题'}))
  fireEvent.change(screen.getByRole('spinbutton',{name:'专用模型补证轮次'}),{target:{value:'2'}})
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.search_r1.max_rounds).toBe(2)
  expect(request.query_options.self_rag).toEqual({max_passages:4})
  expect(setupRequest(setupFromRequest(request)).query_options.search_r1).toEqual(request.query_options.search_r1)
})

test('native reflection is an explicit research choice and survives restore',()=>{
  let request:Record<string,any>={}
  function Editor(){
    const [value,setValue]=useState(()=>setupFromRequest({},'Compare experiments'))
    return <><ExtraFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>{request=setupRequest(value)}}>Save research choice</button></>
  }
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{enabled:false,retry:false}}})}><Editor/></QueryClientProvider>)
  fireEvent.click(screen.getByRole('checkbox',{name:'用专用模型辅助选择原文'}))
  fireEvent.change(screen.getByRole('spinbutton',{name:'原文评分数量上限'}),{target:{value:'4'}})
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.self_rag.max_passages).toBe(4)
  expect(setupRequest(setupFromRequest(request)).query_options.self_rag).toEqual(request.query_options.self_rag)
})

test('the researcher can choose bounded hierarchical retrieval, restore it and remove it',()=>{
  let request:Record<string,any>={}
  function Editor(){
    const [value,setValue]=useState(()=>setupFromRequest({},'Compare experiments'))
    return <><ExtraFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>{request=setupRequest(value)}}>Save research choice</button></>
  }
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{enabled:false,retry:false}}})}><Editor/></QueryClientProvider>)
  const choice=screen.getByRole('checkbox',{name:'按主题分层整理材料'})
  fireEvent.click(choice)
  fireEvent.change(screen.getByRole('spinbutton',{name:'摘要层数上限'}),{target:{value:'2'}})
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.raptor.max_layers).toBe(2)
  const restored=setupRequest(setupFromRequest(request))
  expect(restored.query_options.raptor).toEqual(request.query_options.raptor)
  fireEvent.click(choice)
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.raptor).toBeNull()
})

test('tree search choice preserves the existing hierarchical retrieval configuration',()=>{
  let request:Record<string,any>={}
  function Editor(){
    const [value,setValue]=useState(()=>setupFromRequest({query_options:{raptor:{max_layers:2,max_leaves:64}}},'Find experiments'))
    return <><ExtraFields value={value} onChange={setValue} skills={[]}/>
      <button onClick={()=>{request=setupRequest(value)}}>Save research choice</button></>
  }
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{enabled:false,retry:false}}})}><Editor/></QueryClientProvider>)
  fireEvent.click(screen.getByRole('checkbox',{name:'按取证反馈选择下一步'}))
  fireEvent.change(screen.getByRole('spinbutton',{name:'最多探索步骤'}),{target:{value:'5'}})
  fireEvent.click(screen.getByRole('button',{name:'Save research choice'}))
  expect(request.query_options.lats.max_iterations).toBe(5)
  expect(request.query_options.raptor).toEqual({max_layers:2,max_leaves:64})
  expect(setupRequest(setupFromRequest(request)).query_options.lats).toEqual(request.query_options.lats)
})
