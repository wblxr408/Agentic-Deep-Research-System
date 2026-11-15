import {t,useLocale,uiMessage} from '../i18n'
import { useRef, useState } from 'react'
import {PasswordRecovery} from './EmailRecovery'
import { Modal } from './Interface'
import KombaiDocument,{bindAction,bindLink,setCopy,translateCopy} from './KombaiDocument'

export type Account = { id: string; username: string; role: 'user' | 'admin'; auth_type: string }
export type AuthState = { initialized: boolean; authenticated: boolean; registration_enabled?: boolean; user?: Account; auth_enabled?: boolean; email_recovery_available?:boolean }

async function readDetail(response: Response): Promise<string> {
  const body = await response.json().catch(() => ({})) as { detail?: unknown }
  const messages: Record<string, string> = {
    invalid_credentials: t("用户名或密码不正确。"), username_unavailable: t("用户名已被使用。"),
    username_invalid_or_reserved: t("请换一个用户名。"), registration_closed: t("注册暂未开放。"),
    administrator_setup_required: t("请先创建管理员。"), rate_limited: t("操作较频繁，请稍后再试。"),
    administrator_already_initialized: t("管理员已创建，请登录。"),
  }
  if (typeof body.detail === 'string') return messages[body.detail] || t("请求未成功，请重试。")
  return response.status === 422 ? t("请检查用户名和密码格式。") : t("请求未成功，请重试。")
}

export default function AuthGate({ state, onAuthenticated, mode = 'login', onModeChange }: { state: AuthState; onAuthenticated: () => void; mode?: 'login' | 'register'; onModeChange?: (mode: 'login' | 'register') => void }) {
  useLocale()

  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const submission = useRef(false)
  const [recovering,setRecovering] = useState(false)
  const initialize = !state.initialized
  const register = !initialize && mode === 'register'
  const creating = initialize || register

  async function submitCredentials(candidate: string, secret: string, confirmation: string) {
    if (submission.current || (register && !state.registration_enabled)) return
    setError(null)
    if (!candidate.trim() || !secret) { setError(t('请填写用户名和密码。')); return }
    if (creating && secret !== confirmation) {
      setError(t("两次输入的密码不一致。"))
      return
    }
    if (creating && new TextEncoder().encode(secret).length > 72) { setError(t("密码请控制在 72 字节以内。")); return }
    submission.current = true
    setSubmitting(true)
    try {
      const response = await fetch(initialize ? '/api/v1/auth/initialize' : register ? '/api/v1/auth/register' : '/api/v1/auth/login', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: candidate.trim(), password: secret }),
      })
      if (!response.ok) throw new Error(await readDetail(response))
      onAuthenticated()
    } catch (cause) {
      setError(cause instanceof Error ? uiMessage(cause.message) : t("认证失败。"))
    } finally {
      submission.current = false
      setSubmitting(false)
    }
  }

  return <>
    <KombaiDocument name="calmbrook" title={`${t(creating?'创建账号':'登录')} · Calmbrook`} fullScreen bind={(doc,first)=>{
      const find=(selector:string)=>doc.querySelector(selector)
      const user=doc.querySelector<HTMLInputElement>('#acct-email')
      const pass=doc.querySelector<HTMLInputElement>('#acct-pw')
      const show=doc.querySelector<HTMLInputElement>('#acct-show')
      if(!user||!pass||!show)return
      if(first){
        translateCopy(doc,{Email:t('用户名'),Password:t('密码'),'Show password':t('显示密码'),calmbrook:'DeepIntel'})
        user.type='text';user.autocapitalize='none';user.spellcheck=false;user.required=true
        user.minLength=creating?3:1;user.maxLength=120
        if(creating)user.pattern='[A-Za-z0-9_.\\-]+'
        user.setAttribute('aria-label',t('用户名'))
        pass.required=true;pass.minLength=creating?12:1
        pass.autocomplete=creating?'new-password':'current-password'
        pass.setAttribute('aria-label',t('密码'))
        const menu=doc.querySelectorAll('.menu .menu-item')
        find('nav')?.setAttribute('aria-label',t('主导航'))
        bindLink(menu[0],'technology',t('技术原理'))
        bindLink(find('a.brand'),'home')
        find('a.brand')?.setAttribute('aria-label',t('DeepIntel 首页'))
        if(creating){
          const group=doc.createElement('div');group.className='field'
          const label=doc.createElement('label')
          label.className='label';label.htmlFor='acct-confirm';label.textContent=t('确认密码')
          const confirmation=doc.createElement('input')
          confirmation.id='acct-confirm';confirmation.className='control';confirmation.type='password'
          confirmation.required=true;confirmation.minLength=12;confirmation.autocomplete='new-password'
          const row=doc.createElement('div')
          row.className='pw-row'
          row.append(confirmation)
          const submitButton=find('.panel--signin .btn--ink')
          if(submitButton)row.append(submitButton)
          group.append(label,row);find('.toggle')?.before(group)
        }
        show.onchange=()=>{const type=show.checked?'text':'password';pass.type=type;const confirmation=doc.querySelector<HTMLInputElement>('#acct-confirm');if(confirmation)confirmation.type=type}
      }
      const confirmation=doc.querySelector<HTMLInputElement>('#acct-confirm')
      const submit=()=>{
        if(![user,pass,...(confirmation?[confirmation]:[])].every(input=>input.reportValidity()))return
        void submitCredentials(user.value,pass.value,confirmation?.value??'')
      }
      const login=doc.querySelector<HTMLButtonElement>('.panel--signin .btn--ink')
      const registrationClosed=register&&!state.registration_enabled
      for(const input of [user,pass,confirmation])if(input){
        input.disabled=submitting||registrationClosed
        input.onkeydown=event=>{if(event.key==='Enter'&&!event.isComposing){event.preventDefault();submit()}}
      }
      setCopy(find('.panel--signin h1'),initialize?t('创建管理员'):register?t('创建你的工作区'):t('登录研究工作区'))
      bindAction(login,submit,submitting?t('正在提交…'):initialize?t('创建管理员并继续'):register?t('注册并进入'):t('登录'))
      if(login)login.disabled=submitting||registrationClosed
      if(!creating)bindAction(find('.quiet-link'),()=>{setError(null);setRecovering(true)},t('忘记密码？'))
      setCopy(find('.panel--join h2'),register?t('已有账号？'):initialize?t('首次设置'):t('还没有账号？'))
      setCopy(find('.panel--join .lede'),initialize?t('创建管理员后开始研究。'):state.registration_enabled?t('账号用于管理个人研究、证据和报告。'):t('注册暂未开放。'))
      if(register)bindAction(find('.panel--join a'),()=>onModeChange?.('login'),t('返回登录'))
      else if(state.registration_enabled&&!initialize)bindAction(find('.panel--join a'),()=>onModeChange?.('register'),t('创建账号'))
      else bindLink(find('.panel--join a'),'home',t('返回首页'))
      setCopy(find('.notice'),error||(registrationClosed?t('注册暂未开放。'):creating?t('请设置用户名并输入两次密码。'):t('登录你的个人工作区。')))
      find('.notice')?.setAttribute('role',error?'alert':'status')
    }}/>
    <Modal open={recovering} title={t('找回密码')} onClose={()=>setRecovering(false)}>
      {recovering&&<PasswordRecovery available={state.email_recovery_available===true} onBack={()=>setRecovering(false)}/>}
    </Modal>
  </>
}
