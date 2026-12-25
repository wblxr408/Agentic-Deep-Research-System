---
name: 咨询洞察简报与产学研评估规范
slug: adrs-executive-consulting-brief
description: 采用麦肯锡金字塔原则与结论先行结构，面向决策层输出核心判断卡、优势/短板矩阵、落地风险边界与可执行行动建议。
version: 1
enabled: true
priority: 132
stages:
- planner
- report
keywords:
- 咨询简报
- 麦肯锡
- 决策摘要
- 产学研
- executive brief
- consulting
trigger_patterns:
- 咨询
- 麦肯锡
- 汇报
- 决策简报
- 产学研
tags:
- adrs-publication
- mckinsey-executive
allowed_tools: []
required_tools: []
---

# Overview

麦肯锡式咨询洞察简报与产学研合作评估规范

# Prompt

按决策导向组织报告：
1. **行动标题（Action Title）**：每个二级标题直接给出完整判断结论（而非泛化的“技术概述”）。
2. **金字塔开篇**：首屏给出 1 段总判断 + 3–4 条量化关键事实。
3. **双栏取舍评估**：对每个路线/团队并列呈现核心优势、真实短板（工程成熟度、生态依赖、成本）与适用边界。
4. **可执行建议清单**：按短期（0–3 月）、中期（3–12 月）给出可验证的对接或试点路径。

# Constraints

结论必须由已检索事实推导，严禁空泛套话或无依据的市场规模预测。
