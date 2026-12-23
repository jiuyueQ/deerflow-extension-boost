"""Regression tests through DeerFlow's real host GuardrailMiddleware.

Automatically skipped in standalone unit-test environments that install only
`deerflow-extension-api`; executes in full against the real DeerFlow host
runtime (`deerflow.guardrails.middleware.GuardrailMiddleware`).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

guardrail_mod = pytest.importorskip("deerflow.guardrails.middleware")
GuardrailMiddleware = guardrail_mod.GuardrailMiddleware

from langchain_core.messages import ToolMessage  # noqa: E402

from deerflow_extension_boost import (  # noqa: E402
    BoostEngine,
    BoostGuardrailProvider,
    MemoryBoostStore,
    SqliteBoostStore,
    clear_active_engine,
    parse_boost_config,
)


def _tool_request(
    tool_name: str,
    args: dict,
    *,
    user_id: str | None = "alice",
    thread_id: str | None = "thread-lead-sub",
    is_subagent: bool = False,
) -> SimpleNamespace:
    context: dict[str, object] = {"is_subagent": is_subagent}
    if user_id is not None:
        context["user_id"] = user_id
    if thread_id is not None:
        context["thread_id"] = thread_id
    runtime = SimpleNamespace(context=context)
    return SimpleNamespace(
        tool_call={"id": f"call-{tool_name}", "name": tool_name, "args": args},
        runtime=runtime,
        tool=None,
    )


def test_real_guardrail_middleware_denies_missing_engine_and_thread_id() -> None:
    clear_active_engine()
    mw_no_engine = GuardrailMiddleware(BoostGuardrailProvider(), fail_closed=True)

    called = False

    def _downstream(_req):
        nonlocal called
        called = True
        return "EXECUTED"

    # Protected write denied when no engine is bound
    res = mw_no_engine.wrap_tool_call(
        _tool_request("write_file", {"file_path": "src/a.py"}),
        _downstream,
    )
    assert called is False
    assert isinstance(res, ToolMessage) and res.status == "error"
    assert "boost.write_gate.missing_engine" in res.content

    # Read tool still allowed even without an engine
    assert (
        mw_no_engine.wrap_tool_call(
            _tool_request("read_file", {"file_path": "src/a.py"}),
            lambda _r: "READ_OK",
        )
        == "READ_OK"
    )

    # Protected write denied when engine exists but thread_id is missing
    engine = BoostEngine(parse_boost_config({"enforcement": "block"}), MemoryBoostStore())
    mw_with_engine = GuardrailMiddleware(BoostGuardrailProvider(engine), fail_closed=True)
    res_no_thread = mw_with_engine.wrap_tool_call(
        _tool_request("str_replace", {"file_path": "src/a.py"}, thread_id=None),
        _downstream,
    )
    assert called is False
    assert isinstance(res_no_thread, ToolMessage) and res_no_thread.status == "error"
    assert "boost.write_gate.missing_thread_id" in res_no_thread.content

    # Explicitly non-participating thread (valid engine + valid thread_id, no Boost session) passes
    assert (
        mw_with_engine.wrap_tool_call(
            _tool_request("write_file", {"file_path": "src/a.py"}, thread_id="thread-non-boost"),
            lambda _r: "NON_BOOST_OK",
        )
        == "NON_BOOST_OK"
    )


def test_real_guardrail_middleware_lead_and_subagent_enforcement(tmp_path: Path) -> None:
    engine = BoostEngine(
        parse_boost_config(
            {
                "enforcement": "block",
                "storage_path": str(tmp_path / "boost.sqlite3"),
                "extra_gated_tools": ["bash"],
            }
        ),
        SqliteBoostStore(tmp_path / "boost.sqlite3"),
        workspace_root="D:/repo",
    )
    engine.start("alice", "thread-lead-sub", "Harden billing pipeline")
    engine.record_explore("alice", "thread-lead-sub", "Mapped billing call sites.")
    engine.advance("alice", "thread-lead-sub")  # phase = plan

    mw = GuardrailMiddleware(BoostGuardrailProvider(engine), fail_closed=True)

    # Lead agent blocked on source write, allowed on docs
    lead_denied = mw.wrap_tool_call(
        _tool_request("write_file", {"file_path": "D:/repo/src/billing.py"}, is_subagent=False),
        lambda _r: "BAD",
    )
    assert isinstance(lead_denied, ToolMessage) and lead_denied.status == "error"
    assert "boost.write_gate.blocked" in lead_denied.content

    assert (
        mw.wrap_tool_call(
            _tool_request("write_file", {"file_path": "D:/repo/docs/plan.md"}, is_subagent=False),
            lambda _r: "DOC_OK",
        )
        == "DOC_OK"
    )

    # Subagent on the same thread is also blocked (sync & async), including extra_gated_tools
    sub_denied_sync = mw.wrap_tool_call(
        _tool_request("edit_file", {"file_path": "D:/repo/src/billing.py"}, is_subagent=True),
        lambda _r: "BAD",
    )
    assert isinstance(sub_denied_sync, ToolMessage) and sub_denied_sync.status == "error"

    async def _async_bad(_req):
        return "BAD"

    sub_denied_async = asyncio.run(
        mw.awrap_tool_call(
            _tool_request("bash", {"command": "rm -rf src/billing.py"}, is_subagent=True),
            _async_bad,
        )
    )
    assert isinstance(sub_denied_async, ToolMessage) and sub_denied_async.status == "error"

    # Advance to execute -> both lead and subagent writes are unblocked
    engine.record_plan("alice", "thread-lead-sub", "Add idempotency key.", ["No double charge"])
    engine.advance("alice", "thread-lead-sub")
    engine.record_review("alice", "thread-lead-sub", "architecture", "pass", "Sound.")
    engine.record_review("alice", "thread-lead-sub", "security", "pass", "Sound.")
    engine.advance("alice", "thread-lead-sub")  # phase = execute

    assert (
        mw.wrap_tool_call(
            _tool_request("write_file", {"file_path": "D:/repo/src/billing.py"}, is_subagent=False),
            lambda _r: "LEAD_WRITTEN",
        )
        == "LEAD_WRITTEN"
    )
    assert (
        mw.wrap_tool_call(
            _tool_request("edit_file", {"file_path": "D:/repo/src/billing.py"}, is_subagent=True),
            lambda _r: "SUB_WRITTEN",
        )
        == "SUB_WRITTEN"
    )
