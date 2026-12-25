import { Component } from 'react'
import type { ErrorInfo, ReactNode } from 'react'
import { t } from '../i18n'

interface Props {
  children: ReactNode
  onReset?: () => void
}

interface State {
  error: Error | null
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('UI ErrorBoundary caught:', error, info)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div className="home-shell" role="alert">
        <div className="account-card" style={{ maxWidth: 560, margin: '48px auto' }}>
          <h2>{t('页面渲染遇到异常')}</h2>
          <p className="field-hint" style={{ marginBottom: 18 }}>
            {this.state.error.message || t('当前视图出现未预期错误，可重试或返回首页。')}
          </p>
          <div className="account-actions">
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                this.setState({ error: null })
                this.props.onReset?.()
              }}
            >
              {t('重新加载此视图')}
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                window.location.href = '/'
              }}
            >
              {t('返回首页')}
            </button>
          </div>
        </div>
      </div>
    )
  }
}
