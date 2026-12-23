"""Independent multi-perspective critic review backed by DeerFlow ModelInvoker."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from deerflow_extension_api import (
    ModelInvocationError,
    ModelInvocationRequest,
    ModelInvoker,
    ModelMessage,
    ModelOutputValidationError,
)

from deerflow_extension_boost.engine import BoostEngine, GateCheck, ReviewStatus
from deerflow_extension_boost.sanitize import sanitize_text

CRITIC_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["pass", "concern", "blocker"]},
        "summary": {"type": "string"},
        "recommendations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status", "summary"],
    "additionalProperties": False,
}

_PERSPECTIVE_RUBRICS: dict[str, str] = {
    "architecture": (
        "Evaluate module boundaries, coupling, data contracts, state transitions, "
        "backward compatibility, and failure isolation."
    ),
    "edge-cases": (
        "Hunt for boundary inputs, concurrency/race conditions, partial failures, "
        "idempotency gaps, empty states, and retry/rollback hazards."
    ),
    "security": (
        "Audit input validation, auth/authz, secret/PII leakage, injection risks, "
        "path traversal, and fail-closed defaults."
    ),
    "maintainability": (
        "Check clarity, testability, operational debuggability, configuration hygiene, "
        "and unnecessary complexity."
    ),
    "performance": (
        "Inspect latency bottlenecks, unbounded memory/disk growth, timeout bounds, "
        "and resource cleanup."
    ),
}

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CriticFailure:
    perspective: str
    error: str


@dataclass(frozen=True, slots=True)
class CriticBatchResult:
    ok: bool
    message: str
    model_used: str
    succeeded: list[dict[str, Any]] = field(default_factory=list)
    failed: list[CriticFailure] = field(default_factory=list)
    gate_check: GateCheck | None = None
    next_steps: list[str] = field(default_factory=list)

    def format_text(self) -> str:
        prefix = "OK" if self.ok else "FAILED"
        lines = [f"[{prefix}] {self.message}"]
        if self.succeeded:
            lines.append("")
            lines.append("Independent Critic Findings:")
            for entry in self.succeeded:
                lines.append(
                    f"- [{entry['id']}] {entry['perspective']} ({str(entry['status']).upper()}): {entry['summary']}"
                )
                for rec in entry.get("recommendations", ()):
                    lines.append(f"    -> {rec}")
        if self.failed:
            lines.append("")
            lines.append("Failed Perspectives (fallback required):")
            for item in self.failed:
                lines.append(f"- {item.perspective}: {item.error}")
        if self.next_steps:
            lines.append("")
            lines.append("Next steps:")
            for step in self.next_steps:
                lines.append(f"- {step}")
        return "\n".join(lines)

    def to_artifact(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "model_used": self.model_used,
            "succeeded": self.succeeded,
            "failed": [{"perspective": f.perspective, "error": f.error} for f in self.failed],
            "gate_allowed": self.gate_check.allowed if self.gate_check else False,
            "next_steps": self.next_steps,
        }


def build_critic_messages(
    state: Mapping[str, Any],
    perspective: str,
    extra_focus: str | None = None,
) -> tuple[ModelMessage, ModelMessage]:
    lens = perspective.strip().lower()
    rubric = _PERSPECTIVE_RUBRICS.get(
        lens,
        f"Critically inspect the proposed plan from the {lens!r} engineering perspective.",
    )
    artifacts = state["artifacts"]
    explore_notes = artifacts.get("explore_notes", [])
    criteria = artifacts.get("acceptance_criteria", [])

    explore_block = "\n".join(f"{i + 1}. {n}" for i, n in enumerate(explore_notes)) or "(none)"
    criteria_block = "\n".join(f"{i + 1}. {c}" for i, c in enumerate(criteria)) or "(none)"

    system = ModelMessage(
        role="system",
        content=(
            f"You are an independent adversarial technical reviewer evaluating a plan from ONE lens: {lens!r}. "
            f"Focus rubric: {rubric} "
            "Return 'blocker' ONLY for concrete high-impact flaws (security vulnerability, data loss, broken "
            "invariant, missing critical requirement); 'concern' for non-blocking risks; 'pass' when sound. "
            "Be concise: keep 'summary' to 2-3 sentences and 'recommendations' to at most 3 short bullets. "
            'Respond with strict JSON only: '
            '{"status":"pass"|"concern"|"blocker","summary":"...","recommendations":["..."]}.'
        ),
    )

    user_lines = [
        f"Goal: {state['goal']}",
        f"Profile: {state['profile']}",
        "",
        "Exploration Findings:",
        explore_block,
        "",
        "Proposed Plan:",
        artifacts.get("plan_summary") or "(none)",
        "",
        "Acceptance Criteria:",
        criteria_block,
    ]
    if extra_focus and extra_focus.strip():
        user_lines.extend(["", f"Additional Focus: {sanitize_text(extra_focus, 500)}"])

    return system, ModelMessage(role="user", content="\n".join(user_lines))


def parse_critic_payload(
    *,
    structured_output: Mapping[str, Any] | None,
    raw_content: str,
    max_summary_length: int = 2000,
) -> tuple[ReviewStatus, str, list[str]]:
    """Validate structured output or parse JSON from text, redacting secrets."""
    payload: Any = structured_output
    if payload is None:
        trimmed = raw_content.strip()
        if not trimmed:
            raise ValueError("Critic model returned an empty response.")
        candidate = _extract_json_object(trimmed)
        if candidate is None:
            raise ValueError("Critic response did not contain a valid JSON object.")
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise ValueError("Critic response contained malformed JSON.") from exc

    if not isinstance(payload, Mapping):
        raise ValueError("Critic payload must be a JSON object.")

    raw_status = str(payload.get("status", "")).strip().lower()
    if raw_status not in ("pass", "concern", "blocker"):
        raise ValueError(f"Invalid critic status {payload.get('status')!r}.")

    raw_summary = payload.get("summary")
    if not isinstance(raw_summary, str) or not raw_summary.strip():
        raise ValueError("Critic response is missing a non-empty `summary`.")
    summary = sanitize_text(raw_summary, max_summary_length)

    raw_recs = payload.get("recommendations", [])
    recommendations: list[str] = []
    if isinstance(raw_recs, list):
        for item in raw_recs:
            if isinstance(item, str) and (clean := sanitize_text(item, 300)):
                recommendations.append(clean)
            if len(recommendations) >= 5:
                break

    return raw_status, summary, recommendations  # type: ignore[return-value]


async def run_independent_critic_review(
    engine: BoostEngine,
    owner: str,
    thread_id: str,
    model_invoker: ModelInvoker | None,
    *,
    perspectives: Sequence[str] | None = None,
    focus: str | None = None,
    max_timeout_seconds: float | None = None,
) -> CriticBatchResult:
    default_label = engine.config.critic_model_role or "host-default"

    if not engine.config.critic_enabled:
        return CriticBatchResult(
            ok=False,
            message="Independent critic review is disabled (`critic_enabled: false`).",
            model_used=default_label,
            next_steps=["Use `boost_record_review` manually, or set `critic_enabled: true`."],
        )

    if model_invoker is None:
        return CriticBatchResult(
            ok=False,
            message="Host runtime did not bind `ModelInvoker`; independent critic review is unavailable.",
            model_used=default_label,
            next_steps=["Fall back to recording reviews manually via `boost_record_review`."],
        )

    state, warning = engine.get_state(owner, thread_id)
    if state is None or state["status"] != "active":
        return CriticBatchResult(
            ok=False,
            message=warning or "No active Boost session. Call `boost_start` and reach `review` first.",
            model_used=default_label,
            next_steps=["Start a Boost session, explore, plan, and advance to `review`."],
        )

    if state["phase"] != "review":
        return CriticBatchResult(
            ok=False,
            message=f"Independent critic review can only run in phase 'review' (current: '{state['phase']}').",
            model_used=default_label,
            next_steps=["Advance to the `review` phase before running independent critic reviews."],
        )

    targets = _select_perspectives(state, engine.config.review_perspectives, perspectives)
    if not targets:
        return CriticBatchResult(
            ok=False,
            message="No valid review perspectives specified.",
            model_used=default_label,
            next_steps=["Specify one or more perspective names such as ['architecture', 'security']."],
        )

    sem = asyncio.Semaphore(engine.config.critic_max_concurrency)
    effective_timeout = engine.config.critic_timeout_seconds
    if max_timeout_seconds is not None:
        effective_timeout = min(effective_timeout, max_timeout_seconds)

    async def _run_one(lens: str) -> tuple[str, tuple[ReviewStatus, str, list[str], str] | None, str | None]:
        messages = build_critic_messages(state, lens, focus)
        request = ModelInvocationRequest(
            messages=messages,
            model_role=engine.config.critic_model_role,
            purpose=f"boost-critic:{lens}",
            response_schema=CRITIC_RESPONSE_SCHEMA,
            timeout_seconds=effective_timeout,
        )
        async with sem:
            try:
                try:
                    res = await asyncio.wait_for(
                        model_invoker.invoke(request),
                        timeout=effective_timeout,
                    )
                except ModelOutputValidationError:
                    # Some OpenAI-compatible models wrap JSON in Markdown fences, which fails
                    # strict host schema validation. Retry once unconstrained and parse safely.
                    fallback_request = ModelInvocationRequest(
                        messages=messages,
                        model_role=engine.config.critic_model_role,
                        purpose=f"boost-critic:{lens}:fallback",
                        response_schema=None,
                        timeout_seconds=effective_timeout,
                    )
                    res = await asyncio.wait_for(
                        model_invoker.invoke(fallback_request),
                        timeout=effective_timeout,
                    )
                status, summary, recs = parse_critic_payload(
                    structured_output=res.structured_output,
                    raw_content=res.content,
                    max_summary_length=engine.config.max_summary_length,
                )
                resolved = res.resolved_model or default_label
                return lens, (status, summary, recs, resolved), None
            except TimeoutError:
                return lens, None, f"Critic {lens!r} timed out after {effective_timeout}s."
            except (ModelInvocationError, ValueError, RuntimeError) as exc:
                return lens, None, str(exc)

    outcomes = await asyncio.gather(*(_run_one(lens) for lens in targets))

    succeeded: list[dict[str, Any]] = []
    failed: list[CriticFailure] = []
    resolved_model = default_label

    for lens, parsed, error in outcomes:
        if error is not None or parsed is None:
            failed.append(CriticFailure(perspective=lens, error=error or "Unknown critic failure"))
            continue
        status, summary, recs, resolved = parsed
        resolved_model = resolved
        recorded = engine.record_review(
            owner,
            thread_id,
            lens,
            status,
            summary,
            source="independent-critic",
            critic_agent=resolved,
            recommendations=recs,
        )
        if recorded.ok and recorded.data is not None:
            succeeded.append(recorded.data)
        else:
            failed.append(CriticFailure(perspective=lens, error=recorded.message))

    latest, _ = engine.get_state(owner, thread_id)
    gate = engine.check_phase_exit(latest) if latest is not None else None
    next_steps = (
        ["Review gate satisfied. Call `boost_advance` to enter `execute`."]
        if gate and gate.allowed
        else [
            *(gate.missing if gate else []),
            *(
                [
                    f"Retry failed perspectives ({', '.join(f.perspective for f in failed)}) "
                    "or record them via `boost_record_review`."
                ]
                if failed
                else []
            ),
        ]
    )

    if not failed:
        msg = f"Completed {len(succeeded)} independent critic review(s) using {resolved_model}."
    elif succeeded:
        msg = (
            f"Completed {len(succeeded)}/{len(targets)} independent critic review(s) using {resolved_model} "
            f"({len(failed)} failed; degraded gracefully)."
        )
    else:
        msg = f"All {len(failed)} independent critic review call(s) failed using {resolved_model}."

    return CriticBatchResult(
        ok=len(succeeded) > 0,
        message=msg,
        model_used=resolved_model,
        succeeded=succeeded,
        failed=failed,
        gate_check=gate,
        next_steps=next_steps,
    )


def _select_perspectives(
    state: Mapping[str, Any],
    configured: Sequence[str],
    requested: Sequence[str] | None,
) -> list[str]:
    if requested:
        return _dedupe(requested)
    already = {
        str(r.get("perspective", "")).lower()
        for r in state.get("reviews", [])
        if r.get("source") == "independent-critic"
    }
    remaining = [p for p in configured if p.lower() not in already]
    return _dedupe(remaining if remaining else configured)


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = item.strip().lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _extract_json_object(text: str) -> str | None:
    match = _FENCE_RE.search(text)
    source = match.group(1).strip() if match else text
    start = source.find("{")
    end = source.rfind("}")
    if start < 0 or end <= start:
        return None
    return source[start : end + 1]
