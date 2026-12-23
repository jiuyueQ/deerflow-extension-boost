# Official DeerFlow Extension Proposal Draft

Copy these fields directly into:
https://github.com/bytedance/deer-flow/issues/new?template=extension-proposal.yml

---

### Issue Title
```text
[extension] deerflow-extension-boost — Structured 5-phase governance, write-gate middleware & independent critic review
```

### Extension name
```text
Boost Governance Gate (`deerflow-extension-boost`)
```

### Repository description
```text
Structured 5-phase Boost governance extension for DeerFlow with pre-execute write-gate middleware, independent multi-perspective critic reviews, and strict verification gates.
```

### Description and use case
```markdown
Complex long-horizon engineering and research tasks in DeerFlow frequently suffer from premature edits (jumping into file modifications before thoroughly exploring constraints), self-confirmation bias during design review, and unverified completion claims.

While the DeerFlow Registry already has strong extensions for team orchestration (`agent-teams`), script workflows (`workflows`), and post-run analysis (`run-postmortem`), there is no pre-execution governance extension that enforces an explicit, auditable quality gate from exploration through verification.

`deerflow-extension-boost` targets engineering teams and power users running DeerFlow 2.x on complex refactors, security-sensitive features, or production changes who want enforceable process guardrails without modifying DeerFlow core.
```

### Main features and proposed solution
```markdown
1. **5-Phase Deterministic State Machine (`explore -> plan -> review -> execute -> verify -> completed`)**:
   - Enforces explicit exit criteria at each stage (`standard` and `strict` profiles) plus audited rollbacks to `plan` or `execute`.
   - Exposes 13 `ModelTool` tools (`response_format="content_and_artifact"`) and 3 `BackendAction` endpoints (`status`, `cancel`, `reset`) under namespace `community.boost`.
2. **Pre-Execute Write-Gate Auditing & Fail-Closed `GuardrailProvider`**:
   - Contributes an observational `Placement.TOOL_VISIBLE` middleware (`AgentScope.BOTH`) that runs cleanly inside DeerFlow 2.x's `IsolatedMiddleware` with zero errors.
   - Ships a zero-private-import duck-typed `BoostGuardrailProvider` (`guardrails.provider.use: deerflow_extension_boost:BoostGuardrailProvider`) for true fail-closed blocking of source-editing tools (`write_file`, `str_replace`, `edit_file`, `patch`, etc.) while Boost is in `explore`, `plan`, or `review`.
   - Allows read tools and configurable doc allowlists (`docs/**`, `*.md`, `.deerflow/**`) with path-traversal protection.
   - Supports `"block" | "warn" | "off"` enforcement modes so operators have an instant kill-switch.
3. **Independent Multi-Perspective Critic Review (`boost_run_critic_review`)**:
   - Uses DeerFlow's host-governed `ExtensionRuntimeDeps.model_invoker` (`ModelInvocationRequest` with JSON `response_schema`, optional `critic_model_role`, bounded concurrency, and per-call timeout) to run stateless parallel critiques across lenses (`architecture`, `edge-cases`, `security`, `maintainability`).
   - Records provenance (`source="independent-critic"`) and blocks entering `execute` until all `blocker` findings are resolved, degrading gracefully on partial failures or unavailable `ModelInvoker`.
4. **Multi-Tenant Safety & Secret Redaction**:
   - SQLite persistence strictly partitioned by `(principal.user_id, thread_id)`, session-only enforcement on destructive `BackendAction` endpoints, and automatic redaction of API keys / Bearer tokens / private keys in stored summaries.
```

### DeerFlow integration
```markdown
- **Public contract only**: Depends exclusively on `deerflow-extension-api>=0.2.7,<0.3` (zero `deerflow.*` or `app.*` imports).
- **Host hooks used**:
  - `registry.plugin(PluginContribution(...))` (13 `ModelTool` + 3 `BackendAction`)
  - `registry.service(BoostService)` to bind `ExtensionRuntimeDeps.model_invoker` (granted via `host_access.model_invocation.roles`)
  - `registry.task_lifecycle(BoostTaskLifecycle)` to capture `(owner, thread_id)` per task
  - `registry.middlewares(BoostMiddlewareContributor)` at `Placement.TOOL_VISIBLE` / `AgentScope.BOTH` (observational under `IsolatedMiddleware`)
  - Optional structural `BoostGuardrailProvider` for `guardrails.provider` (zero `deerflow.*` imports) for fail-closed pre-tool-call write blocking
  - Package-owned `deerflow-extension.json` (`category: "governance"`, `en-US` + `zh-CN`)
- **Host changes required**: None — verified end-to-end against real DeerFlow 2.x (`deerflow-extension-api 0.2.9` + `scripts/check_extension.py` + `load_extensions` + `build_plugin_tools` + `HostModelInvoker` + `GuardrailMiddleware`).
- **Installation**: `make extension-install SOURCE="deerflow-extension-boost==0.1.0"` and opt-in via `plugins:` in `config.yaml`.
```

### Repository hosting
```text
I will host it independently (open to migrating under the deer-flow organization if the maintainers prefer)
```

### Maintainers and support
```markdown
I (`@jiuyueQ`) will actively maintain the extension, respond to issues/PRs, and track `deerflow-extension-api` compatibility updates. Full unit tests, host-contract integration tests (`TestRegistry`), ruff linting, and GitHub Actions CI are already set up in the repository.
```

### Existing repository or prototype
```text
https://github.com/jiuyueQ/deerflow-extension-boost
```
