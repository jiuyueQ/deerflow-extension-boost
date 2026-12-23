"""DeerFlow PluginContribution (ModelTools + BackendActions) and ExtensionService."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import (
    ActionContext,
    BackendAction,
    ExtensionRuntimeDeps,
    ModelInvoker,
    ModelTool,
    PluginContribution,
    PluginToolResult,
    SettingsField,
    ToolContext,
)

from deerflow_extension_boost.critic import run_independent_critic_review
from deerflow_extension_boost.engine import ActionResult, BoostEngine

PLUGIN_NAMESPACE = "community.boost"


class BoostService:
    """Binds host-provided ModelInvoker while Gateway is running."""

    def __init__(self) -> None:
        self._model_invoker: ModelInvoker | None = None

    @property
    def model_invoker(self) -> ModelInvoker | None:
        return self._model_invoker

    async def start(self, deps: ExtensionRuntimeDeps) -> None:
        self._model_invoker = deps.model_invoker

    async def stop(self) -> None:
        self._model_invoker = None


def build_plugin_contribution(
    engine: BoostEngine,
    service: BoostService,
) -> PluginContribution:
    """Build the DeerFlow PluginContribution exposing 13 Boost ModelTools and 3 BackendActions."""

    def _require_owner_thread(ctx: ToolContext) -> tuple[str, str]:
        owner = (ctx.principal.user_id or "").strip()
        if not owner:
            raise PermissionError("Authenticated principal user_id is required.")
        thread_id = (ctx.thread_id or "").strip()
        if not thread_id:
            raise ValueError("Host-bound thread_id is required for Boost tools.")
        return owner, thread_id

    def _wrap_result(result: ActionResult) -> PluginToolResult:
        return PluginToolResult(content=result.format_text(), artifact=result.to_payload())

    async def handle_start(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        goal = _as_str(payload.get("goal"))
        profile = payload.get("profile")
        chosen = profile if profile in ("standard", "strict") else None
        res = await asyncio.to_thread(engine.start, owner, thread_id, goal, chosen)
        return _wrap_result(res)

    async def handle_status(_payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        text, artifact = await asyncio.to_thread(engine.format_status, owner, thread_id)
        return PluginToolResult(content=text, artifact=artifact)

    async def handle_record_explore(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(engine.record_explore, owner, thread_id, _as_str(payload.get("note")))
        return _wrap_result(res)

    async def handle_record_plan(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.record_plan,
            owner,
            thread_id,
            _as_str(payload.get("plan_summary")),
            _as_str_list(payload.get("acceptance_criteria")),
        )
        return _wrap_result(res)

    async def handle_run_critic(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        perspectives = _as_str_list(payload.get("perspectives"))
        focus = payload.get("focus")
        batch = await run_independent_critic_review(
            engine,
            owner,
            thread_id,
            service.model_invoker,
            perspectives=perspectives or None,
            focus=focus if isinstance(focus, str) else None,
            max_timeout_seconds=27.0,
        )
        return PluginToolResult(content=batch.format_text(), artifact=batch.to_artifact())

    async def handle_record_review(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.record_review,
            owner,
            thread_id,
            _as_str(payload.get("perspective")),
            _as_str(payload.get("status")),  # type: ignore[arg-type]
            _as_str(payload.get("summary")),
        )
        return _wrap_result(res)

    async def handle_resolve_review(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.resolve_review,
            owner,
            thread_id,
            _as_str(payload.get("review_id")),
            _as_str(payload.get("resolution")),
        )
        return _wrap_result(res)

    async def handle_record_execution(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.record_execution,
            owner,
            thread_id,
            _as_str(payload.get("summary")),
            _as_str_list(payload.get("touched_areas")),
        )
        return _wrap_result(res)

    async def handle_record_verification(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.record_verification,
            owner,
            thread_id,
            _as_str(payload.get("kind")),  # type: ignore[arg-type]
            _as_str(payload.get("command")),
            _as_str(payload.get("status")),  # type: ignore[arg-type]
            _as_str(payload.get("summary")),
        )
        return _wrap_result(res)

    async def handle_advance(_payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(engine.advance, owner, thread_id)
        return _wrap_result(res)

    async def handle_rollback(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        res = await asyncio.to_thread(
            engine.rollback,
            owner,
            thread_id,
            _as_str(payload.get("target_phase")),  # type: ignore[arg-type]
            _as_str(payload.get("reason")),
        )
        return _wrap_result(res)

    async def handle_complete(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        summary = payload.get("final_summary")
        res = await asyncio.to_thread(
            engine.complete,
            owner,
            thread_id,
            summary if isinstance(summary, str) else None,
        )
        return _wrap_result(res)

    async def handle_cancel(payload: Mapping[str, Any], ctx: ToolContext) -> PluginToolResult:
        owner, thread_id = _require_owner_thread(ctx)
        reason = payload.get("reason")
        res = await asyncio.to_thread(
            engine.cancel,
            owner,
            thread_id,
            reason if isinstance(reason, str) else None,
        )
        return _wrap_result(res)

    # --- Backend actions (for Gateway / UI callers) ---
    async def action_status(payload: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
        owner, thread_id = _require_action_scope(payload, ctx, require_session=False)
        text, artifact = await asyncio.to_thread(engine.format_status, owner, thread_id)
        return {"text": text, **artifact}

    async def action_cancel(payload: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
        owner, thread_id = _require_action_scope(payload, ctx, require_session=True)
        reason = payload.get("reason")
        res = await asyncio.to_thread(
            engine.cancel,
            owner,
            thread_id,
            reason if isinstance(reason, str) else None,
        )
        return res.to_payload()

    async def action_reset(payload: Mapping[str, Any], ctx: ActionContext) -> dict[str, Any]:
        owner, thread_id = _require_action_scope(payload, ctx, require_session=True)
        res = await asyncio.to_thread(engine.reset, owner, thread_id)
        return res.to_payload()

    tools = (
        ModelTool(
            "boost_start",
            "Start a structured 5-phase Boost session (explore -> plan -> review -> execute -> verify).",
            {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "maxLength": 2000},
                    "profile": {"type": "string", "enum": ["standard", "strict"]},
                },
                "required": ["goal"],
                "additionalProperties": False,
            },
            handle_start,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_status",
            "Inspect active Boost session phase, artifacts, open blockers, and pending gate requirements.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            handle_status,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_record_explore",
            "Record a codebase or problem-space finding during the `explore` phase.",
            {
                "type": "object",
                "properties": {"note": {"type": "string", "maxLength": 2000}},
                "required": ["note"],
                "additionalProperties": False,
            },
            handle_record_explore,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_record_plan",
            "Record the implementation plan summary and verifiable acceptance criteria during `plan`.",
            {
                "type": "object",
                "properties": {
                    "plan_summary": {"type": "string", "maxLength": 2000},
                    "acceptance_criteria": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 400},
                        "minItems": 1,
                    },
                },
                "required": ["plan_summary", "acceptance_criteria"],
                "additionalProperties": False,
            },
            handle_record_plan,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_run_critic_review",
            "Run parallel independent adversarial critic reviews via DeerFlow ModelInvoker during `review`.",
            {
                "type": "object",
                "properties": {
                    "perspectives": {"type": "array", "items": {"type": "string", "maxLength": 80}},
                    "focus": {"type": "string", "maxLength": 500},
                },
                "additionalProperties": False,
            },
            handle_run_critic,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_record_review",
            "Record a manual multi-perspective review finding during `review` (pass | concern | blocker).",
            {
                "type": "object",
                "properties": {
                    "perspective": {"type": "string", "maxLength": 80},
                    "status": {"type": "string", "enum": ["pass", "concern", "blocker"]},
                    "summary": {"type": "string", "maxLength": 2000},
                },
                "required": ["perspective", "status", "summary"],
                "additionalProperties": False,
            },
            handle_record_review,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_resolve_review",
            "Mark a review blocker as resolved with a concrete explanation of how it was addressed.",
            {
                "type": "object",
                "properties": {
                    "review_id": {"type": "string", "maxLength": 64},
                    "resolution": {"type": "string", "maxLength": 2000},
                },
                "required": ["review_id", "resolution"],
                "additionalProperties": False,
            },
            handle_resolve_review,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_record_execution",
            "Record the summary of implemented changes and touched areas during `execute`.",
            {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "maxLength": 2000},
                    "touched_areas": {"type": "array", "items": {"type": "string", "maxLength": 200}},
                },
                "required": ["summary"],
                "additionalProperties": False,
            },
            handle_record_execution,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_record_verification",
            "Record an actual verification run (test|typecheck|lint|build|manual) during `verify`.",
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["test", "typecheck", "lint", "build", "manual"]},
                    "command": {"type": "string", "maxLength": 400},
                    "status": {"type": "string", "enum": ["passed", "failed", "skipped"]},
                    "summary": {"type": "string", "maxLength": 2000},
                },
                "required": ["kind", "command", "status", "summary"],
                "additionalProperties": False,
            },
            handle_record_verification,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_advance",
            "Advance the Boost session to the next phase when all current exit gates are satisfied.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            handle_advance,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_rollback",
            "Roll back an active Boost session to `plan` or `execute` with an audit reason.",
            {
                "type": "object",
                "properties": {
                    "target_phase": {"type": "string", "enum": ["plan", "execute"]},
                    "reason": {"type": "string", "maxLength": 2000},
                },
                "required": ["target_phase", "reason"],
                "additionalProperties": False,
            },
            handle_rollback,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_complete",
            "Complete the Boost session once in `verify` with passing verification gates.",
            {
                "type": "object",
                "properties": {"final_summary": {"type": "string", "maxLength": 2000}},
                "additionalProperties": False,
            },
            handle_complete,
            response_format="content_and_artifact",
        ),
        ModelTool(
            "boost_cancel",
            "Cancel the active Boost session and lift all write gates.",
            {
                "type": "object",
                "properties": {"reason": {"type": "string", "maxLength": 2000}},
                "additionalProperties": False,
            },
            handle_cancel,
            response_format="content_and_artifact",
        ),
    )

    backend = (
        BackendAction("status", action_status),
        BackendAction("cancel", action_cancel),
        BackendAction("reset", action_reset),
    )

    fields = (
        SettingsField("default_profile", "Default Profile", "string", engine.config.default_profile),
        SettingsField("enforcement", "Write Gate Enforcement", "string", engine.config.enforcement),
        SettingsField("critic_enabled", "Independent Critic Enabled", "boolean", engine.config.critic_enabled),
    )

    return PluginContribution(
        namespace=PLUGIN_NAMESPACE,
        title="Boost Governance Gate",
        description=(
            "5-phase state machine (explore -> plan -> review -> execute -> verify), "
            "pre-execute write-gate middleware, and independent multi-perspective critic review."
        ),
        enabled=engine.config.enabled,
        fields=fields,
        backend=backend,
        tools=tools,
    )


def _require_action_scope(
    payload: Mapping[str, Any],
    ctx: ActionContext,
    *,
    require_session: bool,
) -> tuple[str, str]:
    owner = (ctx.principal.user_id or "").strip()
    if not owner:
        raise PermissionError("Authenticated principal user_id is required.")
    if require_session and (isinstance(ctx, ToolContext) or ctx.interaction != "session"):
        raise PermissionError("Destructive Boost backend actions require an authenticated browser session.")
    thread_id = _as_str(payload.get("thread_id")).strip()
    if not thread_id or len(thread_id) > 128:
        raise ValueError("`thread_id` must be a non-empty string (<= 128 chars).")
    return owner, thread_id


def _as_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _as_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
