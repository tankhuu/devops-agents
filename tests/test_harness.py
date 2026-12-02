"""Harness loop: planned ticket -> code -> commit -> gate -> test -> review -> (draft PR with apply).

Real git on a local bare remote. The Cursor agents, the test runner and the publisher are fakes with scripted answers.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from devops_agents import ticket_cmds
from devops_agents.cursor.runner import CursorError
from devops_agents.cursor.worktree import prepare_worktree, remove_worktree
from devops_agents.harness import steps
from devops_agents.harness.critic import gate_problems
from devops_agents.harness.loop import load_run_inputs, run_harness
from devops_agents.harness.steps import HarnessError, SuiteRun, agent_branch, parse_review, publish_pull_request, run_tests
from devops_agents.policy import PolicyViolation
from devops_agents.ticket_models import (
    ExecutionPlan,
    JiraTicket,
    PlanStep,
    RepoTarget,
    ReviewFinding,
    ReviewReport,
    TicketWorkItem,
    new_run_id,
)
from devops_agents.ticket_store import run_dir, save_item, write_artifact
from devops_agents.vcs import git

TICKET = JiraTicket(
    key="ECOPFM-101",
    issue_type="Task",
    summary="Add greeting file",
    description="Create hello.txt in the repository root.",
    status="Ready for Dev",
    updated_at="2026-12-01T00:00:00Z",
)
PLAN = ExecutionPlan(
    ticket_key="ECOPFM-101",
    requires_code_change=True,
    targets=("demo",),
    steps=(PlanStep(description="Create hello.txt", files=("hello.txt",)),),
    acceptance_checks=("hello.txt exists",),
    risk_level="low",
)
BRANCH = "auto/ecopfm-101-add-greeting-file"


def _sh(*argv: str, cwd: Path | None = None) -> None:
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def remote_repo(tmp_path: Path) -> tuple[Path, RepoTarget]:
    bare = tmp_path / "remote"
    _sh("git", "init", "--bare", "-b", "main", str(bare))
    repo = tmp_path / "checkout"
    _sh("git", "clone", str(bare), str(repo))
    _sh("git", "checkout", "-b", "main", cwd=repo)
    (repo / "README").write_text("v1\n", encoding="utf-8")
    git(repo, "add", "--", "README")
    git(repo, "commit", "-m", "init")
    git(repo, "push", "origin", "HEAD:main")
    target = RepoTarget(name="demo", slug=str(bare), local_path=str(repo), test_commands=(("true",),))
    return bare, target


def _remote_branches(bare: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(bare), "for-each-ref", "--format=%(refname)", "refs/heads"],
        capture_output=True, text=True, check=True,
    ).stdout
    return out.split()


def _planned(root: Path) -> TicketWorkItem:
    item = TicketWorkItem(ticket_key=TICKET.key, run_id=new_run_id(), ticket_updated_at=TICKET.updated_at)
    item.transition("planning")
    item.transition("planned")
    save_item(root, item)
    return item


class Coder:
    """Writes a different line on every pass, so each pass produces a real change. Records the prompts."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, prompt: str, worktree: Path) -> str:
        self.prompts.append(prompt)
        (worktree / "hello.txt").write_text(f"hello {len(self.prompts)}\n", encoding="utf-8")
        return "wrote hello.txt"


def scripted_tests(*results: SuiteRun):
    queue = list(results)

    def tester(target: RepoTarget, worktree: Path) -> SuiteRun:
        return queue.pop(0)

    return tester


def clean_review(prompt: str, worktree: Path) -> ReviewReport:
    return ReviewReport(findings=(), summary="looks right")


def blocking_review(prompt: str, worktree: Path) -> ReviewReport:
    finding = ReviewFinding(
        severity="high", blocking=True, file="hello.txt", message="wrong text", line=1, suggested_fix="use hello"
    )
    return ReviewReport(findings=(finding,), summary="")


def always_pass(target: RepoTarget, worktree: Path) -> SuiteRun:
    return SuiteRun(True, "ok")


def must_not_run(*args, **kwargs):
    raise AssertionError("this step must not run")


class Publisher:
    def __init__(self, url: str = "https://github.com/example/demo/pull/1") -> None:
        self.url = url
        self.branches: list[str] = []

    def __call__(self, worktree: Path, target: RepoTarget, branch: str, title: str, body: str) -> str:
        self.branches.append(branch)
        return self.url


def _run(root: Path, item: TicketWorkItem, target: RepoTarget, **kwargs) -> TicketWorkItem:
    options = {
        "apply": False, "fetch": False, "coder": Coder(), "tester": always_pass,
        "reviewer": clean_review, "publisher": must_not_run,
    }  # fmt: skip
    options.update(kwargs)
    return run_harness(root=root, item=item, ticket=TICKET, plan=PLAN, target=target, **options)


def test_failing_tests_go_back_to_coding_with_the_output_and_dry_run_pushes_nothing(tmp_path, remote_repo):
    bare, target = remote_repo
    root = tmp_path / "root"
    coder = Coder()
    tester = scripted_tests(SuiteRun(False, "AssertionError: hello.txt missing"), SuiteRun(True, "ok"))

    item = _run(root, _planned(root), target, coder=coder, tester=tester)

    assert item.state == "reviewing" and item.dry_run and item.iteration == 2
    assert len(coder.prompts) == 2
    assert "AssertionError: hello.txt missing" in coder.prompts[1]
    assert "AssertionError" not in coder.prompts[0]
    assert _remote_branches(bare) == ["refs/heads/main"]
    assert (run_dir(root, TICKET.key, item.run_id) / "dry-run.txt").is_file()
    assert not (root / ".worktrees" / TICKET.key / "demo").exists()


def test_review_that_keeps_blocking_escalates_after_max_passes_and_opens_no_pr(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"
    coder = Coder()
    publisher = Publisher()

    item = _run(root, _planned(root), target, coder=coder, reviewer=blocking_review, apply=True, publisher=publisher)

    assert item.state == "escalated"
    assert len(coder.prompts) == 3
    assert "wrong text" in coder.prompts[1]
    assert publisher.branches == []
    assert item.pr_urls == []
    error = (run_dir(root, TICKET.key, item.run_id) / "error.txt").read_text(encoding="utf-8")
    assert "the limit is 3" in error


def test_clean_pass_with_apply_opens_one_pr_for_the_agent_branch(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"
    publisher = Publisher()

    item = _run(root, _planned(root), target, tester=always_pass, reviewer=clean_review, apply=True, publisher=publisher)

    assert item.state == "pr_opened"
    assert item.dry_run is False
    assert item.pr_urls == ["https://github.com/example/demo/pull/1"]
    assert publisher.branches == [BRANCH] == [agent_branch(TICKET.key, TICKET.summary)]
    assert item.head_sha


def test_a_pass_that_changes_no_files_escalates_before_tests_run(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"

    item = _run(root, _planned(root), target, coder=lambda prompt, worktree: "nothing to do", tester=must_not_run)

    assert item.state == "escalated"
    error = (run_dir(root, TICKET.key, item.run_id) / "error.txt").read_text(encoding="utf-8")
    assert "changed no files" in error


def test_cursor_failure_while_coding_escalates_instead_of_crashing(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"

    def coder(prompt: str, worktree: Path) -> str:
        raise CursorError("cursor agent timed out after 900s")

    item = _run(root, _planned(root), target, coder=coder, tester=must_not_run)

    assert item.state == "escalated"
    error = (run_dir(root, TICKET.key, item.run_id) / "error.txt").read_text(encoding="utf-8")
    assert error.startswith("CursorError:")


def test_added_secret_escalates_before_tests_run(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"
    fake_token = "ghp_" + "A" * 36  # built at runtime so this file itself holds no token

    def coder(prompt: str, worktree: Path) -> str:
        (worktree / "hello.txt").write_text(f"token = {fake_token}\n", encoding="utf-8")
        return "wrote it"

    item = _run(root, _planned(root), target, coder=coder, tester=must_not_run)

    assert item.state == "escalated"
    error = (run_dir(root, TICKET.key, item.run_id) / "error.txt").read_text(encoding="utf-8")
    assert "looks like a secret" in error


def test_plan_only_ticket_runs_nothing_and_stays_planned(tmp_path):
    root = tmp_path / "root"
    plan = ExecutionPlan(
        ticket_key=TICKET.key, requires_code_change=False, targets=(), steps=(PlanStep(description="explain"),),
        risk_level="low",
    )  # fmt: skip
    target = RepoTarget(name="demo", slug="x/y", local_path=str(tmp_path / "missing"), test_commands=(("true",),))
    coder = Coder()

    item = run_harness(
        root=root, item=_planned(root), ticket=TICKET, plan=plan, target=target, apply=True, coder=coder,
    )  # fmt: skip

    assert item.state == "planned"
    assert coder.prompts == []


def test_gate_refuses_base_branch_and_empty_diff_but_allows_removed_secrets():
    problems = gate_problems(branch="main", diff="")
    assert any("no changes" in problem for problem in problems)
    assert any("auto" in problem or "agent" in problem for problem in problems)
    removed_secret = "--- a/x\n+++ b/x\n-token = ghp_" + "B" * 36 + "\n+ok = 1\n"
    assert gate_problems(branch=BRANCH, diff=removed_secret) == []


def test_worktree_with_leftover_files_is_removed_and_recreated(tmp_path, remote_repo):
    _, target = remote_repo
    root = tmp_path / "root"
    path = prepare_worktree(root, target, TICKET.key, fetch=False)
    (path / "left-behind.tmp").write_text("agent leftovers", encoding="utf-8")  # untracked: git refuses to remove it

    remove_worktree(target, path)

    assert not path.exists()
    assert prepare_worktree(root, target, TICKET.key, fetch=False).is_dir()


def test_coding_agent_runs_with_the_sandbox_on(tmp_path):
    from devops_agents.cursor.runner import run_coding_agent

    seen: list[list[str]] = []

    def runner(argv, timeout, env):
        seen.append(argv)
        return 0, '{"type": "result", "is_error": false, "result": "done"}', ""

    assert run_coding_agent("write hello", tmp_path, binary="/bin/agent", runner=runner) == "done"
    argv = seen[0]
    assert "--force" in argv and argv[argv.index("--sandbox") + 1] == "enabled"
    assert "--mode" not in argv and argv[-1] == "write hello"


def test_gate_ignores_prose_about_secrets_but_catches_real_values():
    prose = (
        "--- a/r.md\n+++ b/r.md\n"
        "+- Secret: [Add or change a secret](../README.md#add-or-change-a-secret).\n"
        "+- A check reports a possible secret: do not bypass it.\n"
    )
    assert gate_problems(branch=BRANCH, diff=prose) == []
    assert gate_problems(branch=BRANCH, diff='--- a/x\n+++ b/x\n+password: hunter2hunter2\n')
    assert gate_problems(branch=BRANCH, diff='--- a/x\n+++ b/x\n+client_secret = "abcd1234efgh5678"\n')


def test_gate_does_not_join_added_lines_into_a_false_secret():
    # A README line ending in "secret:" followed by a command on the next line is prose, not a credential.
    prose = "--- a/r.md\n+++ b/r.md\n+Create the secret:\n+    kubectl get pods\n"
    assert gate_problems(branch=BRANCH, diff=prose) == []
    pem = "--- a/k\n+++ b/k\n+-----BEGIN RSA PRIVATE KEY-----\n"
    assert any("secret" in problem for problem in gate_problems(branch=BRANCH, diff=pem))


def test_publish_refuses_any_branch_that_is_not_an_agent_branch(tmp_path, remote_repo):
    _, target = remote_repo
    with pytest.raises(PolicyViolation):
        publish_pull_request(Path(target.local_path), target, "main", "title", "body")


def test_publish_pushes_only_the_agent_branch_and_opens_a_draft_pr(tmp_path, remote_repo, monkeypatch):
    bare, target = remote_repo
    worktree = prepare_worktree(tmp_path / "root", target, TICKET.key, fetch=False)
    git(worktree, "switch", "-C", BRANCH)
    (worktree / "hello.txt").write_text("hi\n", encoding="utf-8")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-m", "add hello")
    real_run = subprocess.run
    gh_calls: list[list[str]] = []

    def fake_run(argv, *args, **kwargs):
        if argv[0] == "gh":  # no network in tests: only the PR call is faked
            gh_calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "https://github.com/example/demo/pull/9\n", "")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(steps.subprocess, "run", fake_run)

    url = publish_pull_request(worktree, target, BRANCH, "ECOPFM-101: Add greeting file", "body")

    assert url == "https://github.com/example/demo/pull/9"
    assert sorted(_remote_branches(bare)) == sorted([f"refs/heads/{BRANCH}", "refs/heads/main"])
    assert len(gh_calls) == 1
    call = gh_calls[0]
    assert call[:3] == ["gh", "pr", "create"] and "--draft" in call
    assert call[call.index("--base") + 1] == "main" and call[call.index("--head") + 1] == BRANCH
    assert "merge" not in call


def test_agent_branch_is_policy_valid_for_non_ascii_summary():
    branch = agent_branch("ECOPFM-6204", "Cập nhật Trivy SARIF đầu ra!")
    assert branch.startswith("auto/ecopfm-6204-")
    assert " " not in branch and branch == branch.lower()


def test_review_parser_fails_closed():
    with pytest.raises(HarnessError, match="JSON object"):
        parse_review('{"summary": "no findings key"}')
    with pytest.raises(HarnessError, match="blocking"):
        parse_review('{"findings": [{"blocking": "no", "message": "x"}]}')
    assert parse_review('{"findings": [{"blocking": false, "message": "nit"}]}').passed is True
    assert parse_review('{"findings": [{"blocking": true, "message": "bug"}]}').passed is False


def test_tests_must_be_configured_and_failures_are_reported(tmp_path):
    empty = RepoTarget(name="demo", slug="x/y", local_path=str(tmp_path), test_commands=())
    with pytest.raises(HarnessError, match="no test_commands"):
        run_tests(empty, tmp_path)

    failing = RepoTarget(
        name="demo", slug="x/y", local_path=str(tmp_path), test_commands=((sys.executable, "-c", "import sys; sys.exit(3)"),)
    )
    result = run_tests(failing, tmp_path)
    assert result.passed is False and "exit 3" in result.output

    passing = RepoTarget(
        name="demo", slug="x/y", local_path=str(tmp_path), test_commands=((sys.executable, "-c", "print('fine')"),)
    )
    result = run_tests(passing, tmp_path)
    assert result.passed is True and "fine" in result.output


def test_run_inputs_round_trip_from_the_planning_artifacts(tmp_path):
    root = tmp_path / "root"
    item = _planned(root)
    ticket_json = json.dumps(asdict(TICKET), indent=2)
    write_artifact(root, TICKET.key, item.run_id, "ticket.json", ticket_json)
    write_artifact(root, TICKET.key, item.run_id, "plan.json", json.dumps(PLAN.to_dict(), indent=2))

    ticket, plan = load_run_inputs(root, item, {"demo"})

    assert ticket == TICKET
    assert plan == PLAN


def test_tickets_run_refuses_a_ticket_that_is_not_planned(tmp_path, capsys):
    root = tmp_path / "root"
    (root / "config").mkdir(parents=True)
    (root / "config" / "jira.yaml").write_text("project: ECOPFM\nissue_types: [Story, Task]\n", encoding="utf-8")
    args = argparse.Namespace(tickets_command="run", key="ECOPFM-101", repo=None, apply=False, no_fetch=True)

    assert ticket_cmds.run(root, args) == 2
    assert "has no plan" in capsys.readouterr().err
