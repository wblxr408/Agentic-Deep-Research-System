# ADRS 本地绘图工具 MCP 桥接（Microsoft Visio / PowerPoint）

`mcp_bridges/` 提供两个开箱即用的本地 JSON-RPC 2.0 MCP Server，用于在报告阅读器与研究流水线中直接生成可编辑的 **Visio (`.vsdx`)** 架构/流程图、**PowerPoint (`.pptx`)** 矢量图与 KPI 仪表盘，以及高分辨率矢量 SVG。

## 1. 零配置自动运行（Stdio 模式，推荐）

在 DeepIntel 前端进入 **Skills → 绘图工具 MCP**，系统已自动预置：
- **Microsoft Visio 本地绘图 MCP** (`mcp_bridges/visio_mcp_server.py`)
- **Microsoft PowerPoint 本地绘幻灯 MCP** (`mcp_bridges/ppt_mcp_server.py`)

点击 **「探测工具」** 即可自动拉起本地进程、校验 ETDI 工具清单摘要并启用绘图能力：
- 若本机已安装 Microsoft Visio（Windows COM），将同时输出原生可编辑 `.vsdx` 与矢量 `.svg`。
- 若未安装 Visio，自动无缝降级为 Visio 兼容的出版级矢量 `.svg`。
- PowerPoint MCP 默认基于 `python-pptx` 原生矢量形状生成 100% 可二次编辑的 `.pptx` 幻灯片。

## 2. 独立本地常驻服务（HTTP 模式，可选）

如需跨进程或远程局域网客户端连接，可在 PowerShell 中手动启动：

```powershell
# 启动 Visio 本地 HTTP MCP（默认 127.0.0.1:8765）
& '.\.venv\Scripts\python.exe' '.\mcp_bridges\visio_mcp_server.py' --http 127.0.0.1:8765

# 启动 PowerPoint 本地 HTTP MCP（默认 127.0.0.1:8766）
& '.\.venv\Scripts\python.exe' '.\mcp_bridges\ppt_mcp_server.py' --http 127.0.0.1:8766
```

随后在前端 **绘图工具 MCP → 添加自定义 MCP** 中选择 `HTTP / SSE`，填入 `http://127.0.0.1:8765/mcp` 并勾选「允许本机回环连接」。

## 3. 自行添加任意第三方绘图或研究 MCP

支持接入 Draw.io / Excalidraw / Kroki / Figma / 任意自研 Python 或 Node MCP：
- **Stdio 模式**：填写可执行命令（如 `npx`、`python`、`uvx`）与参数数组。
- **HTTP 模式**：填写 `https://...` 或显式授权的 `http://127.0.0.1:...` 端点，系统会自动进行 ETDI SHA-256 工具清单摘要锁定与漂移检测。
