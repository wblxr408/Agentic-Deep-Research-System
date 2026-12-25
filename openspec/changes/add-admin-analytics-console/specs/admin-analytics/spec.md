## Purpose

为部署管理员提供跨账号的运营、任务、资源消耗及研究质量观察入口，使管理员能从总体趋势定位到有限运行元数据，理解任务推进和修订循环，同时保持现有用户私有资源的访问边界。

## ADDED Requirements

### Requirement: Eight statistical views

系统 SHALL 提供总览、任务运行、Token费用、模型工具、质量循环、用户活跃、资料知识库、Skill模板八类真实统计，并整合已有账号管理。时间、用户及适用的模型／阶段筛选 SHALL 影响相应统计及明细，空结果保持零值或未知。

#### Scenario: Filter operational statistics
- **WHEN** 管理员切换时间范围、用户或模型阶段
- **THEN** 页面展示该筛选的统计、覆盖范围及分页明细，旧筛选的迟到响应不覆盖新筛选。

### Requirement: Honest metric identities and accounting

任务 SHALL 按研究根去重，执行与调用 SHALL 分别按其身份计数。实际消耗、预占、估算及未知费用 SHALL 区分；单任务累计消费不按检查点或接续重复求和，模型与工具收据不重复记账。时间序列 SHALL 标明创建批次或调用记录时间口径。

#### Scenario: Continued task and unknown cost
- **WHEN** 同根多次接续且部分请求没有可靠费用
- **THEN** 任务只计一次，调用只按唯一身份计数，已知费用与未知覆盖独立展示，未知不显示为免费。

### Requirement: Quality and loop evidence

系统 SHALL 展示事实核对、读者审核及页面审核状态，区分未审核、通过、待修订与不完整；按有效审核范围展示支撑和豁免。回路 SHALL 基于实际决策、结构化修订或恢复记录去重。首轮通过和新增／修复问题仅在存在可比历史依据时计数；否则明确标记未记录。

#### Scenario: Inspect repeated revisions
- **WHEN** 管理员展开有修订事件的任务运行元数据
- **THEN** 显示回路类型、时间、阶段及记录次数，历史运行记录不标为当前仍在运行，不暴露报告正文或原文。

### Requirement: Administrator aggregate boundary

统计 API MUST 仅允许当前有效管理员，普通用户返回403。全局统计及任务元数据 SHALL 不返回研究问题、报告、来源内容、完整模型配置或凭据；已有个人资源读取权限保持不变。筛选、分页及时间范围 MUST 在服务端校验。

#### Scenario: Restricted metadata access
- **WHEN** 普通用户直接请求全局统计，或管理员请求任务元数据
- **THEN** 前者被拒绝；后者仅获得限定运行字段，不能据此读取另一用户的私有报告。

### Requirement: Maple Ridge visual system

控制台 SHALL 采用参考的暖奶油灰褐背景、柔和双向阴影、琥珀／叶绿／蓝色、Poppins正文及Roboto Mono数字，使用左侧非对称统计卡片与右侧圆形仪表列。视图切换、筛选、刷新、明细及已有账号管理 SHALL 可操作，兼容中英文、窄屏、键盘与减少动效偏好。

#### Scenario: Navigate and inspect
- **WHEN** 管理员切换统计页、点击图表／任务或在窄屏打开
- **THEN** 相应明细和筛选结果可见，仪表有文字数值和口径，界面不依靠颜色或悬停才能理解。
