---
name: Visio / PPT 架构与流程图绘制规范
slug: adrs-visio-ppt-diagram-architect
description: 自动将复杂研究体系抽提为分层架构图或流程图规范块，支持在报告中实时渲染矢量图并一键下发本地 Microsoft Visio / PowerPoint MCP 生成可编辑 .vsdx 与 .pptx。
version: 1
enabled: true
priority: 138
stages:
- analyst
- report
- render
keywords:
- Visio
- PPT
- PowerPoint
- 架构图
- 流程图
- diagram
- flowchart
trigger_patterns:
- Visio
- PPT
- 流程图
- 架构图
- 绘图
tags:
- adrs-drawing
- mcp-visio-ppt
allowed_tools:
- mcp
required_tools: []
---

# Overview

Visio / PowerPoint 本地绘图 MCP 协同与架构图声明规范

# Prompt

当研究主题涉及多层技术栈、软硬协同、系统流水线或决策流程时，在对应章节嵌入结构化 ```` ```diagram ```` JSON 块：
- **分层架构图 (`"kind": "architecture"`)**：
  ```json
  {
    "kind": "architecture",
    "title": "图题",
    "subtitle": "层级说明与来源口径",
    "side_notes": ["左侧双向协同说明", "右侧反馈说明"],
    "layers": [
      {
        "name": "层名称",
        "tag": "层角色",
        "nodes": [{"title": "模块名", "detail": "关键指标或方法"}]
      }
    ]
  }
  ```
- **流程图 (`"kind": "flowchart"`)**：提供 `nodes: [{id, label, detail, kind}]`（`kind` 可为 `start|process|decision|data|end`）及 `edges: [{source, target, label}]`。
- 每个节点标题控制在 14 字以内、说明控制在 22 字以内，确保导出为 Microsoft Visio `.vsdx` 与 PowerPoint `.pptx` 时文字零溢出、版面疏朗。

# Constraints

图内全部节点、指标与箭头关系必须有正文证据支撑；严禁在图表中放入未核实的参数或假设性连接。
