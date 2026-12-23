"""Async tests for independent multi-perspective critic reviews via ModelInvoker."""

from __future__ import annotations

import asyncio
import json

from deerflow_extension_api import (
    ModelInvocationFailed,
    ModelInvocationRequest,
    ModelInvocationResult,
    ModelOutputValidationError,
)

from deerflow_extension_boost import (
    BoostEngine,
    MemoryBoostStore,
    parse_boost_config,
    parse_critic_payload,
    run_independent_critic_review,
)


def _engine_in_review(overrides: dict | None = None) -> BoostEngine:
    engine = BoostEngine(parse_boost_config(overrides), MemoryBoostStore())
    engine.start("alice", "t1", "Redesign webhook replay protection")
    engine.record_explore("alice", "t1", "No timestamp window or nonce cache.")
    engine.advance("alice", "t1")
    engine.record_plan("alice", "t1", "Add 5m window + Redis nonce set.", ["Replays return 401"])
    engine.advance("alice", "t1")
    return engine


def test_parse_critic_payload_variants() -> None:
    status, summary, recs = parse_critic_payload(
        structured_output={"status": "pass", "summary": "Solid design.", "recommendations": ["Add metric"]},
        raw_content="",
    )
    assert status == "pass"
    assert summary == "Solid design."
    assert recs == ["Add metric"]

    fenced = 'Sure:\n```json\n{"status":"blocker","summary":"Leaked sk-ant-abcdefghijklmnop1234"}\n```'
    status2, summary2, recs2 = parse_critic_payload(structured_output=None, raw_content=fenced)
    assert status2 == "blocker"
    assert "sk-ant-abcdefghijklmnop1234" not in summary2
    assert "[REDACTED]" in summary2
    assert recs2 == []


def test_concurrent_independent_critic_with_model_role_and_blocker() -> None:
    engine = _engine_in_review(
        {
            "critic_model_role": "reasoning",
            "critic_max_concurrency": 2,
            "min_review_perspectives": 3,
            "review_perspectives": ["architecture", "security", "edge-cases"],
        }
    )

    active = 0
    peak = 0
    seen_roles: list[str | None] = []

    class FakeInvoker:
        async def invoke(self, request: ModelInvocationRequest) -> ModelInvocationResult:
            nonlocal active, peak
            seen_roles.append(request.model_role)
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

            if request.purpose == "boost-critic:security":
                return ModelInvocationResult(
                    content="",
                    structured_output={
                        "status": "blocker",
                        "summary": "Redis failure must fail closed with 503.",
                        "recommendations": ["Fail closed on nonce store outage"],
                    },
                    resolved_model="deepseek-r1",
                )
            return ModelInvocationResult(
                content=json.dumps({"status": "pass", "summary": "Sound invariants."}),
                resolved_model="deepseek-r1",
            )

    batch = asyncio.run(run_independent_critic_review(engine, "alice", "t1", FakeInvoker()))
    assert batch.ok is True
    assert len(batch.succeeded) == 3
    assert len(batch.failed) == 0
    assert peak <= 2
    assert seen_roles == ["reasoning", "reasoning", "reasoning"]
    assert all(r["source"] == "independent-critic" for r in batch.succeeded)

    # Blocker prevents advancing to execute
    assert engine.advance("alice", "t1").code == "GATE_BLOCKED"
    blocker = next(r for r in batch.succeeded if r["status"] == "blocker")
    engine.resolve_review("alice", "t1", blocker["id"], "Return 503 on Redis error.")
    assert engine.advance("alice", "t1").state["phase"] == "execute"


def test_critic_partial_failure_degrades_gracefully() -> None:
    engine = _engine_in_review(
        {
            "critic_max_concurrency": 3,
            "review_perspectives": ["architecture", "security", "edge-cases"],
        }
    )

    class FlakyInvoker:
        async def invoke(self, request: ModelInvocationRequest) -> ModelInvocationResult:
            if request.purpose == "boost-critic:security":
                raise ModelInvocationFailed("Upstream 429 rate limit")
            if request.purpose == "boost-critic:edge-cases":
                return ModelInvocationResult(content="Not valid JSON at all")
            return ModelInvocationResult(
                content="",
                structured_output={"status": "pass", "summary": "Clean module separation."},
                resolved_model="gpt-5.2",
            )

    batch = asyncio.run(run_independent_critic_review(engine, "alice", "t1", FlakyInvoker()))
    assert batch.ok is True
    assert len(batch.succeeded) == 1
    assert batch.succeeded[0]["perspective"] == "architecture"
    assert len(batch.failed) == 2


def test_require_independent_critic_gate_and_missing_invoker() -> None:
    engine = _engine_in_review({"min_review_perspectives": 2, "require_independent_critic": True})
    engine.record_review("alice", "t1", "architecture", "pass", "Self check 1.")
    engine.record_review("alice", "t1", "security", "pass", "Self check 2.")
    assert engine.advance("alice", "t1").code == "GATE_BLOCKED"

    missing = asyncio.run(run_independent_critic_review(engine, "alice", "t1", None))
    assert missing.ok is False
    assert "ModelInvoker" in missing.message

    class OkInvoker:
        async def invoke(self, request: ModelInvocationRequest) -> ModelInvocationResult:
            del request
            return ModelInvocationResult(
                content="",
                structured_output={"status": "pass", "summary": "Independent check passed."},
                resolved_model="claude-opus",
            )

    batch = asyncio.run(
        run_independent_critic_review(engine, "alice", "t1", OkInvoker(), perspectives=["security"])
    )
    assert batch.ok is True
    assert engine.advance("alice", "t1").state["phase"] == "execute"


def test_critic_retries_unconstrained_on_schema_validation_error() -> None:
    engine = _engine_in_review({"review_perspectives": ["security"]})
    seen_schemas: list[bool] = []

    class FencedInvoker:
        async def invoke(self, request: ModelInvocationRequest) -> ModelInvocationResult:
            seen_schemas.append(request.response_schema is not None)
            if request.response_schema is not None:
                raise ModelOutputValidationError("Model output did not match response_schema")
            return ModelInvocationResult(
                content='```json\n{"status":"concern","summary":"Verify HMAC timing."}\n```',
                resolved_model="qwen-fenced",
            )

    batch = asyncio.run(
        run_independent_critic_review(engine, "alice", "t1", FencedInvoker(), perspectives=["security"])
    )
    assert batch.ok is True
    assert seen_schemas == [True, False]
    assert batch.succeeded[0]["status"] == "concern"
    assert batch.succeeded[0]["critic_agent"] == "qwen-fenced"
