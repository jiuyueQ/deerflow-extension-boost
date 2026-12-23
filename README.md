# deerflow-extension-boost

[![CI](https://github.com/jiuyueQ/deerflow-extension-boost/actions/workflows/ci.yml/badge.svg)](https://github.com/jiuyueQ/deerflow-extension-boost/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

Structured **deep thinking**, **strategic planning**, **independent multi-perspective critic review**, and **strict verification gates** for [DeerFlow](https://github.com/bytedance/deer-flow) 2.x, built strictly against the public `deerflow-extension-api` contract (zero private host imports).

[中文文档](./README.zh-CN.md) · [Specification & Architecture](./docs/SPEC.md) · [Extension Proposal](./docs/EXTENSION_PROPOSAL.md) · [Registry Submission Guide](./docs/REGISTRY_SUBMISSION.md)

---

## Why `deerflow-extension-boost`?

Complex long-horizon coding and research runs fail when an agent jumps straight into modifying source files without thorough exploration, adversarial design review, or real verification.

`deerflow-extension-boost` contributes a **Governance** extension to DeerFlow (`namespace: "community.boost"`):

```text
explore ──▶ plan ──▶ review (independent critic) ──▶ execute ──▶ verify ──▶ completed
                        ▲                               │           │
                        └──────────── controlled rollback ──────────┘
```

### Key Features

- **5-Phase Deterministic State Machine**: Enforces explicit exit criteria at every transition (`explore → plan → review → execute → verify`) and supports audited rollbacks to `plan` or `execute`.
- **Pre-Execute Write-Gate Middleware & Fail-Closed `GuardrailProvider`**:
  - Contributes an observational `Placement.TOOL_VISIBLE` middleware (`AgentScope.BOTH`) that runs cleanly inside DeerFlow 2.x's `IsolatedMiddleware` with zero errors.
  - Ships a zero-private-import structural `BoostGuardrailProvider` (`guardrails.provider.use: deerflow_extension_boost:BoostGuardrailProvider`) for **hard fail-closed blocking** of premature source writes (`write_file`, `str_replace`, `edit_file`, `patch`, etc.) during `explore`, `plan`, and `review` while allowing reads and allowlisted doc paths (`docs/**`, `*.md`, `.deerflow/**`). Supports `enforcement: "block" | "warn" | "off"`.
- **Independent Multi-Perspective Critic Review**: Uses DeerFlow's host-governed `ModelInvoker` (`ExtensionRuntimeDeps.model_invoker`) to run bounded parallel adversarial critiques (`architecture`, `edge-cases`, `security`, `maintainability`) with optional `critic_model_role` routing, per-call timeout, structured schema validation, and graceful partial-failure fallback.
- **Multi-Tenant Isolation & Secret Redaction**: SQLite or in-memory state is strictly scoped by `(principal.user_id, thread_id)`, destructive `BackendAction` calls enforce `interaction == "session"`, and verification/review summaries automatically redact API keys, Bearer tokens, and private keys.
- **Capability Center Ready**: Ships localized `deerflow-extension.json` (`en-US` and `zh-CN`) under category `governance`.

---

## Installation

From a DeerFlow checkout (once published on PyPI):

```bash
make extension-install SOURCE="deerflow-extension-boost==0.1.0"
make extension-list
```

Or install from a local checkout / Git URL during development:

```bash
pip install -e ".[dev]"
```

### Configuration Example (`config.yaml`)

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
          critic: my-critic-model       # optional dedicated role (for Qwen3/thinking models, set enable_thinking: false to stay under DeerFlow's 30s tool timeout)
        max_concurrency: 2
        timeout_seconds: 30
    config:
      enabled: true
      storage_path: "/var/lib/deerflow/extensions/boost.sqlite3"
      default_profile: "standard"       # standard | strict
      enforcement: "block"              # block | warn | off
      block_writes_before_execute: true
      extra_gated_tools: []             # optional: add shell/command tools (e.g. ["bash"]) if you want them gated too
      min_review_perspectives: 2
      critic_enabled: true
      critic_model_role: "critic"       # or null to use the "default" role
      critic_timeout_seconds: 25
      critic_max_concurrency: 2
      require_independent_critic: false

# Optional: enable hard fail-closed pre-tool-call write blocking via DeerFlow's GuardrailMiddleware
guardrails:
  enabled: true
  fail_closed: true
  provider:
    use: deerflow_extension_boost:BoostGuardrailProvider
```

---

## Enforcement Boundary & Scope

To keep operational guarantees unambiguous, `deerflow-extension-boost` distinguishes between **covered operations** and **out-of-scope operations**:

| Runtime Context / Operation | Behavior (with `BoostGuardrailProvider` + `enforcement: "block"`) |
| --- | --- |
| **Built-in file-write tools** (`write`, `edit`, `multiedit`, `patch`, `apply_patch`, `write_file`, `edit_file`, `create_file`, `str_replace`, `str_replace_editor`, `replace_file_content`, `multi_replace_file_content`) during `explore` / `plan` / `review` | **Denied** (returns error `ToolMessage` before tool execution; covers both **lead agents** and **subagents** sharing the thread). |
| **Allowlisted documentation paths** (`docs/**`, `*.md`, `.deerflow/**`, with `..` traversal rejection) | **Allowed** in pre-execute phases so plans and specs can be written safely. |
| **Read-only tools & `boost_*` governance tools** | **Allowed** in all phases. |
| **Explicitly non-participating threads** (valid `BoostEngine` + valid `thread_id`, no active Boost session) | **Allowed** — normal DeerFlow runs without Boost are unaffected. |
| **Unexpected missing context on protected write tools** (missing bound `BoostEngine` or missing `thread_id`, or corrupted Boost SQLite state) | **Denied** (`fail_closed_on_missing_context=True` by default, returning `boost.write_gate.missing_engine` / `boost.write_gate.missing_thread_id`). |
| **Arbitrary shell / code-execution tools** (`bash`, `execute_command`, etc.) | **Not gated by default**, because shell commands are commonly needed for read-only exploration (`git status`, `rg`, `pytest`). Operators requiring stricter containment before `execute` can add shell tool names to `extra_gated_tools` (which blocks all calls to those tools before `execute`) or combine Boost with DeerFlow sandbox / OAP command policies. |
| **Plugin-only deployment without `guardrails.provider`** | **Observational only** — DeerFlow 0.2.x wraps `registry.middlewares(...)` in `IsolatedMiddleware` (fail-open). Enable `guardrails.provider: deerflow_extension_boost:BoostGuardrailProvider` for hard pre-tool-call blocking. |

---

## Registered Capabilities

- **13 `ModelTool` tools** (`response_format="content_and_artifact"`):
  `boost_start`, `boost_status`, `boost_record_explore`, `boost_record_plan`, `boost_run_critic_review`, `boost_record_review`, `boost_resolve_review`, `boost_record_execution`, `boost_record_verification`, `boost_advance`, `boost_rollback`, `boost_complete`, `boost_cancel`.
- **3 `BackendAction` endpoints**: `status`, `cancel` (session-only), `reset` (session-only).
- **1 `MiddlewareContributor` + `TaskLifecycleContributor` + `BoostGuardrailProvider`**: `TOOL_VISIBLE` observational auditing under DeerFlow's `IsolatedMiddleware` plus optional hard fail-closed pre-tool-call blocking via DeerFlow's official `GuardrailMiddleware`.
- **1 `ExtensionService`**: Binds `ExtensionRuntimeDeps.model_invoker` on Gateway startup/shutdown.

---

## Development & Verification

```bash
ruff check .
pytest -v
python -m build
```

## License

[MIT](./LICENSE)
