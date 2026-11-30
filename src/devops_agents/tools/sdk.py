"""OpenHands tool wrappers. The executors call the same functions the orchestrator uses."""

from __future__ import annotations

import json
import os
from pathlib import Path

from devops_agents.paths import find_repo_root

_registered: set[str] = set()


def make_agent(role: str, prompt: str, mcp_filter: str):
    from pydantic import SecretStr

    from openhands.sdk import LLM, Agent, Tool
    from openhands.sdk.tool import register_tool

    from devops_agents.agents import tool_names
    from devops_agents.tools.sdk_tools import TOOL_CLASSES

    names = tool_names(role)
    for name in names:
        if name not in _registered:
            register_tool(name, TOOL_CLASSES[name])
            _registered.add(name)

    model = os.environ.get("LLM_MODEL")
    api_key = os.environ.get("LLM_API_KEY")
    if not model or not api_key:
        raise RuntimeError("Set LLM_MODEL and LLM_API_KEY")
    llm = LLM(
        usage_id="devops-agents",
        model=model,
        api_key=SecretStr(api_key),
        base_url=os.getenv("LLM_BASE_URL"),
    )
    kwargs: dict = {
        "llm": llm,
        "tools": [Tool(name=name) for name in names],
        "agent_context": _agent_context(prompt),
    }
    mcp = _mcp_config()
    if mcp is not None:
        kwargs["mcp_config"] = mcp
        kwargs["filter_tools_regex"] = mcp_filter
    return Agent(**kwargs)


def start_conversation(agent, workspace: Path):
    from openhands.sdk import Conversation

    conversation = Conversation(agent=agent, workspace=str(workspace))
    _attach_safety(conversation)
    return conversation


def _agent_context(prompt: str):
    try:
        from openhands.sdk.context.agent_context import AgentContext
    except ImportError:
        return None
    return AgentContext(system_message_suffix=prompt)


def _attach_safety(conversation) -> None:
    try:
        from openhands.sdk.security import (
            ConfirmRisky,
            EnsembleSecurityAnalyzer,
            PatternSecurityAnalyzer,
            PolicyRailSecurityAnalyzer,
            SecurityRisk,
        )

        conversation.set_security_analyzer(
            EnsembleSecurityAnalyzer(
                analyzers=[PolicyRailSecurityAnalyzer(), PatternSecurityAnalyzer()]
            )
        )
        conversation.set_confirmation_policy(ConfirmRisky(threshold=SecurityRisk.HIGH))
        return
    except Exception:
        pass
    try:
        from openhands.sdk.security.confirmation_policy import NeverConfirm

        conversation.set_confirmation_policy(NeverConfirm())
    except Exception:
        return


def _mcp_config() -> dict | None:
    path = find_repo_root() / "mcp.read.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
