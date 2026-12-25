import { useEffect, useRef, useState } from 'react'
import { useLocale } from '../i18n'
import { playSound } from '../lib/soundscape'
import { Icon } from './Interface'
import type { View } from '../App'

interface EditorialLandingProps {
  registrationEnabled?: boolean
  onNavigate: (view: View) => void
  onHeroVisibilityChange?: (overHero: boolean) => void
}

interface DetailDialogData {
  tag: string
  title: string
  summary: string
  points: string[]
}

const SCENE_IDS = [
  'scene-hero',
  'scene-manifesto',
  'scene-pipeline',
  'scene-capabilities',
  'scene-deliverables',
  'scene-scenarios',
  'scene-finale',
] as const

export default function EditorialLanding({
  registrationEnabled = true,
  onNavigate,
  onHeroVisibilityChange,
}: EditorialLandingProps) {
  const locale = useLocale()
  const en = locale === 'en'

  const [manifestoOpen, setManifestoOpen] = useState(false)
  const [activeScene, setActiveScene] = useState(0)
  const [activePhaseIdx, setActivePhaseIdx] = useState(0)
  const [dialog, setDialog] = useState<DetailDialogData | null>(null)

  const heroRef = useRef<HTMLElement | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const topProgressRef = useRef<HTMLDivElement | null>(null)
  const ropeFillRef = useRef<HTMLDivElement | null>(null)
  const phaseRefs = useRef<Array<HTMLButtonElement | null>>([])
  const lastOverHeroRef = useRef<boolean | null>(null)
  const lastSceneRef = useRef(0)
  const lastPhaseRef = useRef(0)

  // 1. Hardware-accelerated native hero video (auto-pauses off-screen, hidden tab, or reduced motion)
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    if (reduced) {
      video.pause()
      return
    }

    let visible = true
    const syncPlayback = () => {
      if (visible && !document.hidden) {
        video.play().catch(() => {})
      } else {
        video.pause()
      }
    }

    const io = new IntersectionObserver(
      ([entry]) => {
        visible = Boolean(entry?.isIntersecting)
        syncPlayback()
      },
      { threshold: 0.05 },
    )
    if (heroRef.current) io.observe(heroRef.current)

    document.addEventListener('visibilitychange', syncPlayback)
    syncPlayback()

    return () => {
      io.disconnect()
      document.removeEventListener('visibilitychange', syncPlayback)
      video.pause()
    }
  }, [])

  // 2. Zero-React-rerender scroll engine (DOM CSS var writes for progress; state only on discrete crossings)
  useEffect(() => {
    let raf = 0

    const update = () => {
      raf = 0
      const scrollY = window.scrollY
      const docHeight = Math.max(1, document.documentElement.scrollHeight - window.innerHeight)
      const progress = Math.min(1, Math.max(0, scrollY / docHeight))
      const pStr = progress.toFixed(4)

      if (topProgressRef.current) {
        topProgressRef.current.style.setProperty('--cindy-scroll-p', pStr)
      }
      if (ropeFillRef.current) {
        ropeFillRef.current.style.setProperty('--cindy-scroll-p', pStr)
      }

      const heroRect = heroRef.current?.getBoundingClientRect()
      const overHero = heroRect ? heroRect.bottom > 64 : false
      if (lastOverHeroRef.current !== overHero) {
        lastOverHeroRef.current = overHero
        onHeroVisibilityChange?.(overHero)
      }

      const vh = window.innerHeight || 800
      let currentIdx = 0
      if (scrollY >= docHeight - 36) {
        currentIdx = SCENE_IDS.length - 1
      } else {
        SCENE_IDS.forEach((id, idx) => {
          const el = document.getElementById(id)
          if (el && el.getBoundingClientRect().top <= vh * 0.48) {
            currentIdx = idx
          }
        })
      }
      if (lastSceneRef.current !== currentIdx) {
        lastSceneRef.current = currentIdx
        setActiveScene(currentIdx)
      }

      let readingIdx = 0
      phaseRefs.current.forEach((node, idx) => {
        if (node && node.getBoundingClientRect().top <= vh * 0.54) {
          readingIdx = idx
        }
      })
      if (lastPhaseRef.current !== readingIdx) {
        lastPhaseRef.current = readingIdx
        setActivePhaseIdx(readingIdx)
      }
    }

    const onScroll = () => {
      if (!raf) raf = window.requestAnimationFrame(update)
    }

    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll, { passive: true })
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      if (raf) window.cancelAnimationFrame(raf)
      lastOverHeroRef.current = null
      onHeroVisibilityChange?.(false)
    }
  }, [onHeroVisibilityChange])

  // Escape closes dialogs cleanly
  useEffect(() => {
    if (!dialog && !manifestoOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        playSound('ui.drawerClose')
        if (dialog) setDialog(null)
        else if (manifestoOpen) setManifestoOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [dialog, manifestoOpen])

  const jumpTo = (id: string) => {
    const el = document.getElementById(id)
    if (!el) return
    playSound('ui.click')
    const top = Math.max(0, window.scrollY + el.getBoundingClientRect().top)
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    window.scrollTo({ top, behavior: reduced ? 'instant' : 'smooth' })
  }

  const rules = en
    ? [
        { num: '01', title: 'Minimal Auditable Structure', desc: 'Planner, Analyst, Reflection, and Report run as explicit bounded stages—no hidden autonomous loops.' },
        { num: '02', title: 'Live Plan & Budget Control', desc: 'Tasks have no time or spending limits by default. Track actual usage and set limits when needed.' },
        { num: '03', title: 'Source-Level Claim Binding', desc: 'Every core claim links directly to retained passages, PDF crops, and immutable parse versions.' },
        { num: '04', title: 'Resumable Checkpoints & Receipts', desc: 'Paid provider receipts and Redis/PostgreSQL checkpoints let interrupted long tasks resume without blind replay.' },
        { num: '05', title: 'Hybrid Retrieval & Tree Reasoning', desc: 'Combines BM25s, pgvector, RRF, Cross-Encoder reranking, RAPTOR hierarchy, LATS, and Co-STORM perspectives.' },
        { num: '06', title: 'Skill & Preference Evolution', desc: 'Versioned stage Skills, AWM workflow recall, and owner-scoped preferences improve repeat research safely.' },
      ]
    : [
        { num: '01', title: '最小可核查结构', desc: 'Planner、Analyst、Reflection、Report 以显式边界协同，拒绝黑盒空转与无效抽象堆叠。' },
        { num: '02', title: '计划与预算全程可控', desc: '研究时长和预算默认无上限。可查看实际用量，按需设置 Token、工具次数和时长上限。' },
        { num: '03', title: '原文级主张对齐', desc: '每条关键判断均绑定已保留原文片段、论文原图裁片与不可变解析版本，一键回查出处。' },
        { num: '04', title: '持久检查点与调用收据', desc: '基于 Redis/PostgreSQL 持久检查点与付费收据对账，长任务暂停或中断后无损续接。' },
        { num: '05', title: '混合召回与层次推理', desc: '融合 BM25s、pgvector、RRF 精排，以及 Co-STORM 知识树、RAPTOR 层次索引与 LATS 树搜索。' },
        { num: '06', title: '方法库与偏好持续适配', desc: '45+ 分阶段研究 Skill、AWM 工作流检索与租户隔离偏好记忆，让同类研究越用越顺手。' },
      ]

  const phases = en
    ? [
        { num: '01', short: 'PLAN', code: 'PHASE 01 · PLAN', title: 'Structured Contract & Dynamic DAG', desc: 'Confirm scope, sources, discipline weights and optional limits. Inspect the resulting plan and its Co-STORM perspectives.' },
        { num: '02', short: 'GATHER', code: 'PHASE 02 · GATHER', title: 'Multi-Channel & Private RAG Intake', desc: 'Parallel web/academic reading plus optional owner-scoped internal RAG (BM25s + vector + RRF + rerank) with full-text retention.' },
        { num: '03', short: 'ANALYZE', code: 'PHASE 03 · ANALYZE', title: 'Phased Deep Reading & Synthesis', desc: 'Read full papers and retained sources per sub-question, extracting mechanisms, experimental conditions, baselines, and timelines.' },
        { num: '04', short: 'VERIFY', code: 'PHASE 04 · VERIFY', title: 'Claim Alignment & Approval Gates', desc: 'Audit claims against literal spans, trigger targeted single-section or single-figure repairs, and enforce MCP approval gates.' },
        { num: '05', short: 'DELIVER', code: 'PHASE 05 · DELIVER', title: 'Multi-Format Illustrated Delivery', desc: 'Export main report, appendix, original figure crops, interactive charts, offline HTML, PDF, PPTX decks, and source ZIP packages.' },
      ]
    : [
        { num: '01', short: '规划', code: 'PHASE 01 · 规划与契约', title: '需求冻结与动态 DAG 编排', desc: '开始前确定研究范围和评价权重，按需设置用量上限。系统根据问题生成任务依赖图与 Co-STORM 多视角清单。' },
        { num: '02', short: '取证', code: 'PHASE 02 · 取证与召回', title: '公开取证与私域 RAG 混合检索', desc: '按 DAG 并发执行网页/论文全文读取，按需叠加 BM25s + 向量 + RRF + Cross-Encoder 私域资料召回。' },
        { num: '03', short: '深读', code: 'PHASE 03 · 深读与研判', title: '分阶段原文深读与层次综合', desc: '围绕子问题逐篇提取技术机制、实验条件、基线对比与多类别演进事件，结合 RAPTOR 与 LATS 补全证据缺口。' },
        { num: '04', short: '核验', code: 'PHASE 04 · 核验与门控', title: '逐主张原文核对与受控审批', desc: '核验每条结论与原文锚点，支持局部改句与单图定向修订，高风险 MCP 操作强制触发人工审批门控。' },
        { num: '05', short: '交付', code: 'PHASE 05 · 图文交付', title: '多格式图文报告与资料包导出', desc: '同一份核验稿件同步交付主文/技术附录、原论文图块、可比实验图，以及 Markdown / 离线 HTML / PDF / PPTX / ZIP。' },
      ]

  const podiumItems: Array<{ tier: string; tag: string; metric: string; title: string; desc: string; detail: DetailDialogData }> = en
    ? [
        {
          tier: 'is-tier-1',
          tag: 'CORE RUNTIME',
          metric: 'Resumable',
          title: 'Trusted Continuation Runtime',
          desc: 'Redis/PostgreSQL checkpoints, paid-call receipts, live SSE tracing and optional task limits.',
          detail: {
            tag: 'CORE RUNTIME · TIER 01',
            title: 'Trusted Continuation Runtime',
            summary: 'Long research jobs never lose progress on pause, network drop, or rate limits.',
            points: [
              'Persistent LangGraph checkpoints backed by Redis & PostgreSQL.',
              'Paid call receipts prevent blind duplicate billing on resume.',
              'Governed MCP SDK executor with JSON Schema validation and human approval gates.',
            ],
          },
        },
        {
          tier: 'is-tier-2',
          tag: 'REASONING',
          metric: 'RAPTOR + LATS',
          title: 'Hierarchical Evidence Reasoning',
          desc: 'Combine RAPTOR clustering trees, LATS UCT+BM25 value search, Co-STORM trees, and Self-RAG protocols.',
          detail: {
            tag: 'REASONING · TIER 02',
            title: 'Hierarchical Evidence Reasoning',
            summary: 'Structure large corpora without losing verbatim source attribution.',
            points: [
              'RAPTOR recursive UMAP/PCA + BIC GMM clustering navigates back to exact original spans.',
              'LATS blends novel full-text material gain with BM25s query relevance scoring.',
              'Co-STORM interactive knowledge tree supports user-guided follow-up injection.',
            ],
          },
        },
        {
          tier: 'is-tier-3',
          tag: 'ADAPTATION',
          metric: '45+ Skills',
          title: 'Workflow & Preference Evolution',
          desc: 'Owner-isolated preferences, cross-task Reflexion episodic memory, and AWM workflow ranking.',
          detail: {
            tag: 'ADAPTATION · TIER 03',
            title: 'Workflow & Preference Evolution',
            summary: 'Capture lessons from past runs without breaking tenant isolation or permission boundaries.',
            points: [
              'Explicit user preference defaults saved per owner via /preferences/me.',
              'Cross-task Reflexion episodic memory recalled via BM25s as advisory context.',
              'AWM workflow candidates saved as disabled v1 Skills until explicitly enabled by the owner.',
            ],
          },
        },
        {
          tier: 'is-tier-4',
          tag: 'DELIVERY',
          metric: 'PDF · HTML · PPTX',
          title: 'Illustrated Multi-Format Output',
          desc: 'Faceted experiment charts, multi-event timelines, PyMuPDF figure crops, and controlled PPTX/PDF export.',
          detail: {
            tag: 'DELIVERY · TIER 04',
            title: 'Illustrated Multi-Format Output',
            summary: 'Every chart and slide is generated from frozen, citation-bound data.',
            points: [
              'Declarative Matplotlib renderer: experiment comparisons, multi-event timelines, heatmaps, scatter, radar, multi-panel.',
              'Local PyMuPDF figure layout fallback crops original paper figures cleanly.',
              'Controlled python-pptx deck exporter plus content-stripped PPTX/HTML/DOCX/PDF layout import.',
            ],
          },
        },
      ]
    : [
        {
          tier: 'is-tier-1',
          tag: 'CORE RUNTIME',
          metric: '可信续接',
          title: '断点续作与预算运行时',
          desc: 'Redis/PostgreSQL 持久检查点、付费调用收据、实时 SSE 追踪与可选的任务额度。',
          detail: {
            tag: 'CORE RUNTIME · 核心底座',
            title: '断点续作与预算运行时',
            summary: '长研究任务在暂停、断流或限流后无需推倒重来，保留全部已取证材料与原账本。',
            points: [
              'Redis / PostgreSQL 双层持久检查点，避免静默退回内存丢失进度。',
              '先核对调用收据再续作，杜绝状态不明请求的盲目重复计费。',
              '接入官方 MCP SDK 受控执行器，写操作与高风险调用强绑定人工审批。',
            ],
          },
        },
        {
          tier: 'is-tier-2',
          tag: 'REASONING',
          metric: '层次推理',
          title: 'RAPTOR · LATS · Co-STORM',
          desc: '层次聚类索引、UCT+语义价值树搜索、Co-STORM 交互知识树与 BM25s 混合召回。',
          detail: {
            tag: 'REASONING · 证据推理',
            title: '多视角与层次化证据推理',
            summary: '在百篇级语料与多维开放问题中同时保证全局结构清晰与原文定位精准。',
            points: [
              'RAPTOR 递归摘要仅作导航，所有结论均回溯至原始文本片段。',
              'LATS 结合全文材料增量与 BM25s 相关性打分选择高价值补证动作。',
              'Co-STORM 知识树支持用户随时注入研究引导，动态调整探索重点。',
            ],
          },
        },
        {
          tier: 'is-tier-3',
          tag: 'ADAPTATION',
          metric: '45+ 方法',
          title: '工作流与偏好持续适配',
          desc: '个人研究偏好记忆、跨任务 Reflexion 情景经验、AWM 工作流排序与版本回退。',
          detail: {
            tag: 'ADAPTATION · 持续进化',
            title: '工作流与用户偏好持续适配',
            summary: '在严格的租户隔离与权限边界内复用历史经验，不让模型越权自我发布。',
            points: [
              '个人渠道、深度、模板与格式偏好按账号持久化，新任务自动沿用且可覆盖。',
              'Reflexion 跨任务情景记忆按 BM25s 召回历史避坑经验供 Planner 参考。',
              'AWM 归纳的工作流默认存为禁用 v1 技能，经用户审阅启用后才进入冻结目录。',
            ],
          },
        },
        {
          tier: 'is-tier-4',
          tag: 'DELIVERY',
          metric: '多格式交付',
          title: '图文报告与 PPTX 导出',
          desc: '可比实验分面图、多事件时间轴、PyMuPDF 论文原图裁切及 PDF / HTML / PPTX 一键导出。',
          detail: {
            tag: 'DELIVERY · 交付体系',
            title: '多格式图文与受控演示文稿交付',
            summary: '每张图表与每页幻灯片均绑定冻结数据与引用编号，杜绝脱离证据的臆造图表。',
            points: [
              '支持可比实验图、多事件时间轴、热力图、散点取舍图、雷达图与多面板对比图。',
              '内置 PyMuPDF 原论文图块本地裁切，告别粗糙整页预览。',
              '支持 PPTX 原生样例版式导入（自动剥离原正文与宏）以及受控 PPTX 报告导出。',
            ],
          },
        },
      ]

  const deliverables = en
    ? [
        { tag: 'MARKET INTEL', title: '2025 AI Coding Assistants Benchmark', desc: 'Source-linked pricing matrix, enterprise blockers, and verified citation cards.', target: 'login' as View },
        { tag: 'ACADEMIC SURVEY', title: 'LLM Serving: DistServe & dLoRA Review', desc: 'Full-paper mechanism table, PyMuPDF figure crops, and reproduction checklist.', target: 'login' as View },
        { tag: 'TECH COMPARISON', title: 'Hybrid BM25s + pgvector RAG Latency', desc: 'Faceted experiment comparison charts separated by hardware & dataset conditions.', target: 'login' as View },
        { tag: 'MULTI-EVENT', title: 'Open-Weights Model Evolution Timeline', desc: 'Typed events across paper publication, open-source release, and deployment.', target: 'login' as View },
        { tag: 'PPTX EXPORT', title: 'Executive Deck Export (/report.pptx)', desc: 'Controlled 16:9 presentation generated from reviewed findings and figure PNGs.', target: 'login' as View },
        { tag: 'PRIVATE RAG', title: 'Batch PDF Intake + Versioned Reuse', desc: 'Per-file work_id metadata, incremental corpus reuse, and legacy TSV import.', target: 'login' as View },
        { tag: 'CO-STORM TREE', title: 'Interactive Perspective Knowledge Map', desc: 'Inspect admitted passages per research question and inject follow-up guidance.', target: 'login' as View },
        { tag: 'ARCHITECTURE', title: '9-Topic Interactive System Blueprint', desc: 'Step-by-step live walkthrough of DAG planning, ACI boundaries, and recovery.', target: 'technology' as View },
      ]
    : [
        { tag: '市场与竞品对标', title: 'AI 编程助手全球格局与定价对标表', desc: '带数据时间、统计口径与原始出处链接的可核查竞品矩阵。', target: 'login' as View },
        { tag: '高校科研综述', title: '大模型推理优化（DistServe / dLoRA）复现清单', desc: '逐篇核对原文机构署名、提取代码/数据集/硬件配置与原论文图块。', target: 'login' as View },
        { tag: '实验数据对照', title: '混合检索 BM25s + pgvector 延迟与召回分面图', desc: '严格按实验条件分组展示，不跨条件强行排名，保留缺失值。', target: 'login' as View },
        { tag: '多事件时间轴', title: '多智能体框架发表、开源与部署演进轴', desc: '区分论文发表、版本发布、开源与正式合作 6 类事件及日期精度。', target: 'login' as View },
        { tag: 'PPTX 演示导出', title: '受控 16:9 研究汇报幻灯片自动生成', desc: '直接从已审核结论与渲染图块导出标准 PPTX，支持自定义版式导入。', target: 'login' as View },
        { tag: '私域资料库', title: '批量 PDF 入库与跨研究增量复用', desc: '逐文件标注作品 ID 与书目/摘要/全文类型，支持旧 JSON/TSV 目录导入。', target: 'login' as View },
        { tag: 'CO-STORM 知识树', title: '多视角原文整理与用户实时引导', desc: '按子问题聚合已保留原文与未解追问，随时注入新关注方向。', target: 'login' as View },
        { tag: '交互式技术架构', title: '全景架构与 8 大核心机制单步演示', desc: '可暂停、可单步查看规划、取证、审核、预算与安全边界的真实代码落点。', target: 'technology' as View },
      ]

  const scenarioGroups = en
    ? [
        { tier: 'ENTERPRISE · CI', title: 'Market & Competitive Intelligence', desc: 'Track public filings, product launches, and benchmarks into verifiable comparison tables with explicit dates and scopes.', chips: ['Benchmark Matrix', 'Multi-Event Timeline', 'PPTX Deck'] },
        { tier: 'ACADEMIA · RESEARCH', title: 'Literature Review & Reproduction', desc: 'Verify original author affiliations, crop paper architecture diagrams, and compile hardware/dataset reproduction lists.', chips: ['PyMuPDF Crops', 'Faceted Charts', 'Full-Text Audit'] },
        { tier: 'STUDENTS · DISCOVERY', title: 'Topic Scoping & Deep Reading', desc: 'Narrow broad interests into testable questions via Co-STORM knowledge trees and source-anchored reading notes.', chips: ['Co-STORM Tree', 'RAPTOR Index', 'Source Notes'] },
      ]
    : [
        { tier: '企业 · 市场与竞争情报', title: '合法采集公开情报与竞品对标', desc: '围绕公开年报、产品公告与技术博客形成带时间口径与原始链接的对标表，一键导出 PPTX/PDF 汇报。', chips: ['竞品对标表', '多事件时间轴', 'PPTX 导出'] },
        { tier: '高校 · 科研综述与复现', title: '梳理细分脉络与实验对照清单', desc: '自动核实论文原文署名与实验条件，本地裁切原论文架构图与数据图，杜绝摘要幻觉与遗漏。', chips: ['原论文图块裁切', '可比实验分面图', '逐主张核验'] },
        { tier: '学生 · 选题与文献精读', title: '收窄研究选题与带出处阅读笔记', desc: '借助 Co-STORM 多视角知识树与 RAPTOR 层次检索快速定位关键段落，把宽泛兴趣收窄为可验证开题切入点。', chips: ['Co-STORM 知识树', 'RAPTOR 层次检索', '原文阅读笔记'] },
      ]

  return (
    <>
      <div ref={topProgressRef} className="cindy-scroll-progress" aria-hidden="true" />

      {/* Calm Edge Chapter Rail */}
      <aside className="di-scroll-rope" aria-label={en ? 'Page chapters' : '页面章节导航'}>
        <div className="di-rope-track">
          <div ref={ropeFillRef} className="di-rope-fill" />
        </div>
        <div className="di-rope-dots">
          {SCENE_IDS.map((id, idx) => (
            <button
              key={id}
              type="button"
              className={`di-rope-dot ${activeScene === idx ? 'is-active' : ''}`}
              onClick={() => jumpTo(id)}
              aria-label={`Section ${idx + 1}`}
              title={`0${idx + 1}`}
            />
          ))}
        </div>
      </aside>

      <div className="di-journey">
        {/* ==================== SCENE 01: CINDY OBSIDIAN HERO ==================== */}
        <section id="scene-hero" ref={heroRef} data-stage="true" className="di-scene di-scene--ink di-scene-hero">
          <div className="di-hero-media-wrap" aria-hidden="true">
            <video
              ref={videoRef}
              className="di-hero-video"
              muted
              loop
              playsInline
              preload="metadata"
              poster="/media/adrs-intro/poster.png"
            >
              <source src="/media/adrs-intro/adrs-intro-30s-v2.webm" type="video/webm" />
              <source src="/media/adrs-intro/adrs-intro-30s-v2.mp4" type="video/mp4" />
            </video>
            <div className="di-hero-scrim" />
          </div>

          <div className="di-scene-inner">
            <div className="di-hero-grid">
              <div>
                <div className="di-eyebrow">
                  <span>ADRS v1.3 · IN SOURCES WE TRUST</span>
                </div>
                <h1 className="di-hero-title">
                  {en ? (
                    <>
                      Traceable Deep Research, <span className="accent">Source-First</span>.
                    </>
                  ) : (
                    <>
                      可追溯的<span className="accent">深度研究</span>工作台
                    </>
                  )}
                </h1>
                <p className="di-hero-lead">
                  {en
                    ? 'Transparent planning, hybrid BM25s + vector retrieval, verifiable claim-to-source alignment, resumable checkpoints, and illustrated PDF/HTML/PPTX delivery.'
                    : '规划、取证、深读、核验与图文成稿全流程透明可控。每一条核心判断均可回查原文段落与原论文图块，长任务支持断点无损续接。'}
                </p>

                <div className="di-hero-ctas">
                  <button
                    type="button"
                    className="di-cindy-cta"
                    data-cindy-magnetic=""
                    onClick={() => {
                      playSound('ui.click')
                      onNavigate('login')
                    }}
                  >
                    <span>{en ? 'Enter Research Workspace' : '登录并进入深度研究工作台'}</span>
                    <Icon name="arrow" size={18} />
                  </button>
                  <button
                    type="button"
                    className="di-cindy-cta di-cindy-cta--line"
                    onClick={() => {
                      playSound('ui.click')
                      onNavigate(registrationEnabled ? 'register' : 'technology')
                    }}
                  >
                    <span>
                      {registrationEnabled
                        ? en
                          ? 'Create Account'
                          : '免费注册账号'
                        : en
                          ? 'System Architecture'
                          : '交互式技术架构'}
                    </span>
                    <span aria-hidden="true">↗</span>
                  </button>
                </div>

                <div className="di-hero-meta">
                  <span>BM25s + PGVECTOR</span>
                  <span>RAPTOR · LATS · CO-STORM</span>
                  <span>RESUMABLE CHECKPOINTS</span>
                  <span>PDF · HTML · PPTX</span>
                </div>
              </div>

              <div className="di-hero-float-card" data-cindy-spot="">
                <div className="di-hero-card-kicker">
                  <span>ADRS PIPELINE // 05 STAGES</span>
                  <span className="live-dot">
                    <i aria-hidden="true" />
                    READY
                  </span>
                </div>
                <div className="di-hero-stage-pills" aria-label={en ? 'Five stages' : '五阶段流程'}>
                  {phases.map((phase) => (
                    <div key={phase.num} className="di-hero-stage-pill">
                      <small>{phase.num}</small>
                      <span>{phase.short}</span>
                    </div>
                  ))}
                </div>
                <p style={{ margin: 0, fontSize: 13.2, lineHeight: 1.65, color: '#9895a6' }}>
                  {en
                    ? 'Every stage is explicit, inspectable, and interruptible—switch models per stage or pause mid-run without losing verified passages.'
                    : '每个阶段边界清晰、随时可暂停与续接；支持按阶段编排模型路由，且所有核验原文与原图均持久留痕。'}
                </p>
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="di-hero-reveal-btn"
                    onClick={() => {
                      playSound('ui.modalOpen')
                      setManifestoOpen(true)
                    }}
                  >
                    <span>{en ? 'Read Core Manifesto' : '阅读核心主张'}</span>
                    <span aria-hidden="true">↗</span>
                  </button>
                  <button
                    type="button"
                    className="di-hero-reveal-btn"
                    onClick={() => jumpTo('scene-pipeline')}
                  >
                    <span>{en ? '5-Stage Pipeline' : '查看五阶段流程'}</span>
                    <span aria-hidden="true">↓</span>
                  </button>
                </div>
              </div>
            </div>

            <div className="di-scroll-cue" aria-hidden="true">
              <i />
              <span>SCROLL</span>
            </div>
          </div>
        </section>

        {/* ==================== SCENE 02: WARM ARCHIVAL CREAM MANIFESTO ==================== */}
        <section id="scene-manifesto" className="di-scene di-scene--cream">
          <div className="di-scene-inner">
            <div className="di-manifesto-grid">
              <div data-reveal="">
                <div className="di-eyebrow">
                  <span>02 · {en ? 'DESIGN PRINCIPLES' : '真实痛点与设计准则'}</span>
                </div>
                <h2 className="di-section-title">
                  {en ? (
                    <>
                      Every claim <span className="di-ink-mark">grounded</span>, every step visible.
                    </>
                  ) : (
                    <>
                      让研究过程<span className="di-ink-mark">摆在眼前</span>
                      <br />
                      把证据带进交付
                    </>
                  )}
                </h2>
                <p className="di-section-lead">
                  {en
                    ? 'Generic AI search hides retrieval blind spots, drifts off-topic on open questions, and loses work when long runs fail. DeepIntel makes plans, evidence coverage, and budget explicit.'
                    : '主流深度研究常面临取证漏证、摘要失真、长任务失控与经验难复用。DeepIntel 将每一步计划调整、原文定位与用量消耗全部透明化。'}
                </p>

                <div className="di-snapshot-card" data-cindy-spot="">
                  <div className="di-eyebrow" style={{ marginBottom: 14 }}>
                    <span>SYSTEM SNAPSHOT</span>
                  </div>
                  <div className="di-snapshot-grid">
                    <div>
                      <div className="di-snapshot-label">{en ? 'STAGE SKILLS' : '预置研究方法'}</div>
                      <div className="di-snapshot-val">45+</div>
                    </div>
                    <div>
                      <div className="di-snapshot-label">{en ? 'EXPORT FORMATS' : '交付产物格式'}</div>
                      <div className="di-snapshot-val">MD · HTML · PDF · PPTX</div>
                    </div>
                    <div>
                      <div className="di-snapshot-label">{en ? 'RETRIEVAL' : '混合检索栈'}</div>
                      <div className="di-snapshot-val">BM25s + Vector + RRF</div>
                    </div>
                    <div>
                      <div className="di-snapshot-label">{en ? 'CONTINUITY' : '断点续接引擎'}</div>
                      <div className="di-snapshot-val">Redis / PG Ckpt</div>
                    </div>
                  </div>
                </div>
              </div>

              <div className="di-manifesto-rules" data-reveal="" data-reveal-delay="1">
                {rules.map((item) => (
                  <div key={item.num} className="di-rule-row">
                    <span className="di-rule-num">{item.num}</span>
                    <div>
                      <h3>{item.title}</h3>
                      <p>{item.desc}</p>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* ==================== SCENE 03: OBSIDIAN 5-STAGE TIMELINE ==================== */}
        <section id="scene-pipeline" className="di-scene di-scene--ink">
          <div className="di-scene-inner">
            <div className="di-timeline-grid">
              <div className="di-timeline-sticky" data-reveal="">
                <div className="di-eyebrow">
                  <span>03 · {en ? 'FROM QUERY TO DELIVERY' : '从问题到可核查报告'}</span>
                </div>
                <h2 className="di-section-title">
                  {en ? (
                    <>
                      Five <span className="di-ink-mark">auditable</span> research phases
                    </>
                  ) : (
                    <>
                      五阶段<span className="di-ink-mark">透明编排</span>，步步留痕
                    </>
                  )}
                </h2>
                <p className="di-section-lead">
                  {en
                    ? 'Scroll or click each stage to inspect how LangGraph state transitions, bounded DAG dependencies, and evidence gates work together.'
                    : '滚动或点击右侧节点，查看 LangGraph 状态流转、动态 DAG 依赖与原文审核闸口如何串联整个研究生命周期。'}
                </p>
                <button
                  type="button"
                  className="di-cindy-cta"
                  onClick={() => {
                    playSound('ui.click')
                    onNavigate('technology')
                  }}
                >
                  <span>{en ? 'Launch Interactive Architecture' : '打开交互式技术原理图'}</span>
                  <Icon name="arrow" size={16} />
                </button>
              </div>

              <div className="di-timeline-spine">
                {phases.map((phase, idx) => (
                  <button
                    key={phase.num}
                    ref={(el) => {
                      phaseRefs.current[idx] = el
                    }}
                    type="button"
                    data-cindy-spot=""
                    className={`di-phase-card ${activePhaseIdx === idx ? 'is-reading' : ''}`}
                    onClick={() => {
                      playSound('ui.tab')
                      setActivePhaseIdx(idx)
                    }}
                  >
                    <span className="di-phase-node">{phase.num}</span>
                    <div className="di-phase-meta">{phase.code}</div>
                    <h3>{phase.title}</h3>
                    <p>{phase.desc}</p>
                  </button>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* ==================== SCENE 04: WARM CREAM CAPABILITY MATRIX ==================== */}
        <section id="scene-capabilities" className="di-scene di-scene--cream">
          <div className="di-scene-inner">
            <div data-reveal="">
              <div className="di-eyebrow">
                <span>04 · {en ? 'CORE CAPABILITIES' : '四大核心能力矩阵'}</span>
              </div>
              <h2 className="di-section-title">
                {en ? (
                  <>
                    Built for <span className="di-ink-mark">complex</span> real-world research
                  </>
                ) : (
                  <>
                    为复杂深度研究打造的<span className="di-ink-mark">四重底座</span>
                  </>
                )}
              </h2>
              <p className="di-section-lead">
                {en
                  ? 'Click the ⓘ icon on any card to inspect concrete engineering contracts and verification boundaries.'
                  : '点击任一卡片右上角 ⓘ，查看已落地的工程契约、开源能力与运行边界。'}
              </p>
            </div>

            <div className="di-podium-grid">
              {podiumItems.map((item, idx) => (
                <article
                  key={item.title}
                  className={`di-podium-card ${item.tier}`}
                  data-cindy-spot=""
                  data-reveal=""
                  data-reveal-delay={String(idx % 4)}
                >
                  <div>
                    <div className="di-podium-top">
                      <span className="di-podium-tag">{item.tag}</span>
                      <button
                        type="button"
                        className="di-info-trigger"
                        onClick={() => {
                          playSound('ui.modalOpen')
                          setDialog(item.detail)
                        }}
                        aria-label={`${en ? 'Details for' : '查看详情：'} ${item.title}`}
                      >
                        i
                      </button>
                    </div>
                    <div className="di-podium-metric">{item.metric}</div>
                    <h3>{item.title}</h3>
                  </div>
                  <p className="di-podium-desc">{item.desc}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        {/* ==================== SCENE 05: OBSIDIAN DELIVERABLES GRID ==================== */}
        <section id="scene-deliverables" className="di-scene di-scene--ink">
          <div className="di-scene-inner">
            <div data-reveal="">
              <div className="di-eyebrow">
                <span>05 · {en ? 'RESEARCH DELIVERABLES' : '研究产物与交付形态'}</span>
              </div>
              <h2 className="di-section-title">
                {en ? (
                  <>
                    Beyond plain text: <span className="di-ink-mark">charts, crops & decks</span>
                  </>
                ) : (
                  <>
                    不止长文：<span className="di-ink-mark">图表、原图块与 PPTX</span> 同稿交付
                  </>
                )}
              </h2>
              <p className="di-section-lead">
                {en
                  ? 'Every deliverable card below links directly into the workspace or interactive architecture walkthrough.'
                  : '点击任意交付样例直接登录体验，或进入交互式技术架构页查看完整实现路径。'}
              </p>
            </div>

            <div className="di-deliverable-grid">
              {deliverables.map((card, i) => (
                <button
                  key={card.title}
                  type="button"
                  className="di-film-card"
                  data-cindy-spot=""
                  data-reveal=""
                  data-reveal-delay={String(i % 4)}
                  onClick={() => {
                    playSound('ui.click')
                    onNavigate(card.target)
                  }}
                >
                  <span className="di-film-tag">{card.tag}</span>
                  <strong>{card.title}</strong>
                  <span>{card.desc}</span>
                </button>
              ))}
            </div>
          </div>
        </section>

        {/* ==================== SCENE 06: WARM CREAM SCENARIOS & OPEN STACK ==================== */}
        <section id="scene-scenarios" className="di-scene di-scene--cream">
          <div className="di-scene-inner">
            <div data-reveal="">
              <div className="di-eyebrow">
                <span>06 · {en ? 'WHO IT SERVES' : '同一套能力，服务三类真实场景'}</span>
              </div>
              <h2 className="di-section-title">
                {en ? 'Enterprises, faculty, and students' : '企业看市场，教师比方法，学生找选题'}
              </h2>
              <p className="di-section-lead">
                {en
                  ? 'Powered by an open, inspectable stack: LangGraph, FastAPI, PostgreSQL + pgvector, BM25s, Playwright, PyMuPDF, UMAP/scikit-learn, official MCP SDK, Matplotlib, and python-pptx.'
                  : '底层由透明可核查的开源技术栈支撑：LangGraph、FastAPI、PostgreSQL + pgvector、BM25s、Playwright、PyMuPDF、UMAP/scikit-learn、MCP SDK、Matplotlib 与 python-pptx。'}
              </p>
            </div>

            <div className="di-partner-groups">
              {scenarioGroups.map((grp, i) => (
                <div key={grp.title} className="di-partner-card" data-cindy-spot="" data-reveal="" data-reveal-delay={String(i)}>
                  <span className="di-partner-tier">{grp.tier}</span>
                  <h3>{grp.title}</h3>
                  <p>{grp.desc}</p>
                  <div className="di-partner-chips">
                    {grp.chips.map((c) => (
                      <span key={c} className="di-partner-chip">
                        {c}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* ==================== SCENE 07: OBSIDIAN FINALE & FOOTER ==================== */}
        <section id="scene-finale" className="di-scene di-scene--ink di-scene-finale">
          <div className="di-scene-inner">
            <div className="di-finale-box" data-reveal="">
              <div className="di-eyebrow" style={{ justifyContent: 'center' }}>
                <span>07 · {en ? 'YOUR NEXT REPORT' : '开启你的下一份深度研究'}</span>
              </div>
              <h2 className="di-finale-title">
                {en ? (
                  <>
                    The next verifiable report starts <span className="di-ink-mark">here</span>.
                  </>
                ) : (
                  <>
                    下一份可核查报告，<span className="di-ink-mark">由你发起</span>
                  </>
                )}
              </h2>
              <p className="di-section-lead" style={{ margin: '0 auto' }}>
                {en
                  ? 'Sign in to configure your model deck, upload private PDFs, compose stage Skills, and run a fully traceable research workflow.'
                  : '登录工作区配置个人模型牌组、管理私域资料与阶段 Skill，启动全链路可追溯、可暂停续接的深度研究任务。'}
              </p>
              <div className="di-finale-actions">
                <button
                  type="button"
                  className="di-cindy-cta"
                  data-cindy-magnetic=""
                  onClick={() => {
                    playSound('ui.click')
                    onNavigate('login')
                  }}
                >
                  <span>{en ? 'Log in to Workspace' : '登录工作区'}</span>
                  <Icon name="arrow" size={16} />
                </button>
                <button
                  type="button"
                  className="di-cindy-cta di-cindy-cta--line"
                  onClick={() => {
                    playSound('ui.click')
                    onNavigate('technology')
                  }}
                >
                  <span>{en ? 'Explore Architecture' : '浏览交互式架构'}</span>
                </button>
                <button
                  type="button"
                  className="di-cindy-cta di-cindy-cta--line"
                  onClick={() => jumpTo('scene-hero')}
                >
                  <span>{en ? 'Back to Top ↑' : '回到顶部 ↑'}</span>
                </button>
              </div>
            </div>
          </div>
        </section>

        <footer className="di-editorial-footer">
          <div className="di-footer-inner">
            <div className="di-footer-cols">
              <div>
                <div className="di-footer-wordmark">
                  DEEPINTEL<span>.</span>
                </div>
                <p className="di-footer-desc">
                  {en
                    ? 'Agentic Deep Research System (ADRS) — transparent planning, multi-source evidence binding, and resumable illustrated research delivery.'
                    : 'Agentic Deep Research System（ADRS）—— 透明研究规划、多源原文取证、可信断点续接与多格式图文交付平台。'}
                </p>
              </div>
              <nav className="di-footer-nav" aria-label={en ? 'Workspace Links' : '工作区导航'}>
                <div className="di-footer-nav-title">{en ? 'WORKSPACE' : '核心工作区'}</div>
                <button type="button" className="di-footer-link" onClick={() => onNavigate('login')}>
                  {en ? 'Start Research' : '研究工作台'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => onNavigate('documents')}>
                  {en ? 'Private Sources & RAG' : '私域资料库'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => onNavigate('skills')}>
                  {en ? 'Research Skills' : '技能方法库'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => onNavigate('technology')}>
                  {en ? 'System Architecture' : '交互式技术原理'}
                </button>
              </nav>
              <nav className="di-footer-nav" aria-label={en ? 'Section Anchors' : '页面章节'}>
                <div className="di-footer-nav-title">{en ? 'CHAPTERS' : '页面章节'}</div>
                <button type="button" className="di-footer-link" onClick={() => jumpTo('scene-manifesto')}>
                  02 · {en ? 'Design Principles' : '设计准则'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => jumpTo('scene-pipeline')}>
                  03 · {en ? '5-Stage Pipeline' : '五阶段流程'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => jumpTo('scene-capabilities')}>
                  04 · {en ? 'Core Capabilities' : '核心能力矩阵'}
                </button>
                <button type="button" className="di-footer-link" onClick={() => jumpTo('scene-deliverables')}>
                  05 · {en ? 'Deliverables' : '交付样例'}
                </button>
              </nav>
            </div>
            <div className="di-footer-bottom">
              <span>ADRS v1.3 · PolyForm Noncommercial 1.0.0</span>
              <span>{en ? 'IN SOURCES WE TRUST' : '知之为知之 · 不知则搜之'}</span>
            </div>
          </div>
        </footer>
      </div>

      {/* Calm Editorial Manifesto Overlay */}
      {manifestoOpen && (
        <div
          className="di-reveal-overlay"
          role="dialog"
          aria-modal="true"
          aria-label={en ? 'ADRS Manifesto' : 'ADRS 核心主张'}
          onClick={() => {
            playSound('ui.drawerClose')
            setManifestoOpen(false)
          }}
        >
          <div className="di-reveal-content" onClick={(e) => e.stopPropagation()}>
            <div className="di-eyebrow" style={{ justifyContent: 'center' }}>
              <span>ADRS · IN SOURCES WE TRUST</span>
            </div>
            <div className="di-reveal-slogan">
              {en ? '« Research Is All You Need »' : '「知之为知之 · 不知则搜之」'}
            </div>
            <p className="di-reveal-sub">
              {en
                ? 'Minimal auditable architecture, explicit research contracts, reliable ACI tool boundaries, and verbatim evidence traceability from first query to final chart.'
                : '搜而不思则罔，思而不搜则殆。以完成研究任务所需的最小结构，让用户看懂研究计划、控制真实预算，并把每条结论落到可核查的原始出处。'}
            </p>
            <div className="di-reveal-actions">
              <button
                type="button"
                className="di-cindy-cta"
                onClick={() => {
                  playSound('ui.click')
                  setManifestoOpen(false)
                  onNavigate('technology')
                }}
              >
                {en ? 'Open Interactive Architecture' : '查看交互式原理图'} ↗
              </button>
              <button
                type="button"
                className="di-cindy-cta di-cindy-cta--line"
                onClick={() => {
                  playSound('ui.drawerClose')
                  setManifestoOpen(false)
                }}
              >
                {en ? 'Back to Hero' : '返回首屏'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Capability Detail Modal */}
      {dialog && (
        <div
          className="di-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={dialog.title}
          onClick={() => {
            playSound('ui.drawerClose')
            setDialog(null)
          }}
        >
          <div className="di-modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="di-modal-head">
              <div>
                <div className="di-eyebrow" style={{ marginBottom: 6 }}>
                  <span>{dialog.tag}</span>
                </div>
                <h3 style={{ margin: 0, fontSize: 20, fontWeight: 700 }}>{dialog.title}</h3>
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={() => {
                  playSound('ui.drawerClose')
                  setDialog(null)
                }}
                aria-label={en ? 'Close dialog' : '关闭弹窗'}
              >
                <Icon name="close" size={17} />
              </button>
            </div>
            <div className="di-modal-body">
              <p style={{ margin: 0 }}>{dialog.summary}</p>
              <ul className="di-modal-points">
                {dialog.points.map((pt) => (
                  <li key={pt}>{pt}</li>
                ))}
              </ul>
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => {
                  playSound('ui.drawerClose')
                  setDialog(null)
                }}
              >
                {en ? 'Close' : '关闭'}
              </button>
              <button
                type="button"
                className="btn-primary"
                onClick={() => {
                  playSound('ui.click')
                  setDialog(null)
                  onNavigate('technology')
                }}
              >
                {en ? 'Inspect Architecture' : '查看架构实现'} →
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
