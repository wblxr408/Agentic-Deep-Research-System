---
name: 逐主张数值与来源交叉核验规范
slug: adrs-rigorous-claim-auditor
description: 严格区分一级顶会论文/官方财报与二手媒体解读，对关键数值、年份、硬件口径与复现边界执行交叉核验与冲突标注。
version: 1
enabled: true
priority: 130
stages:
- reflection
- report
keywords:
- 核验
- 事实核查
- 口径核对
- claim audit
- 冲突标注
trigger_patterns:
- 核验
- 核查
- 口径
- 事实审查
tags:
- adrs-quality
- claim-audit
allowed_tools: []
required_tools: []
---

# Overview

逐主张数值与来源交叉核验规范

# Prompt

在反思与成稿阶段执行三项刚性核验：
1. **来源分级**：优先采用顶会论文（ISSCC / MICRO / OSDI / NeurIPS / ICML 等）、官方文档与开源仓库实测，二手报道仅作线索并标注口径。
2. **数值三要素**：任何性能提升百分比或倍数必须同时写明「对象 + 对比基线 + 测试条件/位宽/硬件」。
3. **冲突透明披露**：若两份来源给出不一致数据，在正文中并列列出差异并说明原因，不强行平均或掩盖。

# Constraints

严禁将单篇论文的特定序列长度或模拟结果夸大为通用生产指标。
