"""Role prompts and the OpenHands agent factory. Side effects stay in the orchestrator."""

from __future__ import annotations

ROLE_TOOLS = {
    "remediate": ("wiki_read", "gitops_pr"),
    "investigate": ("k8s_read", "wiki_read", "gitops_pr", "github_issue"),
    "curate": ("wiki_read", "wiki_pr"),
}

PROMPTS = {
    "remediate": (
        "You remediate a known runbook. Read the wiki page, then open one GitOps pull request "
        "that follows the runbook. Never merge, never kubectl apply, never change Azure."
    ),
    "investigate": (
        "No runbook matched. Read cluster state and the wiki index. "
        "Open a GitOps pull request only when you have a safe diff. "
        "Otherwise open a GitHub issue and stop. Never merge."
    ),
    "curate": (
        "The incident is resolved. Propose a wiki pull request with a new immutable source, "
        "a draft runbook, and updates to index.md and log.md. Do not edit an existing source."
    ),
}

# Drop MCP tools whose names look like writes. Local tools are already narrow.
READONLY_MCP_FILTER = r"^(?!.*(create|update|delete|patch|write|apply|merge)).*$"


def tool_names(role: str) -> tuple[str, ...]:
    try:
        return ROLE_TOOLS[role]
    except KeyError as exc:
        raise KeyError(f"unknown role: {role}") from exc


def build_agent(role: str):
    """Construct an OpenHands agent. Requires LLM_MODEL and LLM_API_KEY."""
    from devops_agents.tools.sdk import make_agent

    return make_agent(role, PROMPTS[role], READONLY_MCP_FILTER)
