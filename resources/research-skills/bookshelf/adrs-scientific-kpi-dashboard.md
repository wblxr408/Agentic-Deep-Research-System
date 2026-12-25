---
name: 顶会实测 KPI 与基准柱状图规范
slug: adrs-scientific-kpi-dashboard
description: 按出版级实测仪表盘规范输出多面板 KPI 卡片、带 1.0x 基线参考线的分组柱状图与口径脚注，清晰对比能效、延迟、吞吐或精度指标。
version: 1
enabled: true
priority: 136
stages:
- analyst
- report
- render
keywords:
- KPI
- 基准对比
- 柱状图
- benchmark
- 数据可视化
- 仪表盘
trigger_patterns:
- 基准
- 对比图
- KPI
- 仪表盘
- benchmark
tags:
- adrs-visualization
- kpi-dashboard
allowed_tools:
- mcp
required_tools: []
---

# Overview

出版级多面板 KPI 与分组基准对比仪表盘规范

# Prompt

当已核实证据包含不少于 3 项可比较实测数值（如加速比、延迟降低、能效比、吞吐或召回率）时，在分析章节输出合法 JSON 的 ```` ```chart ```` 代码块：
```json
{
  "kind": "benchmark_dashboard",
  "title": "图表标题",
  "subtitle": "测试平台、模型规模与统一口径说明",
  "kpis": [
    {"value": "3.26x", "label": "端到端最高加速比", "sublabel": "对比基线系统"}
  ],
  "baseline": 1.0,
  "baseline_label": "1.0x 基线",
  "unit": "x",
  "bars": [
    {"label": "方案 A", "value": 3.26, "group": "核心赛道", "highlight": true},
    {"label": "基线 B", "value": 1.0, "group": "对照组", "highlight": false}
  ],
  "note": "口径说明：不同论文测试平台、精度位宽与序列长度存在差异，不构成同台直接横向排位。",
  "source_note": "数据来源：相关顶会论文实测报告 [1][2]"
}
```

# Constraints

每一条柱状图数值必须能在原文片段中精确复核；若跨论文硬件口径不同，必须在 `note` 字段显式声明差异。
