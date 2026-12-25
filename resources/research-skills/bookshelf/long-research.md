---
name: 长程调研与分歧核对
slug: adrs-long-research
description: 多轮研究中保留条件和反例，跨来源对照，整稿后只保留能改变判断的分歧。
version: 1
enabled: true
priority: 110
stages: [planner, analyst, reflection, report]
keywords: [长程调研, 跨来源比较, 多视角联动, 证据分歧, 长篇报告]
trigger_patterns: [长程调研, 跨来源比较, 多视角联动, 证据分歧, 长篇报告]
tags: [adrs, long-form]
stage_references:
  report: [comparison]
---

# Constraints

沿用任务的证据、来源许可和预算。不能从“规模较大”推定人数或金额。所有数字保留单位、时点和适用条件。

# Stage: planner

将读者要做的决定拆为能改变答案的问题。合并相同缺口，让相互独立的视角分别找支持材料与反例。
若用户在单独一行要求 adrs-metrics:compare_rates 比较两个样本比例，由系统按本地配置安排计算。不要自行取数、改写或重复调度。缺少结果时只列出已核对的原始数据与待核条件。

# Stage: analyst

将解释和原文分开。先对齐时间、分母、样本选择和方法，再比较差异。遇到矛盾，回到具体原文，列出能排除其中一个解释的最小证据。

# Stage: reflection

判断补证是否能实际改变结论。未取得新增材料时保留限定条件，避免让不同角色重复提问。

# Stage: report

开头直接回答决策问题，随后写清会改变结论的边界。可比项同表列示，不可比项分别说明，逐一标原出处。把重复的方法说明归到一处。

# Reference: comparison

用两个比例之差乘一百得到百分点变化。将差值除以基期比例，再按百分数表示相对变化。基线为零时相对增幅无定义。使用者给的数字只能说明该样本。分母定义或随访期不同，应分别列示。
