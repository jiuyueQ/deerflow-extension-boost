# deerflow-extension-boost

[![CI](https://github.com/jiuyueQ/deerflow-extension-boost/actions/workflows/ci.yml/badge.svg)](https://github.com/jiuyueQ/deerflow-extension-boost/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

面向 [DeerFlow](https://github.com/bytedance/deer-flow) 2.x 的**结构化深度思考、多视角独立 Critic 审查与严格验证门禁**治理扩展（严格遵循公开契约 `deerflow-extension-api`，零私有宿主导入）。

[English README](./README.md) · [规格与技术设计](./docs/SPEC.md) · [官方 Extension Proposal 草稿](./docs/EXTENSION_PROPOSAL.md) · [PyPI 与 Registry 投稿指南](./docs/REGISTRY_SUBMISSION.md)

---

## 核心特性

- **五阶段硬门禁状态机**：`explore → plan → review → execute → verify → completed`，每步推进严格校验准出条件，支持从 `review` / `execute` / `verify` 带审计理由回退到 `plan` 或 `execute`。
- **实施前源码写入门禁（`TOOL_VISIBLE` 观察中间件 + `BoostGuardrailProvider` 硬拦截）**：
  - 通过 `registry.middlewares(...)` 注入符合 DeerFlow 2.x `IsolatedMiddleware` 观察契约的审计中间件（零报错）；
  - 同时提供零私有导入的鸭子类型 `BoostGuardrailProvider`，接入 DeerFlow 官方 `GuardrailMiddleware` 后可在 `explore` / `plan` / `review` 阶段对 `write_file` / `str_replace` / `edit_file` / `patch` 等源码写入工具实施真正的 fail-closed 硬拦截，放行读取与文档白名单（`docs/**`、`*.md`、`.deerflow/**`），支持 `"block" | "warn" | "off"` 三档切换。
- **独立多视角 Critic 交叉评审**：基于 DeerFlow 宿主提供的 `ModelInvoker`（`ExtensionRuntimeDeps.model_invoker`），在 `review` 阶段按并发上限并行发起多视角对抗评审（支持配置 `critic_model_role` 路由、单视角超时、结构化 JSON 校验与局部失败降级）。
- **多租户隔离与自动脱敏**：SQLite / 内存持久化严格按 `(principal.user_id, thread_id)` 隔离；破坏性 `BackendAction`（`cancel`/`reset`）强制要求 `interaction == "session"`；验证输出与审查摘要自动脱敏 API Key / Bearer Token / 私钥。
- **内置 Capability Center 双语元数据**：随包打包 `deerflow-extension.json`（中英双语，`category: "governance"`）。

---

## 安装与配置

发布到 PyPI 后，在 DeerFlow 根目录运行：

```bash
make extension-install SOURCE="deerflow-extension-boost==0.1.0"
make extension-list
```

配置示例（DeerFlow `config.yaml`）：

```yaml
plugins:
  - name: boost
    package: deerflow-extension-boost
    use: deerflow_extension_boost:install
    enabled: true
    host_access:
      model_invocation:
        roles:
          default: my-chat-model
          critic: my-critic-model       # 可选独立角色（如使用 Qwen3 等思考模型，建议在该模型配置 extra_body: { enable_thinking: false } 以确保在 30s 工具超时内完成并发评审）
        max_concurrency: 2
        timeout_seconds: 30
    config:
      enabled: true
      storage_path: "/var/lib/deerflow/extensions/boost.sqlite3"
      default_profile: "standard"       # standard | strict
      enforcement: "block"              # block | warn | off
      block_writes_before_execute: true
      extra_gated_tools: []             # 可选：按需追加需拦截的 shell/命令工具名（如 ["bash"]）
      min_review_perspectives: 2
      critic_enabled: true
      critic_model_role: "critic"       # 或 null 使用 default 角色
      critic_timeout_seconds: 25
      critic_max_concurrency: 2
      require_independent_critic: false

# 可选：接入 DeerFlow 原生 GuardrailMiddleware 实现真正的执行前硬拦截
guardrails:
  enabled: true
  fail_closed: true
  provider:
    use: deerflow_extension_boost:BoostGuardrailProvider
```

## 门禁覆盖边界说明

为避免对“fail-closed”范围产生误解，下表明确界定了本扩展保证覆盖与默认不覆盖的操作边界：

| 运行时上下文 / 操作 | 行为（启用 `BoostGuardrailProvider` + `enforcement: "block"` 时） |
| --- | --- |
| **内置 12 个文件写入工具**（`write_file`、`str_replace`、`edit_file`、`patch` 等）在 `explore` / `plan` / `review` 阶段 | **硬拦截**（在工具执行前返回错误 `ToolMessage`；同时覆盖同一线程下的 **Lead Agent 与 Subagent**） |
| **文档白名单路径**（`docs/**`、`*.md`、`.deerflow/**`，拒绝 `..` 路径穿越） | **放行**，便于在规划阶段沉淀设计文档 |
| **只读工具与 `boost_*` 治理工具** | 全阶段**放行** |
| **未开启 Boost 的普通线程**（存在有效 `BoostEngine` 与 `thread_id`，且该线程无活跃 Boost 会话） | **正常放行**，不影响非 Boost 会话 |
| **受保护写入工具遭遇异常上下文缺失**（未绑定 `BoostEngine`、缺失 `thread_id` 或 SQLite 状态损坏） | **默认拒绝**（`fail_closed_on_missing_context=True`，返回 `boost.write_gate.missing_engine` / `boost.write_gate.missing_thread_id`） |
| **通用 Shell / 命令执行工具**（如 `bash`） | **默认不拦截**，以免影响 `explore` 阶段执行只读排查命令；若需严格隔离，可通过 `extra_gated_tools: ["bash"]` 显式纳入拦截，或配合 DeerFlow 沙箱 / OAP 命令策略使用 |
| **仅启用 `plugins:` 而未配置 `guardrails.provider`** | **仅观察审计**：DeerFlow 0.2.x 会将 `registry.middlewares(...)` 包裹在 fail-open 的 `IsolatedMiddleware` 中；需配置 `guardrails.provider` 才启用真正硬拦截 |

## 本地验证

```bash
ruff check .
pytest -v
python -m build
```

## 协议

[MIT](./LICENSE)
