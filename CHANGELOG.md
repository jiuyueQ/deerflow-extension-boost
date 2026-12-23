# Changelog

All notable changes to `deerflow-extension-boost` will be documented in this file.

## [0.1.0] - 2026-12-23

### Added
- DeerFlow 2.x extension entry point (`deerflow.extensions` -> `deerflow_extension_boost:install`) built strictly on `deerflow-extension-api>=0.2.7,<0.3`.
- 5-phase deterministic Boost state machine (`explore -> plan -> review -> execute -> verify`) with audited rollbacks (`plan` / `execute`) and `standard` / `strict` profiles.
- 13 `ModelTool` tools (`response_format="content_and_artifact"`) and 3 `BackendAction` endpoints (`status`, `cancel`, `reset`) under namespace `community.boost`.
- `BoostWriteGateMiddleware` (`Placement.TOOL_VISIBLE`, `AgentScope.BOTH`) with `"block" | "warn" | "off"` enforcement modes and path allowlist with traversal protection.
- Independent multi-perspective adversarial critic review engine backed by DeerFlow `ExtensionRuntimeDeps.model_invoker` with bounded concurrency, timeouts, schema validation, and partial-failure fallback.
- Multi-tenant `(owner, thread_id)` SQLite and in-memory stores with corruption recovery and automatic secret redaction.
- Localized `deerflow-extension.json` (`en-US` and `zh-CN`) for Capability Center discovery under category `governance`.
