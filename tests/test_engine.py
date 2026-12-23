"""Unit tests for BoostConfig, BoostEngine, sanitization, SQLite storage, and multi-tenant isolation."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from deerflow_extension_boost import (
    BoostEngine,
    ConfigValidationError,
    MemoryBoostStore,
    SqliteBoostStore,
    matches_allowed_write_path,
    parse_boost_config,
    redact_secrets,
    sanitize_text,
)


def _engine(overrides: dict | None = None, store=None) -> BoostEngine:
    cfg = parse_boost_config(overrides)
    return BoostEngine(cfg, store or MemoryBoostStore(), workspace_root="D:/work/demo")


def test_config_validation_and_presets(tmp_path: Path) -> None:
    std = parse_boost_config({})
    assert std.default_profile == "standard"
    assert std.min_review_perspectives == 2
    assert std.require_automated_verification is False

    strict = parse_boost_config({"default_profile": "strict", "storage_path": str(tmp_path / "boost.db")})
    assert strict.min_review_perspectives == 3
    assert strict.require_automated_verification is True
    assert strict.storage_path == tmp_path / "boost.db"

    with pytest.raises(ConfigValidationError):
        parse_boost_config({"enforcement": "invalid"})
    with pytest.raises(ConfigValidationError):
        parse_boost_config({"storage_path": "relative/path.db"})
    with pytest.raises(ConfigValidationError):
        parse_boost_config({"critic_max_concurrency": 0})
    with pytest.raises(ConfigValidationError):
        parse_boost_config({"critic_timeout_seconds": 0.5})


def test_sanitization_and_path_allowlist() -> None:
    raw = "Authorization: Bearer abcdefghijkl1234567890 api_key=super_secret_123 sk-proj-1234567890abcdef1234"
    redacted = redact_secrets(raw)
    assert "abcdefghijkl1234567890" not in redacted
    assert "super_secret_123" not in redacted
    assert "sk-proj-1234567890" not in redacted
    assert "[REDACTED]" in redacted

    truncated = sanitize_text("x" * 200, 100)
    assert len(truncated) <= 100
    assert truncated.endswith("... [truncated]")

    patterns = ("docs/**", "*.md", ".deerflow/**")
    assert matches_allowed_write_path("docs/SPEC.md", patterns) is True
    assert matches_allowed_write_path("D:\\repo\\docs\\arch\\plan.md", patterns, "D:\\repo") is True
    assert matches_allowed_write_path("README.md", patterns) is True
    assert matches_allowed_write_path("src/main.py", patterns) is False
    assert matches_allowed_write_path("docs/../../src/secret.py", patterns) is False


def test_full_five_phase_lifecycle_and_gates() -> None:
    engine = _engine()
    owner, tid = "user-1", "thread-1"

    assert engine.start(owner, tid, "   ").code == "INVALID_INPUT"

    started = engine.start(owner, tid, "Harden OAuth refresh rotation")
    assert started.ok is True
    assert started.state is not None and started.state["phase"] == "explore"

    assert engine.start(owner, tid, "Duplicate").code == "ALREADY_ACTIVE"
    assert engine.advance(owner, tid).code == "GATE_BLOCKED"

    assert engine.record_explore(owner, tid, "Missing single-flight mutex on refresh.").ok is True
    assert engine.advance(owner, tid).state["phase"] == "plan"

    assert engine.advance(owner, tid).code == "GATE_BLOCKED"
    assert (
        engine.record_plan(
            owner,
            tid,
            "Add single-flight lock and grace window.",
            ["Concurrent refresh shares one upstream call", "Revoked token returns 401"],
        ).ok
        is True
    )
    assert engine.advance(owner, tid).state["phase"] == "review"

    rev1 = engine.record_review(owner, tid, "security", "blocker", "Use constant-time comparison.")
    assert rev1.ok is True and rev1.data is not None
    assert engine.record_review(owner, tid, "edge-cases", "pass", "Clock skew handled.").ok is True
    assert engine.advance(owner, tid).code == "GATE_BLOCKED"

    assert engine.resolve_review(owner, tid, rev1.data["id"], "Use hmac.compare_digest.").ok is True
    assert engine.advance(owner, tid).state["phase"] == "execute"

    assert engine.advance(owner, tid).code == "GATE_BLOCKED"
    assert engine.record_execution(owner, tid, "Implemented lock and compare_digest.", ["src/auth.py"]).ok is True
    assert engine.advance(owner, tid).state["phase"] == "verify"

    fail_ver = engine.record_verification(
        owner,
        tid,
        "test",
        "pytest",
        "failed",
        "Failed with Bearer supersecretvalue123456",
    )
    assert fail_ver.ok is True and fail_ver.data is not None
    assert "supersecretvalue123456" not in fail_ver.data["summary"]
    assert "[REDACTED]" in fail_ver.data["summary"]
    assert engine.complete(owner, tid).code == "GATE_BLOCKED"

    assert engine.record_verification(owner, tid, "test", "pytest", "passed", "18/18 passed").ok is True
    done = engine.complete(owner, tid, "Verified end-to-end.")
    assert done.ok is True
    assert done.state is not None and done.state["status"] == "completed"


def test_strict_profile_and_controlled_rollback() -> None:
    engine = _engine()
    owner, tid = "user-1", "thread-strict"
    engine.start(owner, tid, "Migration engine", profile="strict")
    engine.record_explore(owner, tid, "No checksum validation.")
    engine.advance(owner, tid)
    engine.record_plan(owner, tid, "Add SHA-256 checksums.", ["Mismatch aborts migration"])
    engine.advance(owner, tid)

    engine.record_review(owner, tid, "architecture", "pass", "Clean.")
    engine.record_review(owner, tid, "security", "pass", "Safe.")
    assert engine.advance(owner, tid).code == "GATE_BLOCKED"  # strict requires 3

    engine.record_review(owner, tid, "edge-cases", "pass", "Transactional rollback.")
    assert engine.advance(owner, tid).state["phase"] == "execute"

    engine.record_execution(owner, tid, "Added checksum validation.")
    engine.advance(owner, tid)

    # Manual-only check blocked in strict mode
    engine.record_verification(owner, tid, "manual", "smoke check", "passed", "Looks fine")
    assert engine.complete(owner, tid).code == "GATE_BLOCKED"

    # Rollback to plan supersedes old verifications
    rolled = engine.rollback(owner, tid, "plan", "Need migration lock table")
    assert rolled.ok is True
    assert rolled.state is not None and rolled.state["phase"] == "plan"
    assert all(v["superseded"] for v in rolled.state["verifications"])


def test_sqlite_multi_tenant_isolation_and_corruption_recovery(tmp_path: Path) -> None:
    db_path = tmp_path / "boost.sqlite3"
    store = SqliteBoostStore(db_path)
    engine = _engine(store=store)

    engine.start("alice", "thread-shared", "Alice secret task")
    assert engine.get_state("bob", "thread-shared")[0] is None
    assert engine.cancel("bob", "thread-shared").code == "NO_ACTIVE_SESSION"
    assert engine.get_state("alice", "thread-shared")[0]["status"] == "active"

    # Inject corrupted JSON directly into SQLite for alice
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "UPDATE boost_sessions SET state_json = ? WHERE owner = ? AND thread_id = ?",
            ("{bad-json", "alice", "thread-shared"),
        )

    state, warning = engine.get_state("alice", "thread-shared")
    assert state is None
    assert warning is not None and "malformed JSON" in warning

    recovered = engine.start("alice", "thread-shared", "Recovered task")
    assert recovered.ok is True
    assert recovered.state is not None
    assert any(ev["type"] == "storage_recovered" for ev in recovered.state["history"])
