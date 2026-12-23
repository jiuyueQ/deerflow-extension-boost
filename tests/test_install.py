"""Integration tests verifying DeerFlow ExtensionRegistry wiring, PluginContribution, and manifest."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from deerflow_extension_api import (
    ActionContext,
    AgentBuildContext,
    AgentScope,
    ExtensionData,
    ExtensionPrincipal,
    ExtensionRuntimeDeps,
    ModelInvocationRequest,
    ModelInvocationResult,
    Placement,
    PluginContribution,
    ToolContext,
)

import deerflow_extension_boost
from deerflow_extension_boost import PLUGIN_NAMESPACE, install


class FullHostTestRegistry:
    """Minimal host registry fake compatible with deerflow-extension-api 0.2.7 through 0.2.16+."""

    def __init__(self, *, support_plugins: bool = True) -> None:
        self._support_plugins = support_plugins
        self.plugins: list[PluginContribution] = []
        self.services: list[object] = []
        self.middleware_contributors: list[object] = []
        self.task_lifecycles: list[object] = []

    def plugin(self, contribution: PluginContribution) -> bool:
        if not self._support_plugins:
            return False
        self.plugins.append(contribution)
        return True

    def service(self, service: object) -> None:
        self.services.append(service)

    def middlewares(self, contributor: object) -> None:
        self.middleware_contributors.append(contributor)

    def task_lifecycle(self, contributor: object) -> None:
        self.task_lifecycles.append(contributor)


def test_manifest_json_conforms_to_deerflow_v1_schema() -> None:
    manifest_path = Path(deerflow_extension_boost.__file__).parent / "deerflow-extension.json"
    assert manifest_path.is_file()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["id"] == PLUGIN_NAMESPACE
    assert data["category"] == "governance"
    for locale in ("en-US", "zh-CN"):
        loc = data["locales"][locale]
        assert loc["title"].strip()
        assert loc["description"].strip()
        assert isinstance(loc["usage"], list) and len(loc["usage"]) >= 1


def test_install_disabled_and_unsupported_host() -> None:
    reg_disabled = FullHostTestRegistry()
    install(reg_disabled, {"enabled": False})
    assert reg_disabled.plugins == []
    assert reg_disabled.services == []

    reg_old_host = FullHostTestRegistry(support_plugins=False)
    with pytest.raises(RuntimeError, match="registry.plugin"):
        install(reg_old_host, {"enabled": True})


def test_full_host_plugin_lifecycle_and_backend_action_authz(tmp_path: Path) -> None:
    reg = FullHostTestRegistry()
    install(
        reg,
        {
            "enabled": True,
            "storage_path": str(tmp_path / "boost.db"),
            "default_profile": "standard",
            "enforcement": "block",
            "critic_enabled": True,
        },
    )

    assert len(reg.plugins) == 1
    assert len(reg.services) == 1
    assert len(reg.middleware_contributors) == 1
    assert len(reg.task_lifecycles) == 1

    contrib = reg.plugins[0]
    assert contrib.namespace == PLUGIN_NAMESPACE
    assert len(contrib.tools) == 13
    assert len(contrib.backend) == 3

    # Verify middleware placement
    placements = reg.middleware_contributors[0].contribute_middlewares(
        ExtensionData("app"), AgentBuildContext(scope=AgentScope.LEAD)
    )
    assert len(placements) == 1
    assert placements[0].placement == Placement.TOOL_VISIBLE
    assert placements[0].scope == AgentScope.BOTH

    # Start service with a fake host ModelInvoker
    class FakeHostInvoker:
        async def invoke(self, request: ModelInvocationRequest) -> ModelInvocationResult:
            del request
            return ModelInvocationResult(
                content="",
                structured_output={"status": "pass", "summary": "Host critic verified."},
                resolved_model="host-critic-model",
            )

    service = reg.services[0]
    asyncio.run(service.start(ExtensionRuntimeDeps(model_invoker=FakeHostInvoker())))

    tools = {t.name: t for t in contrib.tools}
    actions = {a.name: a for a in contrib.backend}
    principal = ExtensionPrincipal(user_id="alice", is_admin=False)
    tool_ctx = ToolContext(principal=principal, settings={}, thread_id="thr-100")

    async def _run_e2e() -> None:
        r_start = await tools["boost_start"].handler({"goal": "Add rate limiter"}, tool_ctx)
        assert "[OK]" in r_start.content
        assert r_start.artifact["phase"] == "explore"

        await tools["boost_record_explore"].handler({"note": "No per-IP limiter."}, tool_ctx)
        await tools["boost_advance"].handler({}, tool_ctx)
        await tools["boost_record_plan"].handler(
            {"plan_summary": "Add token bucket middleware.", "acceptance_criteria": ["429 on burst"]},
            tool_ctx,
        )
        await tools["boost_advance"].handler({}, tool_ctx)

        r_critic = await tools["boost_run_critic_review"].handler(
            {"perspectives": ["architecture", "security"]}, tool_ctx
        )
        assert "Completed 2 independent critic review" in r_critic.content
        assert r_critic.artifact["ok"] is True

        await tools["boost_advance"].handler({}, tool_ctx)
        await tools["boost_record_execution"].handler({"summary": "Added token bucket."}, tool_ctx)
        await tools["boost_advance"].handler({}, tool_ctx)
        await tools["boost_record_verification"].handler(
            {"kind": "test", "command": "pytest", "status": "passed", "summary": "All green"},
            tool_ctx,
        )
        r_done = await tools["boost_complete"].handler({"final_summary": "Ready."}, tool_ctx)
        assert r_done.artifact["status"] == "completed"

        # Backend action status works; destructive cancel rejects non-session callers (DeerFlow 0.2.7 contract)
        session_ctx = ActionContext(principal=principal, settings={}, interaction="session")
        other_ctx = ActionContext(principal=principal, settings={}, interaction="other")
        st = await actions["status"].handler({"thread_id": "thr-100"}, other_ctx)
        assert st["status"] == "completed"

        with pytest.raises(PermissionError):
            await actions["reset"].handler({"thread_id": "thr-100"}, other_ctx)

        reset_res = await actions["reset"].handler({"thread_id": "thr-100"}, session_ctx)
        assert reset_res["ok"] is True

    asyncio.run(_run_e2e())
    asyncio.run(service.stop())
