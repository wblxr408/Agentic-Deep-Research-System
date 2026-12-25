---
name: IEEE 双栏学术论文规范
slug: adrs-ieee-two-column-paper
description: 按 IEEE Transactions 双栏学术论文结构撰写研究报告，包含 Abstract、Index Terms、罗马数字章节、数学公式、跨栏架构图/实验表及规范编号文献。
version: 1
enabled: true
priority: 140
stages:
- report
- render
keywords:
- IEEE
- 双栏论文
- IEEEtran
- 学术论文
- two-column
- transactions
trigger_patterns:
- IEEE
- 双栏
- 论文格式
- IEEEtran
tags:
- adrs-publication
- ieee-two-column
allowed_tools:
- mcp
required_tools: []
---

# Overview

IEEE Transactions 双栏学术论文写作与排版规范

# Prompt

按标准 IEEE Transactions 期刊/顶会双栏论文规范组织内容：
1. **Abstract 与 Index Terms**：紧随标题后使用简明摘要段落（150–250 字）概括研究背景、核心发现、量化对比结果与局限，并给出 `**Index Terms—**` 关键词列表（4–6 个）。
2. **罗马数字主章节**：依次采用 `## I. INTRODUCTION`（或 `## I. 引言`）、`## II. BACKGROUND AND TAXONOMY`、`## III. SYSTEM ARCHITECTURE AND METHODOLOGY`、`## IV. QUANTITATIVE EVALUATION AND BENCHMARKING`、`## V. LIMITATIONS AND OPEN CHALLENGES`、`## VI. CONCLUSION`。
3. **跨栏图表声明**：使用标准 ```` ```diagram ```` 与 ```` ```chart ```` 块表达系统框图与消融/基准柱状图，导出 IEEE LaTeX (`IEEEtran`) 时自动以 `figure*` / `table*` 跨双栏排版。
4. **严谨定量论证**：清晰交代测试硬件、数据集、基线版本与统计口径，避免广告式形容词；所有事实主张以 `[citation:N]` 精确标注。

# Constraints

严格遵循可验证事实边界，不得臆测未收录文献的会议录用状态、作者顺位或实验环境。
