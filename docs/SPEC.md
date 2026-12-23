# deerflow-extension-boost 规格与技术设计（v0.1.0）

- **工作项**：`DEERFLOW-BOOST-001`
- **变更等级**：常规变更（新项目首个可交付版本）
- **目标宿主**：DeerFlow 2.x（公开扩展契约 `deerflow-extension-api>=0.2.7,<0.3`）

---

## 1. 需求规格（Specification）

### 1.1 背景与目标用户
DeerFlow 官方扩展生态（`deer-flow/deer-flow-registry`）目前覆盖团队编排、工作流、检索、知识管理与事后复盘，但缺少面向复杂研发与深度研究任务的**事前治理与过程门禁扩展**（`/boost` 范式）：5 阶段确定性状态机、实施前源码写入拦截中间件、多视角对抗 Critic 审查与严格验证门禁。

### 1.2 范围与排除项
**包含（v0.1.0）**：
- 基于 `deerflow-extension-api` 的标准 Python 扩展入口（`[project.entry-points."deerflow.extensions"]`）。
- 5 阶段状态机：`explore → plan → review → execute → verify → completed`（支持受控回退 `plan` / `execute`）。
- 12 个 `ModelTool`（`boost_start`、`boost_status`、`boost_record_explore`、`boost_record_plan`、`boost_run_critic_review`、`boost_record_review`、`boost_resolve_review`、`boost_record_execution`、`boost_record_verification`、`boost_advance`、`boost_rollback`、`boost_complete`、`boost_cancel`，实际 13 个清晰工具）与 3 个 `BackendAction`（`status`、`cancel`、`reset`）。
- 多视角独立 Critic 审查：通过 DeerFlow 宿主 `context.agent_runs`（若宿主提供）并发/受控发起独立子运行（带单视角超时与失败平滑降级），若宿主未提供或未启用则清晰降级至 `boost_record_review`。
- `TOOL_VISIBLE` 写入拦截中间件（`BoostWriteGateMiddleware`）：在 `explore` / `plan` / `review` 阶段按 `enforcement: "block" | "warn" | "off"` 拦截源码写入类工具，放行读取与白名单路径（`docs/**`、`*.md`、`.deerflow/**`）。
- 按 `(owner, thread_id)` 隔离的 SQLite 持久化存储（含 schema 版本、损坏保护与幂等约束）、自动敏感凭证脱敏与输出长度截断。
- 符合 Capability Center 规范的中英双语 `deerflow-extension.json`（分类 `governance`）。
- 完整 `pytest` 单元测试、宿主契约集成测试、官方 Extension Proposal 提案草稿与 Registry 投稿指南。

**排除（后续版本）**：
- 自定义 React/ES Module 前端侧边栏页面（v0.1.0 专注后端治理工具、中间件与 Capability Center 展示，保持零前端构建复杂度）。

### 1.3 功能需求与验收标准

- **FR-001 / AC-001-1（扩展注册与元信息）**：Given DeerFlow 宿主调用 `install(registry, config)`，When `enabled` 为 `True` 且配置有效，Then 成功注册 `PluginContribution(namespace="community.boost")`（13 个 `ModelTool` + 3 个 `BackendAction`）与 `TOOL_VISIBLE` 写入门禁中间件；When `enabled=False`，Then 安全跳过注册。
- **FR-002 / AC-002-1（五阶段状态机与准出门禁）**：Given 某 `(owner, thread_id)` 启动 Boost 会话，When 未满足当前阶段准出条件调用 `boost_advance` 或 `boost_complete`，Then 返回结构化阻断结果并列出缺失项；满足所有条件后单步推进至 `completed`；支持从 `verify`/`execute`/`review` 带理由回退至 `plan` 或 `execute`。
- **FR-003 / AC-003-1（多视角审查与独立 Critic 评审）**：Given 处于 `review` 阶段，When 调用 `boost_run_critic_review` 且宿主提供 `agent_runs`（或注入 critic runner），Then 对多个视角发起独立审查、解析结构化 JSON 并以 `source="independent-critic"` 落盘；含未解决 `blocker` 时禁止进入 `execute`；单视角超时或格式错误时局部降级不丢失其余视角结果。
- **FR-004 / AC-004-1（中间件写入拦截三档模式）**：Given 活跃 Boost 会话处于 `explore`/`plan`/`review` 阶段，When 中间件拦截写入工具修改 `src/app.py`：
  - `enforcement="block"` 时抛出明确门禁错误（或返回受控拦截消息）；
  - `enforcement="warn"` 时记录审计告警并放行；
  - `enforcement="off"` 时直接放行；
  - 写入 `docs/plan.md`（白名单）或进入 `execute` 阶段后均放行；且严格按 `(owner, thread_id)` 隔离，不影响其他线程或用户。
- **FR-005 / AC-005-1（安全、多租户隔离与脱敏）**：Given 含 `sk-proj-...` / `Bearer ...` / 私钥的验证输出或恶意路径 `docs/../../src/secret.py`，When 持久化或校验路径，Then 敏感凭证自动脱敏为 `[REDACTED]`，路径穿越被白名单拒绝；不同 `owner` 互相无法访问或取消对方会话；`BackendAction` 仅允许认证主体操作自有线程且拒绝无 `owner` 请求。
- **FR-006 / AC-006-1（打包与质量门禁）**：Given 干净检出，When 运行 `ruff check .`、`pytest -v`、`python -m build`，Then 全部通过，且生成的 `.whl` 中包含 `deerflow_extension_boost/deerflow-extension.json`。

---

## 2. 技术设计

```text
deerflow-extension-boost/
├── AGENTS.md
├── LICENSE
├── README.md
├── README.zh-CN.md
├── CHANGELOG.md
├── pyproject.toml
├── docs/
│   ├── SPEC.md
│   ├── EXTENSION_PROPOSAL.md   # 直接用于 bytedance/deer-flow Extension Proposal Issue
│   └── REGISTRY_SUBMISSION.md  # PyPI 发布与 deer-flow-registry 投稿指南
├── deerflow_extension_boost/
│   ├── __init__.py             # @extension(api="0.2.7", name="boost") install(registry, config)
│   ├── deerflow-extension.json # Capability Center 双语元数据 (category: governance)
│   ├── config.py               # 配置解析与严格校验
│   ├── sanitize.py             # 密钥脱敏、输出截断、路径白名单与防穿越
│   ├── storage.py              # SQLite 多租户 (owner, thread_id) 持久化与损坏恢复
│   ├── engine.py               # 5 阶段状态机、审查、验证、回退与写入门禁决策
│   ├── critic.py               # 独立多视角 Critic 编排（对接 DeerFlow ModelInvoker + 超时/降级）
│   ├── middleware.py           # TOOL_VISIBLE 观察中间件 + GuardrailProvider 硬拦截（零私有宿主导入）
│   └── plugin.py               # PluginContribution (13 ModelTool + 3 BackendAction) 组装
└── tests/
    ├── test_engine.py          # 状态机、严格模式、回退、脱敏、多租户隔离与损坏恢复
    ├── test_critic.py          # 独立 Critic 并发、blocker、超时/畸形 JSON/Schema 降级
    ├── test_middleware.py      # 三档写入门禁、GuardrailProvider 缺失上下文拒绝、lead/subagent 与多租户隔离
    ├── test_guardrail_host_integration.py  # 真实 DeerFlow GuardrailMiddleware 宿主回归测试
    └── test_install.py         # 完整 DeerFlow ExtensionRegistry 契约集成测试与 manifest 校验
```

### 2.3 写入门禁覆盖边界

- **保证覆盖**：启用 `guardrails.provider.use: deerflow_extension_boost:BoostGuardrailProvider`（`fail_closed: true`）后，覆盖内置 12 个文件写入工具及可选 `extra_gated_tools`，同时作用于同一线程的 Lead Agent 与 Subagent；当受保护写入工具缺少绑定 `BoostEngine`、缺少 `thread_id` 或 SQLite 状态损坏时默认拒绝（`fail_closed_on_missing_context=True`）。
- **正常放行**：存在有效 `BoostEngine` 和 `thread_id` 且无活跃 Boost 会话的普通线程，以及只读工具和白名单文档路径（`docs/**`、`*.md`、`.deerflow/**`）。
- **默认不覆盖**：通用 shell/命令执行工具（如 `bash`）默认不拦截以免阻碍只读探索；需要严格限制时可配置 `extra_gated_tools` 或结合 DeerFlow 沙箱 / OAP 策略。仅启用 `plugins:` 而不配 `guardrails.provider` 时，DeerFlow 0.2.x 的 `IsolatedMiddleware` 仅作观察审计。

---

## 3. 部署与恢复

1. **发布顺序**：推送独立 GitHub 仓库 → 提交 `bytedance/deer-flow` Extension Proposal Issue → 构建并发布 PyPI (`deerflow-extension-boost`) → 提交 `deer-flow/deer-flow-registry` catalog JSON PR。
2. **止损与回退**：用户可在扩展配置将 `enforcement` 设为 `"off"` 或 `enabled: false` 重启 Gateway；维护者可在 PyPI yank 故障版本并发布修复版本。
