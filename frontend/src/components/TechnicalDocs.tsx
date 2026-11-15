import {useLocale,t} from '../i18n'
import {useState} from 'react'
import {AppearanceControls} from './Appearance'
import BrandMark from './BrandMark'
import ArchitectureDiagram from './ArchitectureDiagram'
import {architectureScenes} from './researchArchitecture'
import '../technical.css'

export default function TechnicalDocs() {
  const language = useLocale(), en = language === 'en'

  const [active,setActive]=useState('planning'),scene=architectureScenes.find(item=>item.id===active)||architectureScenes[0]
  return <div className="technical-page"><header className="technical-header"><a className="brand" href="?view=home" aria-label={t("DeepIntel 首页")}><BrandMark /><span>DeepIntel<span className="brand-period">.</span></span></a><span>{t("技术文档")}</span><AppearanceControls/></header>
    <main className="technical-main"><div className="technical-intro"><span className="eyebrow">{t("ADRS / 技术架构")}</span><h1>{t("研究架构与执行细节")}</h1><p>{t("问题、证据、模型与工具，在执行中如何交接。")}</p></div>
      <section className="technical-film" aria-labelledby="product-film-title">
        <video className="technical-film-player" controls playsInline preload="metadata" width={1920} height={1080} poster="/media/adrs-intro/poster.png" aria-label={en ? 'ADRS 30-second product introduction' : 'ADRS 30秒产品介绍'}>
          <source src="/media/adrs-intro/adrs-intro-30s-v2.webm" type='video/webm; codecs="vp9, opus"' />
          <source src="/media/adrs-intro/adrs-intro-30s-v2.mp4" type="video/mp4" />
          <a href="/media/adrs-intro/adrs-intro-30s-v2.mp4">{en ? 'Download the product film' : '下载产品介绍视频'}</a>
        </video>
        <div className="technical-film-copy"><span className="eyebrow">ADRS / {en ? 'PRODUCT FILM' : '产品介绍'}</span><h2 id="product-film-title">{en ? 'From question to insight.' : '30秒，了解ADRS。'}</h2><p>{en ? 'Follow a research question through source discovery, technical analysis, and an illustrated report.' : '从一个研究问题出发，看看原文证据如何连接成技术分析与图文报告。'}</p><div className="technical-film-meta"><span>30s</span><span>1080p</span><span>{en ? 'English' : '英文介绍'}</span></div><a className="technical-film-download" href="/media/adrs-intro/adrs-intro-30s-v2.mp4" download="ADRS-product-introduction.mp4">{en ? 'Download video' : '下载视频'} <span aria-hidden="true">↓</span></a></div>
      </section>
      <nav className="technical-tabs pill-tabs" aria-label={t("技术主题")}>{architectureScenes.map(item=><button key={item.id} type="button" aria-current={active===item.id?'page':undefined} onClick={()=>setActive(item.id)}>{item.title}</button>)}</nav>
      <section className="technical-topic"><div className="technical-topic-title"><h2>{scene.title}</h2><p>{scene.summary}</p></div><ArchitectureDiagram key={scene.id} scene={scene}/><div className="technical-notes">{scene.notes.map((note,index)=><p key={note}><span>0{index+1}</span>{note}</p>)}</div></section>
    </main><footer className="site-footer"><span className="footer-brand"><BrandMark /><span>DeepIntel.</span></span><span>{t("交互参考：")}<a href="https://www.beautifului.dev/" target="_blank" rel="noopener noreferrer">Beautiful UI</a> · <a href="https://bencho.dev/" target="_blank" rel="noopener noreferrer">Bencho</a></span></footer>
  </div>
}
