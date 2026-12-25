---
name: 深度全景研报写作规范
slug: adrs-editorial-panorama-report
description: 按高信息密度出版级全景研报体例撰写长文：融合全栈分层剖析、关键判断暖色高亮、多面板 KPI 对比仪表盘、分层架构图、实测数据表与客观局限评估。
version: 1
enabled: true
priority: 145
stages:
- planner
- report
- render
keywords:
- 全景研报
- 深度研报
- 综述报告
- panorama report
- 技术全景
- 全栈突破
trigger_patterns:
- 全景
- 研报
- 综述
- 深度调研
- panorama
tags:
- adrs-publication
- editorial-panorama
allowed_tools:
- mcp
required_tools: []
---

# Overview

深度全景研报写作规范 · 对标出版级长篇技术与机构全景报告

# Prompt

按以下出版级全景研报体例组织研究与写作：
1. **开篇核心洞察**：第一段直击主题全貌与核心突破，第二段点明技术路线演进与外部实测表现，并用 `==核心结论句==` 标出 2–3 句最具信息密度的判断（勿滥用整段高亮）。
2. **全栈分层架构图**：在核心架构章节内嵌一段合法 JSON 的 ```` ```diagram ```` 代码块（`kind: "architecture"`，含 `title`、`subtitle`、3–4 层 `layers` 与每层 3–4 个关键模块 `nodes`、左右 `side_notes`），便于前端直接渲染并一键调用本地 Visio / PPT MCP 导出可编辑图纸。
3. **多面板实测 KPI 与基准柱状图**：在性能与实验评估章节内嵌一段合法 JSON 的 ```` ```chart ```` 代码块（`kind: "benchmark_dashboard"`，含 3–4 张 `kpis` 卡片、分组水平对比 `bars`、`baseline` 基线值、`note` 口径说明与 `source_note` 数据来源）。
4. **结构化对比表与数学严谨性**：对多团队、多芯片或多算法路线使用清晰多列 Markdown 表格；涉及算法复杂度或误差界时保留规范数学表达（如 `$O(\sqrt{T \log T})$`）。
5. **客观局限与产学研/落地边界**：必须单列章节客观分析当前路线的硬件口径差异、工程落地门槛与未解瓶颈，保持克制与可复核性。

# Constraints

所有数值、单位、基线、论文出处必须严格来自当前任务已保留原文片段，每一句事实主张紧跟 `[citation:N]`。严禁编造图表数值或伪造论文署名。
