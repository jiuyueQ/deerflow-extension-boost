"""Deterministic 5-phase Boost state machine and write-gate evaluator."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from deerflow_extension_boost.config import BoostConfig, BoostProfile, resolve_profile_rules
from deerflow_extension_boost.sanitize import matches_allowed_write_path, sanitize_text
from deerflow_extension_boost.storage import SCHEMA_VERSION, VALID_PHASES, BoostStore

ReviewStatus = Literal["pass", "concern", "blocker"]
ReviewSource = Literal["self", "independent-critic"]
VerificationKind = Literal["test", "typecheck", "lint", "build", "manual"]
VerificationStatus = Literal["passed", "failed", "skipped"]

AUTOMATED_VERIFICATION_KINDS = frozenset({"test", "typecheck", "lint", "build"})
PRE_EXECUTE_PHASES = frozenset({"explore", "plan", "review"})
WRITE_TOOL_NAMES = frozenset(
    {
        "write",
        "edit",
        "multiedit",
        "patch",
        "apply_patch",
        "write_file",
        "edit_file",
        "create_file",
        "str_replace",
        "str_replace_editor",
        "replace_file_content",
        "multi_replace_file_content",
    }
)


def is_gated_write_tool(tool_name: str, extra_tools: tuple[str, ...] = ()) -> bool:
    """Return True if `tool_name` is in the built-in write-tool set or operator extra_gated_tools."""
    normalized = tool_name.strip().lower()
    if not normalized:
        return False
    return normalized in WRITE_TOOL_NAMES or normalized in extra_tools


@dataclass(frozen=True, slots=True)
class GateCheck:
    allowed: bool
    missing: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class WriteGateDecision:
    allowed: bool
    action: Literal["allow", "warn", "block"]
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ActionResult:
    ok: bool
    message: str
    code: str | None = None
    next_steps: list[str] = field(default_factory=list)
    state: dict[str, Any] | None = None
    data: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "message": self.message,
            "next_steps": list(self.next_steps),
        }
        if self.code:
            payload["code"] = self.code
        if self.state is not None:
            payload["session_id"] = self.state["session_id"]
            payload["status"] = self.state["status"]
            payload["phase"] = self.state["phase"]
            payload["profile"] = self.state["profile"]
        if self.data is not None:
            payload["data"] = self.data
        return payload

    def format_text(self) -> str:
        prefix = "OK" if self.ok else f"BLOCKED ({self.code})" if self.code else "BLOCKED"
        lines = [f"[{prefix}] {self.message}"]
        if self.next_steps:
            lines.append("")
            lines.append("Next steps:")
            for step in self.next_steps:
                lines.append(f"- {step}")
        return "\n".join(lines)


class BoostEngine:
    """Thread- and owner-scoped Boost governance state machine."""

    def __init__(self, config: BoostConfig, store: BoostStore, workspace_root: str | None = None) -> None:
        self.config = config
        self._store = store
        self._workspace_root = workspace_root

    def get_state(self, owner: str, thread_id: str) -> tuple[dict[str, Any] | None, str | None]:
        loaded = self._store.load(owner, thread_id)
        if loaded.corrupted:
            warning = (
                f"{loaded.reason or 'Corrupted Boost state detected.'} "
                "Call `boost_cancel` / reset or start a new `boost_start` session to recover."
            )
            return None, warning
        return loaded.state, None

    def start(
        self,
        owner: str,
        thread_id: str,
        goal: str,
        profile: BoostProfile | None = None,
    ) -> ActionResult:
        clean_goal = sanitize_text(goal, self.config.max_summary_length)
        if not clean_goal:
            return ActionResult(
                ok=False,
                code="INVALID_INPUT",
                message="Cannot start Boost mode without a non-empty goal.",
                next_steps=["Provide a concrete goal to `boost_start`."],
            )

        existing, warning = self.get_state(owner, thread_id)
        if existing and existing["status"] == "active":
            return ActionResult(
                ok=False,
                code="ALREADY_ACTIVE",
                message=(
                    f"A Boost session is already active ({existing['session_id']}, "
                    f"phase: {existing['phase']}, goal: {existing['goal']!r})."
                ),
                next_steps=["Continue the active session or call `boost_cancel` before starting a new one."],
                state=existing,
            )

        chosen_profile: BoostProfile = profile or self.config.default_profile
        if chosen_profile not in ("standard", "strict"):
            return ActionResult(
                ok=False,
                code="INVALID_INPUT",
                message=f"Invalid profile {chosen_profile!r}. Expected 'standard' or 'strict'.",
                next_steps=["Use profile='standard' or profile='strict'."],
            )

        now = _iso_now()
        history: list[dict[str, str]] = []
        if warning:
            history.append({"timestamp": now, "type": "storage_recovered", "phase": "explore", "detail": warning})
        history.append(
            {
                "timestamp": now,
                "type": "started",
                "phase": "explore",
                "detail": f"Started {chosen_profile} Boost session: {clean_goal}",
            }
        )

        state: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "status": "active",
            "session_id": f"boost-{uuid.uuid4().hex[:8]}",
            "owner": owner,
            "thread_id": thread_id,
            "goal": clean_goal,
            "profile": chosen_profile,
            "phase": "explore",
            "started_at": now,
            "updated_at": now,
            "artifacts": {
                "explore_notes": [],
                "plan_summary": "",
                "acceptance_criteria": [],
                "execution_summary": "",
                "touched_areas": [],
            },
            "reviews": [],
            "verifications": [],
            "history": history,
        }
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Boost session {state['session_id']} started in phase 'explore' (profile: {chosen_profile}).",
            next_steps=[
                "Inspect the workspace and constraints without modifying production source files.",
                "Record findings with `boost_record_explore`, then call `boost_advance` to enter `plan`.",
            ],
            state=state,
        )

    def record_explore(self, owner: str, thread_id: str, note: str) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if state["phase"] != "explore":
            return self._wrong_phase(state, ("explore",))

        clean = sanitize_text(note, self.config.max_summary_length)
        if not clean:
            return self._invalid_input(state, "Explore note must be non-empty.")

        state["artifacts"]["explore_notes"].append(clean)
        count = len(state["artifacts"]["explore_notes"])
        self._touch(state, "artifact_recorded", f"Recorded exploration note #{count}.")
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Recorded exploration note #{count}.",
            next_steps=["Record additional findings or call `boost_advance` to move to `plan`."],
            state=state,
        )

    def record_plan(
        self,
        owner: str,
        thread_id: str,
        plan_summary: str,
        acceptance_criteria: list[str],
    ) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if state["phase"] != "plan":
            return self._wrong_phase(state, ("plan",))

        clean_plan = sanitize_text(plan_summary, self.config.max_summary_length)
        clean_criteria = [c for item in acceptance_criteria if (c := sanitize_text(item, 400))]
        if not clean_plan:
            return self._invalid_input(state, "Plan summary must be non-empty.")
        if not clean_criteria:
            return self._invalid_input(state, "At least one non-empty acceptance criterion is required.")

        state["artifacts"]["plan_summary"] = clean_plan
        state["artifacts"]["acceptance_criteria"] = clean_criteria
        self._touch(state, "artifact_recorded", f"Recorded plan with {len(clean_criteria)} acceptance criteria.")
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Plan saved with {len(clean_criteria)} acceptance criteria.",
            next_steps=["Call `boost_advance` to enter `review` for multi-perspective critique."],
            state=state,
        )

    def record_review(
        self,
        owner: str,
        thread_id: str,
        perspective: str,
        status: ReviewStatus,
        summary: str,
        *,
        source: ReviewSource = "self",
        critic_agent: str | None = None,
        recommendations: list[str] | None = None,
    ) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if state["phase"] != "review":
            return self._wrong_phase(state, ("review",))
        if status not in ("pass", "concern", "blocker"):
            return self._invalid_input(state, f"Invalid review status {status!r}. Expected pass, concern, or blocker.")

        clean_lens = sanitize_text(perspective, 80).lower()
        clean_summary = sanitize_text(summary, self.config.max_summary_length)
        if not clean_lens or not clean_summary:
            return self._invalid_input(state, "Review perspective and summary must be non-empty.")

        clean_recs = [r for item in (recommendations or []) if (r := sanitize_text(item, 300))][:5]
        entry: dict[str, Any] = {
            "id": f"rev-{len(state['reviews']) + 1}",
            "perspective": clean_lens,
            "status": status,
            "summary": clean_summary,
            "source": source,
            "resolved": status != "blocker",
            "recorded_at": _iso_now(),
        }
        if critic_agent:
            entry["critic_agent"] = sanitize_text(critic_agent, 120)
        if clean_recs:
            entry["recommendations"] = clean_recs

        state["reviews"].append(entry)
        self._touch(state, "review_recorded", f"Review {entry['id']} ({clean_lens}, {source}): {status}.")
        self._store.save(owner, thread_id, state)

        gate = self.check_phase_exit(state)
        return ActionResult(
            ok=True,
            message=f"Recorded {clean_lens} review ({entry['id']}, {source}) with status '{status}'.",
            next_steps=(
                ["Review gate satisfied. Call `boost_advance` to enter `execute`."]
                if gate.allowed
                else gate.missing
            ),
            state=state,
            data=entry,
        )

    def resolve_review(self, owner: str, thread_id: str, review_id: str, resolution: str) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None

        clean_res = sanitize_text(resolution, self.config.max_summary_length)
        if not clean_res:
            return self._invalid_input(state, "Resolution note must be non-empty.")

        target = next((r for r in state["reviews"] if r["id"] == review_id.strip()), None)
        if target is None:
            return ActionResult(
                ok=False,
                code="NOT_FOUND",
                message=f"Review entry {review_id!r} was not found.",
                next_steps=["Inspect review IDs via `boost_status`."],
                state=state,
            )

        target["resolved"] = True
        target["resolution"] = clean_res
        self._touch(state, "review_resolved", f"Resolved review {target['id']} ({target['perspective']}).")
        self._store.save(owner, thread_id, state)

        gate = self.check_phase_exit(state)
        return ActionResult(
            ok=True,
            message=f"Marked review {target['id']} as resolved.",
            next_steps=(
                ["Review gate satisfied. Call `boost_advance` to enter `execute`."]
                if gate.allowed
                else gate.missing
            ),
            state=state,
            data=target,
        )

    def record_execution(
        self,
        owner: str,
        thread_id: str,
        summary: str,
        touched_areas: list[str] | None = None,
    ) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if state["phase"] != "execute":
            return self._wrong_phase(state, ("execute",))

        clean_summary = sanitize_text(summary, self.config.max_summary_length)
        if not clean_summary:
            return self._invalid_input(state, "Execution summary must be non-empty.")

        clean_areas = [a for item in (touched_areas or []) if (a := sanitize_text(item, 200))]
        state["artifacts"]["execution_summary"] = clean_summary
        state["artifacts"]["touched_areas"] = clean_areas
        self._touch(state, "artifact_recorded", "Recorded execution summary.")
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message="Execution summary recorded.",
            next_steps=["Call `boost_advance` to enter `verify` and run verification checks."],
            state=state,
        )

    def record_verification(
        self,
        owner: str,
        thread_id: str,
        kind: VerificationKind,
        command: str,
        status: VerificationStatus,
        summary: str,
    ) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if state["phase"] != "verify":
            return self._wrong_phase(state, ("verify",))
        if kind not in ("test", "typecheck", "lint", "build", "manual"):
            return self._invalid_input(state, f"Invalid verification kind {kind!r}.")
        if status not in ("passed", "failed", "skipped"):
            return self._invalid_input(state, f"Invalid verification status {status!r}.")

        clean_cmd = sanitize_text(command, 400)
        clean_summary = sanitize_text(summary, self.config.max_summary_length)
        if not clean_cmd or not clean_summary:
            return self._invalid_input(state, "Verification command and summary must be non-empty.")

        if status == "passed":
            for prev in state["verifications"]:
                if (
                    not prev.get("superseded")
                    and prev.get("status") == "failed"
                    and prev.get("kind") == kind
                    and str(prev.get("command", "")).lower() == clean_cmd.lower()
                ):
                    prev["superseded"] = True

        entry: dict[str, Any] = {
            "id": f"ver-{len(state['verifications']) + 1}",
            "kind": kind,
            "command": clean_cmd,
            "status": status,
            "summary": clean_summary,
            "superseded": False,
            "recorded_at": _iso_now(),
        }
        state["verifications"].append(entry)
        self._touch(state, "verification_recorded", f"Verification {entry['id']} ({kind}): {status}.")
        self._store.save(owner, thread_id, state)

        gate = self.check_phase_exit(state)
        return ActionResult(
            ok=True,
            message=f"Recorded {kind} verification ({entry['id']}): {status}.",
            next_steps=(
                ["Verification gate satisfied. Call `boost_complete` to finish the Boost session."]
                if gate.allowed
                else gate.missing
            ),
            state=state,
            data=entry,
        )

    def advance(self, owner: str, thread_id: str) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None

        current_idx = VALID_PHASES.index(state["phase"])
        if current_idx >= len(VALID_PHASES) - 1:
            return ActionResult(
                ok=False,
                code="INVALID_TRANSITION",
                message="Already in final phase 'verify'. Call `boost_complete` after passing verification.",
                next_steps=["Record passing verification evidence and call `boost_complete`."],
                state=state,
            )

        gate = self.check_phase_exit(state)
        if not gate.allowed:
            self._touch(state, "gate_blocked", f"Blocked advancing from {state['phase']}: {'; '.join(gate.missing)}")
            self._store.save(owner, thread_id, state)
            return ActionResult(
                ok=False,
                code="GATE_BLOCKED",
                message=f"Cannot advance from '{state['phase']}' because exit criteria are not met.",
                next_steps=gate.missing,
                state=state,
            )

        next_phase = VALID_PHASES[current_idx + 1]
        state["phase"] = next_phase
        self._touch(state, "phase_advanced", f"Advanced phase to {next_phase}.")
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Advanced Boost phase to '{next_phase}'.",
            next_steps=self._next_steps_for_phase(next_phase, state["profile"]),
            state=state,
        )

    def rollback(
        self,
        owner: str,
        thread_id: str,
        target_phase: Literal["plan", "execute"],
        reason: str,
    ) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None
        if target_phase not in ("plan", "execute"):
            return self._invalid_input(state, "Rollback target_phase must be 'plan' or 'execute'.")

        clean_reason = sanitize_text(reason, self.config.max_summary_length)
        if not clean_reason:
            return self._invalid_input(state, "Rollback reason must be non-empty.")

        current_idx = VALID_PHASES.index(state["phase"])
        target_idx = VALID_PHASES.index(target_phase)
        if target_idx >= current_idx:
            return ActionResult(
                ok=False,
                code="INVALID_TRANSITION",
                message=f"Cannot rollback from '{state['phase']}' to '{target_phase}'. Target must be earlier.",
                next_steps=["Use `boost_advance` to move forward, or rollback to an earlier phase."],
                state=state,
            )

        if state["phase"] == "verify":
            for ver in state["verifications"]:
                ver["superseded"] = True

        previous = state["phase"]
        state["phase"] = target_phase
        self._touch(state, "phase_rolled_back", f"Rolled back from {previous} to {target_phase}: {clean_reason}")
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Rolled back from '{previous}' to '{target_phase}'.",
            next_steps=self._next_steps_for_phase(target_phase, state["profile"]),
            state=state,
        )

    def complete(self, owner: str, thread_id: str, final_summary: str | None = None) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None

        if state["phase"] != "verify":
            return ActionResult(
                ok=False,
                code="GATE_BLOCKED",
                message=f"Cannot complete Boost session from phase '{state['phase']}'. Reach 'verify' first.",
                next_steps=self.check_phase_exit(state).missing,
                state=state,
            )

        gate = self.check_phase_exit(state)
        if not gate.allowed:
            self._touch(state, "gate_blocked", f"Blocked completion: {'; '.join(gate.missing)}")
            self._store.save(owner, thread_id, state)
            return ActionResult(
                ok=False,
                code="GATE_BLOCKED",
                message="Verification gate failed; cannot complete Boost session yet.",
                next_steps=gate.missing,
                state=state,
            )

        now = _iso_now()
        state["status"] = "completed"
        state["completed_at"] = now
        detail = (
            f"Completed Boost session: {sanitize_text(final_summary, self.config.max_summary_length)}"
            if final_summary
            else "Completed Boost session after passing all gates."
        )
        self._touch(state, "completed", detail)
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Boost session {state['session_id']} completed successfully.",
            next_steps=["Report verified results, residual risks, and rollout steps to the user."],
            state=state,
        )

    def cancel(self, owner: str, thread_id: str, reason: str | None = None) -> ActionResult:
        state, err = self._require_active(owner, thread_id)
        if err is not None:
            return err
        assert state is not None

        state["status"] = "cancelled"
        detail = (
            f"Cancelled Boost session: {sanitize_text(reason, self.config.max_summary_length)}"
            if reason
            else "Cancelled Boost session by request."
        )
        self._touch(state, "cancelled", detail)
        self._store.save(owner, thread_id, state)
        return ActionResult(
            ok=True,
            message=f"Boost session {state['session_id']} has been cancelled.",
            next_steps=["Gates are lifted. Start a new session via `boost_start` when needed."],
            state=state,
        )

    def reset(self, owner: str, thread_id: str) -> ActionResult:
        self._store.delete(owner, thread_id)
        return ActionResult(
            ok=True,
            message="Boost state cleared for this thread.",
            next_steps=["Call `boost_start` to start a fresh Boost session."],
        )

    def check_phase_exit(self, state: dict[str, Any]) -> GateCheck:
        missing: list[str] = []
        min_reviews, require_auto = resolve_profile_rules(self.config, state["profile"])
        phase = state["phase"]

        if phase == "explore":
            if not state["artifacts"]["explore_notes"]:
                missing.append("Record at least one exploration finding via `boost_record_explore`.")
        elif phase == "plan":
            if not state["artifacts"]["plan_summary"].strip():
                missing.append("Record a concrete plan summary via `boost_record_plan`.")
            if not state["artifacts"]["acceptance_criteria"]:
                missing.append("Define at least one acceptance criterion in `boost_record_plan`.")
        elif phase == "review":
            distinct = {str(r.get("perspective", "")).lower() for r in state["reviews"]}
            if len(distinct) < min_reviews:
                missing.append(
                    f"Record reviews from at least {min_reviews} distinct perspectives (current: {len(distinct)})."
                )
            if self.config.require_independent_critic and not any(
                r.get("source") == "independent-critic" for r in state["reviews"]
            ):
                missing.append(
                    "Run at least one independent critic review via `boost_run_critic_review`."
                )
            open_blockers = [
                r["id"] for r in state["reviews"] if r.get("status") == "blocker" and not r.get("resolved")
            ]
            if open_blockers:
                missing.append(
                    f"Resolve all open review blockers ({', '.join(open_blockers)}) via `boost_resolve_review`."
                )
        elif phase == "execute":
            if not state["artifacts"]["execution_summary"].strip():
                missing.append("Record an execution summary via `boost_record_execution`.")
        elif phase == "verify":
            active = [v for v in state["verifications"] if not v.get("superseded")]
            passed = [v for v in active if v.get("status") == "passed"]
            failed = [v for v in active if v.get("status") == "failed"]
            if not passed:
                missing.append("Record at least one PASSED verification check via `boost_record_verification`.")
            if require_auto and not any(v.get("kind") in AUTOMATED_VERIFICATION_KINDS for v in passed):
                missing.append(
                    "Strict mode requires at least one PASSED automated check (test, typecheck, lint, or build)."
                )
            if failed:
                failed_ids = ", ".join(f"{v['id']}:{v['kind']}" for v in failed)
                missing.append(f"Resolve failed verification checks ({failed_ids}) or rollback to fix.")

        return GateCheck(allowed=not missing, missing=missing)

    def evaluate_write_gate(
        self,
        owner: str,
        thread_id: str,
        tool_name: str,
        file_path: str | None = None,
    ) -> WriteGateDecision:
        if self.config.enforcement == "off" or not self.config.block_writes_before_execute:
            return WriteGateDecision(allowed=True, action="allow")

        if not is_gated_write_tool(tool_name, self.config.extra_gated_tools):
            return WriteGateDecision(allowed=True, action="allow")

        state, warning = self.get_state(owner, thread_id)
        if warning is not None:
            reason = (
                f"[deerflow-boost] Write tool {tool_name!r} blocked because Boost session state is corrupted "
                f"({warning}). Run `boost_start` or `reset` to recover before editing."
            )
            if self.config.enforcement == "warn":
                return WriteGateDecision(allowed=True, action="warn", reason=reason)
            return WriteGateDecision(allowed=False, action="block", reason=reason)

        if state is None or state["status"] != "active" or state["phase"] not in PRE_EXECUTE_PHASES:
            return WriteGateDecision(allowed=True, action="allow")

        if file_path and matches_allowed_write_path(
            file_path, self.config.allowed_write_patterns, self._workspace_root
        ):
            return WriteGateDecision(allowed=True, action="allow")

        target = repr(file_path) if file_path else "workspace files"
        reason = (
            f"[deerflow-boost] Write tool {tool_name!r} on {target} is gated during phase '{state['phase']}'. "
            "Complete exploration, planning, and multi-perspective review (advance to 'execute') before "
            "modifying source files, or call `boost_cancel` to leave Boost mode."
        )

        if self.config.enforcement == "warn":
            self._touch(state, "gate_warned", reason)
            self._store.save(owner, thread_id, state)
            return WriteGateDecision(allowed=True, action="warn", reason=reason)

        self._touch(state, "gate_blocked", reason)
        self._store.save(owner, thread_id, state)
        return WriteGateDecision(allowed=False, action="block", reason=reason)

    def format_status(self, owner: str, thread_id: str) -> tuple[str, dict[str, Any]]:
        state, warning = self.get_state(owner, thread_id)
        if state is None:
            lines = [
                "Boost Mode: IDLE",
                f"Default profile: {self.config.default_profile} | Enforcement: {self.config.enforcement}",
                "Call `boost_start` with a task goal to enter Boost mode.",
            ]
            if warning:
                lines.insert(0, f"Warning: {warning}")
            return "\n".join(lines), {"status": "idle", "warning": warning}

        min_reviews, _ = resolve_profile_rules(self.config, state["profile"])
        open_blockers = [r["id"] for r in state["reviews"] if r.get("status") == "blocker" and not r.get("resolved")]
        independent_count = sum(1 for r in state["reviews"] if r.get("source") == "independent-critic")
        distinct = {str(r.get("perspective", "")).lower() for r in state["reviews"]}
        active_ver = [v for v in state["verifications"] if not v.get("superseded")]
        passed = sum(1 for v in active_ver if v.get("status") == "passed")
        failed = sum(1 for v in active_ver if v.get("status") == "failed")
        gate = self.check_phase_exit(state) if state["status"] == "active" else GateCheck(allowed=True)

        lines = [
            f"Boost Mode: {state['status'].upper()} ({state['profile']})",
            f"Session: {state['session_id']}",
            f"Goal: {state['goal']}",
            f"Phase: {state['phase']} | Enforcement: {self.config.enforcement}",
            f"Explore notes: {len(state['artifacts']['explore_notes'])}",
            (
                f"Plan recorded: {'yes' if state['artifacts']['plan_summary'] else 'no'} "
                f"(criteria: {len(state['artifacts']['acceptance_criteria'])})"
            ),
            (
                f"Reviews: {len(distinct)}/{min_reviews} perspectives (independent: {independent_count}) | "
                f"Open blockers: {len(open_blockers)}"
            ),
            f"Execution summary: {'yes' if state['artifacts']['execution_summary'] else 'no'}",
            f"Verifications (active): {passed} passed, {failed} failed",
        ]
        if not gate.allowed:
            lines.append("")
            lines.append("Pending gate requirements:")
            for item in gate.missing:
                lines.append(f"- {item}")

        artifact = {
            "session_id": state["session_id"],
            "status": state["status"],
            "phase": state["phase"],
            "profile": state["profile"],
            "goal": state["goal"],
            "open_blockers": open_blockers,
            "independent_reviews": independent_count,
            "passed_verifications": passed,
            "failed_verifications": failed,
            "gate_allowed": gate.allowed,
            "missing": gate.missing,
        }
        return "\n".join(lines), artifact

    def _require_active(self, owner: str, thread_id: str) -> tuple[dict[str, Any] | None, ActionResult | None]:
        state, warning = self.get_state(owner, thread_id)
        if state is None or state["status"] != "active":
            return None, ActionResult(
                ok=False,
                code="STORAGE_CORRUPTED" if warning else "NO_ACTIVE_SESSION",
                message=warning or "No active Boost session for this thread. Call `boost_start` first.",
                next_steps=["Call `boost_start` with your task goal."],
            )
        return state, None

    def _wrong_phase(self, state: dict[str, Any], expected: tuple[str, ...]) -> ActionResult:
        joined = " or ".join(f"'{p}'" for p in expected)
        return ActionResult(
            ok=False,
            code="WRONG_PHASE",
            message=f"Action requires phase {joined}, but current phase is '{state['phase']}'.",
            next_steps=self._next_steps_for_phase(state["phase"], state["profile"]),
            state=state,
        )

    def _invalid_input(self, state: dict[str, Any], message: str) -> ActionResult:
        return ActionResult(
            ok=False,
            code="INVALID_INPUT",
            message=message,
            next_steps=["Provide valid non-empty arguments and retry."],
            state=state,
        )

    def _next_steps_for_phase(self, phase: str, profile: BoostProfile) -> list[str]:
        min_reviews, _ = resolve_profile_rules(self.config, profile)
        if phase == "explore":
            return ["Call `boost_record_explore` with findings, then `boost_advance`."]
        if phase == "plan":
            return ["Call `boost_record_plan` with plan summary & acceptance criteria, then `boost_advance`."]
        if phase == "review":
            return [
                f"Run `boost_run_critic_review` (or `boost_record_review`) for at least {min_reviews} perspectives, "
                "resolve all blockers, then call `boost_advance`."
            ]
        if phase == "execute":
            return ["Implement the approved plan, call `boost_record_execution`, then `boost_advance`."]
        return ["Run real checks, record each via `boost_record_verification`, then call `boost_complete`."]

    def _touch(self, state: dict[str, Any], event_type: str, detail: str) -> None:
        now = _iso_now()
        state["updated_at"] = now
        state["history"].append({"timestamp": now, "type": event_type, "phase": state["phase"], "detail": detail})
        if len(state["history"]) > 200:
            state["history"] = state["history"][-200:]


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()
