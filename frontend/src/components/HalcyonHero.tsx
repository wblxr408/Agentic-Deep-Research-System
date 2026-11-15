import type { MouseEvent } from 'react'
import { AppearanceControls, useAppearance } from './Appearance'
import styles from './HalcyonHero.module.css'

type HeroDestination = 'home' | 'research' | 'documents' | 'technology' | 'login' | 'account'

type Props = {
  signedIn: boolean
  navigate: (destination: HeroDestination) => void
}

const copy = {
  zh: {
    title: '知之为知之，不知则搜之。', description: '从研究问题出发，检索来源、核对证据，生成可追溯的图文报告。',
    start: '开始研究', sources: '研究资料', technology: '技术原理', process: '查看研究过程',
    login: '登录', account: '账号', stages: ['研究计划', '来源检索', '证据核验', '研究记录', '图文报告'],
  },
  en: {
    title: 'Research is all you need', description: 'Turn questions into findings backed by source evidence.',
    start: 'Start research', sources: 'Sources', technology: 'Architecture', process: 'Explore the research process',
    login: 'Log in', account: 'Account', stages: ['Planning', 'Discovery', 'Verification', 'Records', 'Reporting'],
  },
}

const chineseHeadline = '知之为知之，' + [...'不知则搜之。'].join('\u2060')

function Chevron() {
  return <svg width="10" height="6" viewBox="0 0 10 6" fill="none" aria-hidden="true"><path d="m1 1 4 4 4-4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>
}

// Source: https://kombai.com/gallery/inspirations/hero-web-1/
export default function HalcyonHero({ signedIn, navigate }: Props) {
  const { language, theme } = useAppearance()
  const labels = copy[language]

  function route(destination: HeroDestination) {
    return {
      href: `?view=${destination}`,
      onClick: (event: MouseEvent<HTMLAnchorElement>) => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
        event.preventDefault()
        navigate(destination)
      },
    }
  }

  return <section className={styles.hero} aria-label={labels.title}>
    <img className={styles['hero-bg']} src={`/backgrounds/halcyon-${theme}.webp`} alt="" width={1920} height={1280} />

    <nav className={styles.nav} aria-label={language === 'zh' ? '首页导航' : 'Home navigation'}>
      <div className={styles['nav-left']}>
        <a className={styles.brand} {...route('home')}>
          <svg width="26" height="26" viewBox="0 0 26 26" fill="none" aria-hidden="true"><image href="/branding/adrs-logo-v1.png" width="26" height="26" /></svg>
          DeepIntel
        </a>
        <div className={styles['nav-links']}>
          <a className={styles['nav-link']} {...route('documents')}>{labels.sources}<Chevron /></a>
          <a className={styles['nav-link']} {...route('technology')}>{labels.technology}<Chevron /></a>
        </div>
      </div>
      <div className={styles['nav-right']}>
        <a className={styles.signin} {...route(signedIn ? 'account' : 'login')}>{signedIn ? labels.account : labels.login}</a>
        <AppearanceControls />
      </div>
    </nav>

    <div className={styles.center}>
      <a className={styles.badge} href="/research-process/">
        <span className={styles.dot}></span>
        {labels.process}
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m9 6 6 6-6 6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </a>
      <h1 aria-label={labels.title}>{language === 'zh' ? chineseHeadline : labels.title}</h1>
      <p className={styles.sub}>{labels.description}</p>
      <a className={styles['btn-hero']} {...route('research')}>{labels.start}</a>
    </div>

    <div className={styles.logos}>
      <span className={`${styles['logo-item']} ${styles.spaced}`}>
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="7" stroke="currentColor" strokeWidth="1.5" /><path d="M4.5 8h7M8 4.5v7" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" /></svg>
        {labels.stages[0]}
      </span>
      <span className={`${styles['logo-item']} ${styles.script}`}>{labels.stages[1]}</span>
      <span className={styles['logo-item']}>
        <svg width="15" height="15" viewBox="0 0 15 15" fill="none" aria-hidden="true"><path d="M2 12 7.5 2 13 12H2Z" fill="currentColor" /></svg>
        {labels.stages[2]}
      </span>
      <span className={styles['logo-item']}>{labels.stages[3]}</span>
      <span className={`${styles['logo-item']} ${styles.spaced}`}>
        <svg width="15" height="15" viewBox="0 0 15 15" fill="none" aria-hidden="true"><rect x="2" y="2" width="11" height="11" rx="3" stroke="currentColor" strokeWidth="1.6" /></svg>
        {labels.stages[4]}
      </span>
    </div>
  </section>
}
