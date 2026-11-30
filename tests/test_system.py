"""Behaviour tests for the checklist, policy, pull requests, and wiki curator."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from devops_agents.agents import ROLE_TOOLS
from devops_agents.checklist import (
    ClusterSnapshot,
    Deployment,
    Pod,
    parse_pod_list,
    run_checklist,
)
from devops_agents.cli import main
from devops_agents.curator import ImmutableSourceError, propose_wiki_update
from devops_agents.lint_wiki import lint_wiki
from devops_agents.models import Decision, FileChange, Finding, Incident
from devops_agents.orchestrator import handle_finding, observe
from devops_agents.policy import PolicyViolation, assert_command_allowed
from devops_agents.runtime import enabled_runtimes, get_runtime, load_runtimes
from devops_agents.tools.gitops_pr import open_pull_request
from devops_agents.tools.k8s_read import build_argv
from devops_agents.vcs import git

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 11, 26)
GITOPS_ORIGIN = "https://github.com/baas-devops-rndclo/rndclo-applications-live.git"


def test_loader_skips_disabled_and_template():
    enabled = [runtime.id for runtime in enabled_runtimes(ROOT)]
    assert enabled == ["rndclo-dev"]
    loaded = {runtime.id for runtime in load_runtimes(ROOT)}
    assert "installation-env" not in loaded
    assert "rndce-dev" in loaded
    assert get_runtime("rndce-dev", ROOT).enabled is False


@pytest.mark.parametrize(
    "command",
    [
        "kubectl apply -f x.yaml",
        "kubectl delete pod x",
        "kubectl patch deploy x",
        "az group delete -n rg",
        "az aks update -n c -g rg",
        "helm upgrade app .",
        "gh pr merge 1",
        "kubectl get pods | sh",
    ],
)
def test_policy_blocks_writes(command: str):
    with pytest.raises(PolicyViolation):
        assert_command_allowed(command)


@pytest.mark.parametrize(
    "command",
    [
        "kubectl get pods -n backbase",
        "kubectl describe pod edge -n backbase",
        "kubectl logs edge -n backbase --tail=100",
        "az aks show -n c -g rg",
        "az resource list",
        "gh pr create --repo org/repo --title t",
        "gh pr checks 1",
    ],
)
def test_policy_allows_reads(command: str):
    assert_command_allowed(command)


def test_k8s_tool_rejects_apply():
    with pytest.raises(PolicyViolation):
        build_argv(verb="apply", kind="pods", name=None, namespace="backbase")


def test_role_tools_are_narrow():
    assert ROLE_TOOLS["remediate"] == ("wiki_read", "gitops_pr")
    assert "k8s_read" in ROLE_TOOLS["investigate"]
    assert "github_issue" in ROLE_TOOLS["investigate"]
    assert ROLE_TOOLS["curate"] == ("wiki_read", "wiki_pr")


def test_openhands_tools_reject_kubectl_apply():
    from devops_agents.tools.sdk_tools import K8sAction, tools_for

    tools = tools_for(("k8s_read", "wiki_read", "gitops_pr"))
    assert [tool.name for tool in tools] == ["k8s_read", "wiki_read", "gitops_pr"]
    with pytest.raises(PolicyViolation):
        tools[0].executor(K8sAction(verb="apply", resource="pods"))


def test_crashloop_fixture_matches_sample_and_clean_day_opens_nothing(tmp_path: Path):
    repo = _wiki_copy(tmp_path)
    runtime = get_runtime("rndclo-dev", ROOT)
    crash = ClusterSnapshot(
        pods=[Pod(name="edge-0", ready=False, phase="Running", waiting_reason="CrashLoopBackOff", restarts=7)],
        deployments=[Deployment(name="edge", replicas=1, ready=1, progressing=True)],
        events=[],
        alerts=[],
    )
    report = run_checklist(runtime, crash)
    assert [finding.symptom_id for finding in report.findings] == ["CrashLoopBackOff"]
    calls: list[list[str]] = []
    observation = observe(
        repo_root=repo,
        runtime=runtime,
        snapshot=crash,
        day=DAY,
        gh=_recorder(calls),
        dry_run=False,
        push=False,
    )
    assert observation.incidents[0].state == "matched"
    assert observation.incidents[0].runbook_id == "sample-crashloop"
    assert observation.incidents[0].pr_url is None
    assert calls == []
    assert (repo / "sources" / "health" / "2026-11-26-rndclo-dev.md").is_file()

    clean = ClusterSnapshot(
        pods=[Pod(name="edge-0", ready=True, phase="Running", restarts=0)],
        deployments=[Deployment(name="edge", replicas=1, ready=1, progressing=True)],
        events=[],
        alerts=[],
    )
    quiet = observe(repo_root=repo, runtime=runtime, snapshot=clean, day=DAY, gh=_recorder(calls), dry_run=False)
    assert quiet.incidents == []
    assert calls == []


def test_pod_parser_reads_waiting_reason():
    pods = parse_pod_list(
        {
            "items": [
                {
                    "metadata": {"name": "edge-0"},
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [
                            {
                                "ready": False,
                                "restartCount": 4,
                                "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                                "lastState": {},
                            }
                        ],
                    },
                }
            ]
        }
    )
    assert pods[0].waiting_reason == "CrashLoopBackOff"
    assert pods[0].ready is False


def test_remediate_opens_pr_and_does_not_merge(tmp_path: Path):
    repo = tmp_path / "repo"
    gitops = _git_repo(tmp_path / "gitops", GITOPS_ORIGIN)
    (gitops / "apps" / "edge").mkdir(parents=True)
    (gitops / "apps" / "edge" / "values.yaml").write_text("replicaCount: 1\n", encoding="utf-8")
    git(gitops, "add", "--", "apps/edge/values.yaml")
    git(gitops, "commit", "-m", "init values")
    main_sha = git(gitops, "rev-parse", "HEAD").stdout.strip()
    _write_active_runbook(repo)
    runtime = replace(get_runtime("rndclo-dev", ROOT), reviewers=("alice",))
    (repo / ".gitops").mkdir(parents=True)
    shutil.copytree(gitops, repo / ".gitops" / runtime.id)
    calls: list[list[str]] = []
    finding = Finding(
        runtime=runtime.id,
        symptom_id="CrashLoopBackOff",
        severity="critical",
        evidence="edge-0 CrashLoopBackOff",
        resource="edge-0",
    )
    incident = handle_finding(
        repo_root=repo,
        runtime=runtime,
        finding=finding,
        day=DAY,
        gh=_recorder(calls),
        push=False,
        dry_run=False,
    )
    assert incident.state == "awaiting_human"
    assert incident.pr_url.endswith("/pull/7")
    assert "Wiki: wiki/runbooks/active-crashloop.md" in _body_from_calls(calls)
    flat = [" ".join(argv) for argv in calls]
    assert any(item.startswith("pr create") for item in flat)
    assert any("--reviewer alice" in item for item in flat)
    assert any(item.startswith("pr checks") for item in flat)
    assert all("merge" not in argv for argv in calls)
    work = repo / ".gitops" / runtime.id
    assert (work / "apps" / "edge" / "values.yaml").read_text(encoding="utf-8") == "replicaCount: 1\n"
    assert git(work, "rev-parse", "main").stdout.strip() == main_sha
    branch = f"devops-agents/{incident.id}"
    assert "replicaCount: 2" in git(work, "show", f"{branch}:apps/edge/values.yaml").stdout


def test_wrong_gitops_origin_is_rejected(tmp_path: Path):
    repo = _git_repo(tmp_path / "other", "https://github.com/example/not-the-runtime.git")
    (repo / "apps").mkdir()
    (repo / "apps" / "values.yaml").write_text("a: 1\n", encoding="utf-8")
    git(repo, "add", "--", "apps/values.yaml")
    git(repo, "commit", "-m", "init")
    runtime = get_runtime("rndclo-dev", ROOT)
    with pytest.raises(PolicyViolation):
        open_pull_request(
            repo_dir=repo,
            runtime=runtime,
            title="nope",
            body="nope",
            branch="devops-agents/test",
            changes=[FileChange(path="apps/values.yaml", content="a: 2\n")],
            wiki_page="wiki/index.md",
            gh=_recorder([]),
            push=False,
            dry_run=False,
        )


def test_investigate_without_diff_opens_issue_not_pr(tmp_path: Path):
    repo = _wiki_copy(tmp_path)
    runtime = get_runtime("rndclo-dev", ROOT)
    calls: list[list[str]] = []
    finding = Finding(runtime=runtime.id, symptom_id="UnknownSignal", severity="warning", evidence="something new")
    incident = handle_finding(
        repo_root=repo,
        runtime=runtime,
        finding=finding,
        day=DAY,
        gh=_recorder(calls),
        dry_run=False,
    )
    assert incident.state == "issue_opened"
    assert incident.issue_url.endswith("/issues/3")
    assert incident.pr_url is None
    assert calls[0][:2] == ["issue", "create"]
    assert all(argv[:2] != ["pr", "create"] for argv in calls)
    assert all("merge" not in argv for argv in calls)


def test_investigate_with_safe_diff_opens_pr(tmp_path: Path):
    repo = _wiki_copy(tmp_path)
    gitops = _git_repo(tmp_path / "gitops", GITOPS_ORIGIN)
    (gitops / "apps").mkdir()
    (gitops / "apps" / "values.yaml").write_text("memory: 256Mi\n", encoding="utf-8")
    git(gitops, "add", "--", "apps/values.yaml")
    git(gitops, "commit", "-m", "init")
    (repo / ".gitops").mkdir()
    shutil.copytree(gitops, repo / ".gitops" / "rndclo-dev")
    runtime = get_runtime("rndclo-dev", ROOT)
    calls: list[list[str]] = []

    def decider(finding: Finding) -> Decision:
        return Decision(
            summary="raise memory",
            changes=(FileChange(path="apps/values.yaml", content="memory: 512Mi\n"),),
            safe=True,
        )

    finding = Finding(runtime=runtime.id, symptom_id="UnknownSignal", severity="critical", evidence="oom-like")
    incident = handle_finding(
        repo_root=repo,
        runtime=runtime,
        finding=finding,
        day=DAY,
        gh=_recorder(calls),
        push=False,
        dry_run=False,
        decider=decider,
    )
    assert incident.state == "awaiting_human"
    assert incident.pr_url.endswith("/pull/7")
    assert "Wiki: wiki/index.md" in _body_from_calls(calls)
    assert all("merge" not in argv for argv in calls)
    assert all(argv[:2] != ["issue", "create"] for argv in calls)


def test_curator_pr_is_immutable_and_lints(tmp_path: Path):
    repo = _git_repo(tmp_path / "wiki", "https://github.com/example/devops-agents.git")
    (repo / "wiki").mkdir()
    (repo / "wiki" / "index.md").write_text(
        "# Index\n\n## Symptoms\n\n## Runbooks\n\n## Playbooks\n\n## Services\n",
        encoding="utf-8",
    )
    (repo / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
    git(repo, "add", "--", "wiki/index.md", "wiki/log.md")
    git(repo, "commit", "-m", "init wiki")
    main_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    incident = Incident(
        id="inc-20261126-rndclo-dev-CrashLoopBackOff-aaaa1111",
        runtime="rndclo-dev",
        state="resolved",
        findings=[
            Finding(
                runtime="rndclo-dev",
                symptom_id="CrashLoopBackOff",
                severity="critical",
                evidence="edge-0 crashed",
            )
        ],
    )
    calls: list[list[str]] = []
    proposal = propose_wiki_update(
        repo_root=repo,
        incident=incident,
        resolution="Increased memory in the GitOps values file.",
        symptom_id="CrashLoopBackOff",
        day=DAY,
        gh=_recorder(calls),
        push=False,
    )
    assert proposal.pr_url.endswith("/pull/7")
    assert git(repo, "rev-parse", "main").stdout.strip() == main_sha
    git(repo, "checkout", proposal.branch)
    assert (repo / proposal.source_path).is_file()
    assert (repo / proposal.runbook_path).is_file()
    index = (repo / "wiki" / "index.md").read_text(encoding="utf-8")
    log = (repo / "wiki" / "log.md").read_text(encoding="utf-8")
    assert "runbooks/crashloopbackoff-rndclo-dev.md" in index
    assert "inc-20261126" in log
    assert lint_wiki(repo) == []
    git(repo, "checkout", "main")
    with pytest.raises(ImmutableSourceError):
        propose_wiki_update(
            repo_root=repo,
            incident=incident,
            resolution="edit the source",
            symptom_id="CrashLoopBackOff",
            day=DAY,
            gh=_recorder(calls),
            push=False,
        )
    assert all("merge" not in argv for argv in calls)


def test_lint_flags_runbook_without_symptom_ids(tmp_path: Path):
    wiki = tmp_path / "wiki"
    (wiki / "runbooks").mkdir(parents=True)
    (wiki / "index.md").write_text("# Index\n\nrunbooks/bare.md\n", encoding="utf-8")
    (wiki / "log.md").write_text("# Log\n", encoding="utf-8")
    (wiki / "runbooks" / "bare.md").write_text("---\nid: bare\nstatus: draft\n---\n\n# Bare\n", encoding="utf-8")
    errors = lint_wiki(tmp_path)
    assert any("symptom_ids" in error for error in errors)
    assert any("claim without source" in error for error in errors)


def test_shipped_wiki_lints():
    assert lint_wiki(ROOT) == []


def test_cli_lists_only_enabled_runtime(capsys: pytest.CaptureFixture[str]):
    assert main(["--root", str(ROOT), "runtimes"]) == 0
    assert capsys.readouterr().out.strip() == "rndclo-dev"


def test_disabled_runtime_does_not_run():
    runtime = get_runtime("rndce-dev", ROOT)
    with pytest.raises(ValueError):
        observe(
            repo_root=ROOT,
            runtime=runtime,
            snapshot=ClusterSnapshot(pods=[], deployments=[], events=[], alerts=[]),
            day=DAY,
        )


def _wiki_copy(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "wiki", repo / "wiki")
    return repo


def _write_active_runbook(repo: Path) -> None:
    path = repo / "wiki" / "runbooks"
    path.mkdir(parents=True)
    (path / "active-crashloop.md").write_text(
        "---\n"
        "id: active-crashloop\n"
        "symptom_ids:\n"
        "  - CrashLoopBackOff\n"
        "runtimes:\n"
        "  - rndclo-dev\n"
        "risk: pr\n"
        "status: active\n"
        "sources:\n"
        "  - sources/incidents/example.md\n"
        "gitops:\n"
        "  - path: apps/edge/values.yaml\n"
        "    content: |\n"
        "      replicaCount: 2\n"
        "---\n\n"
        "# Active\n",
        encoding="utf-8",
    )
    (repo / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
    (repo / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
    source = repo / "sources" / "incidents"
    source.mkdir(parents=True)
    (source / "example.md").write_text("example\n", encoding="utf-8")


def _git_repo(path: Path, origin: str) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True, capture_output=True)
    (path / "README").write_text("repo\n", encoding="utf-8")
    git(path, "add", "--", "README")
    git(path, "commit", "-m", "init")
    return path


def _recorder(calls: list[list[str]]):
    def gh(argv: list[str]) -> tuple[int, str, str]:
        calls.append(argv)
        if argv[:2] == ["pr", "create"]:
            return 0, "https://github.com/baas-devops-rndclo/rndclo-applications-live/pull/7\n", ""
        if argv[:2] == ["pr", "checks"]:
            return 0, "CI pending\n", ""
        if argv[:2] == ["issue", "create"]:
            return 0, "https://github.com/baas-devops-rndclo/rndclo-applications-live/issues/3\n", ""
        return 1, "", "unexpected gh command"

    return gh


def _body_from_calls(calls: list[list[str]]) -> str:
    for argv in calls:
        if "--body" in argv:
            return argv[argv.index("--body") + 1]
    return ""
