"""Tests for DeerFlow TOOL_VISIBLE write-gate middleware and task lifecycle binding."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from deerflow_extension_api import EXTENSION_TASK_STORE_KEY, ExtensionData, TaskInfo

from deerflow_extension_boost import (
    BoostEngine,
    BoostGateError,
    BoostGuardrailProvider,
    BoostTaskLifecycle,
    BoostWriteGateMiddleware,
    MemoryBoostStore,
    parse_boost_config,
)


def _make_request(task_store: ExtensionData, tool_name: str, args: dict) -> SimpleNamespace:
    runtime = SimpleNamespace(context={EXTENSION_TASK_STORE_KEY: task_store})
    return SimpleNamespace(tool_call={"name": tool_name, "args": args}, runtime=runtime)


def _setup_plan_phase(enforcement: str) -> tuple[BoostEngine, BoostWriteGateMiddleware, ExtensionData]:
    engine = BoostEngine(
        parse_boost_config({"enforcement": enforcement}),
        MemoryBoostStore(),
        workspace_root="D:/repo",
    )
    engine.start("alice", "thread-A", "Refactor billing")
    engine.record_explore("alice", "thread-A", "Found duplicate charge risk.")
    engine.advance("alice", "thread-A")  # now in plan

    app_store = ExtensionData("app")
    task_store = ExtensionData("task-1")
    lifecycle = BoostTaskLifecycle()
    asyncio.run(
        lifecycle.on_task_start(
            app_store,
            task_store,
            TaskInfo(
                task_id="task-1",
                run_id="run-1",
                thread_id="thread-A",
                kind="lead",
                metadata={"user_id": "alice"},
            ),
        )
    )
    return engine, BoostWriteGateMiddleware(engine), task_store


def test_middleware_blocks_source_writes_allows_docs_and_isolates_threads() -> None:
    engine, mw, task_store = _setup_plan_phase("block")

    # Read tools always pass
    read_req = _make_request(task_store, "read_file", {"file_path": "D:/repo/src/a.py"})
    assert mw.wrap_tool_call(read_req, lambda r: "ok") == "ok"

    # Allowlisted docs pass during plan phase
    doc_req = _make_request(task_store, "write_file", {"file_path": "D:/repo/docs/plan.md"})
    assert mw.wrap_tool_call(doc_req, lambda r: "doc") == "doc"

    # Source writes blocked during plan phase (sync and async)
    src_req = _make_request(task_store, "str_replace", {"file_path": "D:/repo/src/billing.py"})
    with pytest.raises(BoostGateError):
        mw.wrap_tool_call(src_req, lambda r: "bad")

    async def _async_handler(_req):
        return "bad"

    with pytest.raises(BoostGateError):
        asyncio.run(
            mw.awrap_tool_call(
                _make_request(task_store, "write_file", {"path": "D:/repo/src/billing.py"}),
                _async_handler,
            )
        )

    # Another thread for the same user is unaffected
    other_store = ExtensionData("task-2")
    asyncio.run(
        BoostTaskLifecycle().on_task_start(
            ExtensionData("app"),
            other_store,
            TaskInfo(
                task_id="task-2",
                run_id="run-2",
                thread_id="thread-B",
                kind="lead",
                metadata={"user_id": "alice"},
            ),
        )
    )
    other_req = _make_request(other_store, "write_file", {"file_path": "D:/repo/src/billing.py"})
    assert mw.wrap_tool_call(other_req, lambda r: "allowed") == "allowed"

    # Advance thread-A to execute -> source writes now pass
    engine.record_plan("alice", "thread-A", "Add idempotency key.", ["No double charge"])
    engine.advance("alice", "thread-A")
    engine.record_review("alice", "thread-A", "architecture", "pass", "Good.")
    engine.record_review("alice", "thread-A", "security", "pass", "Good.")
    engine.advance("alice", "thread-A")
    exec_req = _make_request(task_store, "str_replace", {"file_path": "D:/repo/src/billing.py"})
    assert mw.wrap_tool_call(exec_req, lambda r: "written") == "written"


def test_middleware_warn_and_off_modes() -> None:
    _engine_w, mw_warn, store_w = _setup_plan_phase("warn")
    warn_req = _make_request(store_w, "edit_file", {"file_path": "src/a.py"})
    assert mw_warn.wrap_tool_call(warn_req, lambda r: "warned") == "warned"

    _engine_o, mw_off, store_o = _setup_plan_phase("off")
    off_req = _make_request(store_o, "edit_file", {"file_path": "src/a.py"})
    assert mw_off.wrap_tool_call(off_req, lambda r: "bypassed") == "bypassed"


def test_observational_middleware_and_guardrail_provider() -> None:
    engine, _mw, store = _setup_plan_phase("block")

    # Observational mode (used inside DeerFlow IsolatedMiddleware) never breaks downstream handler
    obs_mw = BoostWriteGateMiddleware(engine, observational=True)
    req = _make_request(store, "write_file", {"file_path": "D:/repo/src/billing.py"})
    assert obs_mw.wrap_tool_call(req, lambda r: "observed") == "observed"

    # GuardrailProvider enforces hard fail-closed blocking for DeerFlow GuardrailMiddleware
    provider = BoostGuardrailProvider(engine)
    denied = provider.evaluate(
        SimpleNamespace(
            tool_name="write_file",
            tool_input={"file_path": "D:/repo/src/billing.py"},
            user_id="alice",
            thread_id="thread-A",
        )
    )
    assert denied.allow is False
    assert denied.reasons and denied.reasons[0].code == "boost.write_gate.blocked"

    allowed_doc = asyncio.run(
        provider.aevaluate(
            SimpleNamespace(
                tool_name="write_file",
                tool_input={"file_path": "D:/repo/docs/plan.md"},
                user_id="alice",
                thread_id="thread-A",
            )
        )
    )
    assert allowed_doc.allow is True
