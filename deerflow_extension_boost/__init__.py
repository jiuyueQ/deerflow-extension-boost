"""DeerFlow extension entry point for `deerflow-extension-boost`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from deerflow_extension_api import ExtensionInstall, ExtensionRegistry, extension

from deerflow_extension_boost.config import BoostConfig, ConfigValidationError, parse_boost_config
from deerflow_extension_boost.critic import (
    CriticBatchResult,
    CriticFailure,
    build_critic_messages,
    parse_critic_payload,
    run_independent_critic_review,
)
from deerflow_extension_boost.engine import (
    ActionResult,
    BoostEngine,
    GateCheck,
    WriteGateDecision,
    is_gated_write_tool,
)
from deerflow_extension_boost.middleware import (
    BoostGateError,
    BoostGuardrailDecision,
    BoostGuardrailProvider,
    BoostGuardrailReason,
    BoostMiddlewareContributor,
    BoostTaskBinding,
    BoostTaskLifecycle,
    BoostWriteGateMiddleware,
    clear_active_engine,
    get_active_engine,
    register_active_engine,
)
from deerflow_extension_boost.plugin import PLUGIN_NAMESPACE, BoostService, build_plugin_contribution
from deerflow_extension_boost.sanitize import matches_allowed_write_path, redact_secrets, sanitize_text
from deerflow_extension_boost.storage import BoostStore, MemoryBoostStore, SqliteBoostStore

__all__ = [
    "PLUGIN_NAMESPACE",
    "ActionResult",
    "BoostConfig",
    "BoostEngine",
    "BoostGateError",
    "BoostGuardrailDecision",
    "BoostGuardrailProvider",
    "BoostGuardrailReason",
    "BoostMiddlewareContributor",
    "BoostRuntime",
    "BoostService",
    "BoostStore",
    "BoostTaskBinding",
    "BoostTaskLifecycle",
    "BoostWriteGateMiddleware",
    "ConfigValidationError",
    "CriticBatchResult",
    "CriticFailure",
    "GateCheck",
    "MemoryBoostStore",
    "SqliteBoostStore",
    "WriteGateDecision",
    "build_critic_messages",
    "build_plugin_contribution",
    "clear_active_engine",
    "create_boost_runtime",
    "get_active_engine",
    "install",
    "is_gated_write_tool",
    "matches_allowed_write_path",
    "parse_boost_config",
    "parse_critic_payload",
    "redact_secrets",
    "register_active_engine",
    "run_independent_critic_review",
    "sanitize_text",
]


@dataclass(frozen=True, slots=True)
class BoostRuntime:
    config: BoostConfig
    store: BoostStore
    engine: BoostEngine
    service: BoostService


def create_boost_runtime(
    config: Mapping[str, Any] | None = None,
    *,
    store: BoostStore | None = None,
    workspace_root: str | None = None,
) -> BoostRuntime:
    """Create a validated Boost runtime (used by `install()` and standalone callers)."""
    parsed = parse_boost_config(config)
    chosen_store: BoostStore
    if store is not None:
        chosen_store = store
    elif parsed.storage_path is not None:
        chosen_store = SqliteBoostStore(parsed.storage_path)
    else:
        chosen_store = MemoryBoostStore()

    engine = BoostEngine(parsed, chosen_store, workspace_root=workspace_root)
    service = BoostService()
    return BoostRuntime(config=parsed, store=chosen_store, engine=engine, service=service)


@extension(api="0.2.7", name="boost")
def install(registry: ExtensionRegistry, config: Mapping[str, Any]) -> None:
    """Register Boost governance tools, backend actions, write-gate middleware, and service."""
    parsed = parse_boost_config(config)
    if not parsed.enabled:
        return

    runtime = create_boost_runtime(config)
    register_active_engine(runtime.engine)
    contribution = build_plugin_contribution(runtime.engine, runtime.service)
    if registry.plugin(contribution) is not True:
        raise RuntimeError(
            "deerflow-extension-boost requires a DeerFlow host supporting `registry.plugin(...)` "
            "(deerflow-extension-api >= 0.2.7)."
        )

    registry.service(runtime.service)
    registry.task_lifecycle(BoostTaskLifecycle())
    registry.middlewares(BoostMiddlewareContributor(runtime.engine, observational=True))


_entry_point: ExtensionInstall = install
