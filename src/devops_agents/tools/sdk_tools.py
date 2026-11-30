"""OpenHands tool definitions. sdk.py registers these classes by name."""

from __future__ import annotations

import os
import subprocess

from openhands.sdk import Action, Observation, ToolDefinition
from openhands.sdk.tool import ToolExecutor
from pydantic import Field

from devops_agents.tools.k8s_read import build_argv


class K8sAction(Action):
    verb: str = Field(description="get, describe, or logs")
    resource: str = Field(description="Resource type, for example pods")
    name: str | None = Field(default=None, description="Resource name")
    namespace: str = Field(default="backbase")
    tail: int = Field(default=100)


class WikiAction(Action):
    page: str = Field(description="Path relative to wiki/, such as index.md")


class GitopsAction(Action):
    title: str
    body: str
    branch: str
    path: str = Field(description="Repo-relative file to write")
    content: str
    wiki_page: str


class IssueAction(Action):
    title: str
    body: str


class WikiPrAction(Action):
    incident_id: str
    resolution: str
    symptom_id: str


class K8sExecutor(ToolExecutor):
    def __call__(self, action: K8sAction, conversation=None) -> Observation:
        from devops_agents.k8s import kubeconfig_path
        from devops_agents.paths import find_repo_root
        from devops_agents.runtime import get_runtime

        argv = build_argv(
            verb=action.verb,
            kind=action.resource,
            name=action.name,
            namespace=action.namespace,
            tail=action.tail,
        )
        runtime = get_runtime(os.environ.get("DEVOPS_AGENTS_RUNTIME", "rndclo-dev"), find_repo_root())
        config = kubeconfig_path(runtime)
        if not config.is_file():
            return Observation.from_text("skipped: kubeconfig missing\n" + " ".join(argv))
        try:
            completed = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
                env={**os.environ, "KUBECONFIG": str(config)},
            )
        except subprocess.TimeoutExpired:
            return Observation.from_text("skipped: kubectl timed out\n" + " ".join(argv))
        return Observation.from_text(completed.stdout or completed.stderr)


class WikiExecutor(ToolExecutor):
    def __call__(self, action: WikiAction, conversation=None) -> Observation:
        from devops_agents.paths import find_repo_root
        from devops_agents.tools.wiki_read import read_page

        return Observation.from_text(read_page(find_repo_root() / "wiki", action.page))


class GitopsExecutor(ToolExecutor):
    def __call__(self, action: GitopsAction, conversation=None) -> Observation:
        from devops_agents.models import FileChange
        from devops_agents.orchestrator import _gitops_dir
        from devops_agents.paths import find_repo_root
        from devops_agents.runtime import get_runtime
        from devops_agents.tools.gitops_pr import open_pull_request

        root = find_repo_root()
        runtime = get_runtime(os.environ.get("DEVOPS_AGENTS_RUNTIME", "rndclo-dev"), root)
        apply = os.environ.get("DEVOPS_AGENTS_APPLY") == "1"
        pr = open_pull_request(
            repo_dir=_gitops_dir(root, runtime),
            runtime=runtime,
            title=action.title,
            body=action.body,
            branch=action.branch,
            changes=[FileChange(path=action.path, content=action.content)],
            wiki_page=action.wiki_page,
            push=apply,
            dry_run=not apply,
        )
        return Observation.from_text(pr.url or pr.body)


class IssueExecutor(ToolExecutor):
    def __call__(self, action: IssueAction, conversation=None) -> Observation:
        from devops_agents.paths import find_repo_root
        from devops_agents.runtime import get_runtime
        from devops_agents.tools.github_issue import open_issue

        root = find_repo_root()
        runtime = get_runtime(os.environ.get("DEVOPS_AGENTS_RUNTIME", "rndclo-dev"), root)
        apply = os.environ.get("DEVOPS_AGENTS_APPLY") == "1"
        issue = open_issue(repo=runtime.issue_repo, title=action.title, body=action.body, dry_run=not apply)
        return Observation.from_text(issue.url or issue.body)


class WikiPrExecutor(ToolExecutor):
    def __call__(self, action: WikiPrAction, conversation=None) -> Observation:
        from datetime import date

        from devops_agents.curator import propose_wiki_update
        from devops_agents.orchestrator import mark_resolved
        from devops_agents.paths import find_repo_root
        from devops_agents.store import load_incident, save_incident

        root = find_repo_root()
        incident = load_incident(root, action.incident_id)
        if incident.state != "resolved":
            mark_resolved(incident)
        apply = os.environ.get("DEVOPS_AGENTS_APPLY") == "1"
        proposal = propose_wiki_update(
            repo_root=root,
            incident=incident,
            resolution=action.resolution,
            symptom_id=action.symptom_id,
            day=date.today(),
            push=apply,
            dry_run=not apply,
        )
        if apply:
            incident.wiki_pr_url = proposal.pr_url
            incident.transition("wiki_proposed")
            save_incident(root, incident)
        return Observation.from_text(proposal.pr_url or proposal.runbook_path)


class K8sReadTool(ToolDefinition):
    @classmethod
    def create(cls, conv_state=None, **params):
        return [
            cls(
                description="Read Kubernetes with get, describe, or logs.",
                action_type=K8sAction,
                observation_type=Observation,
                executor=K8sExecutor(),
            )
        ]


class WikiReadTool(ToolDefinition):
    @classmethod
    def create(cls, conv_state=None, **params):
        return [
            cls(
                description="Read one wiki page. Start from index.md.",
                action_type=WikiAction,
                observation_type=Observation,
                executor=WikiExecutor(),
            )
        ]


class GitopsPrTool(ToolDefinition):
    @classmethod
    def create(cls, conv_state=None, **params):
        return [
            cls(
                description="Open a GitOps pull request. Merging is not available.",
                action_type=GitopsAction,
                observation_type=Observation,
                executor=GitopsExecutor(),
            )
        ]


class GithubIssueTool(ToolDefinition):
    @classmethod
    def create(cls, conv_state=None, **params):
        return [
            cls(
                description="Open a GitHub issue when there is no safe diff.",
                action_type=IssueAction,
                observation_type=Observation,
                executor=IssueExecutor(),
            )
        ]


class WikiPrTool(ToolDefinition):
    @classmethod
    def create(cls, conv_state=None, **params):
        return [
            cls(
                description="Propose a wiki pull request. Do not edit an existing source.",
                action_type=WikiPrAction,
                observation_type=Observation,
                executor=WikiPrExecutor(),
            )
        ]


TOOL_CLASSES = {
    "k8s_read": K8sReadTool,
    "wiki_read": WikiReadTool,
    "gitops_pr": GitopsPrTool,
    "github_issue": GithubIssueTool,
    "wiki_pr": WikiPrTool,
}


def tools_for(names: tuple[str, ...]) -> list[ToolDefinition]:
    created: list[ToolDefinition] = []
    for name in names:
        created.extend(TOOL_CLASSES[name].create(None))
    return created
