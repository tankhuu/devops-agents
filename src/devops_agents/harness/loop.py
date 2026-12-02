"""Run one planned ticket: code, commit, gate, test, review. A draft PR is opened only with apply=True.

The orchestrator moves every state. Agent output is only text, and each pass is checked before the next one starts.
A pass that fails tests or review goes back to coding with the failure as feedback, until max_iterations is used up.
"""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

from devops_agents.cursor.runner import CursorError, run_agent, run_coding_agent
from devops_agents.cursor.worktree import prepare_worktree, remove_worktree
from devops_agents.harness.critic import gate_problems
from devops_agents.harness.steps import (
    HarnessError,
    SuiteRun,
    agent_branch,
    branch_diff,
    build_coding_prompt,
    build_review_prompt,
    commit_all,
    parse_review,
    publish_pull_request,
    run_tests,
)
from devops_agents.planning import parse_plan
from devops_agents.policy import PolicyViolation
from devops_agents.redact import redact
from devops_agents.ticket_models import ExecutionPlan, JiraTicket, RepoTarget, ReviewReport, TicketWorkItem
from devops_agents.ticket_store import run_dir, save_item, write_artifact
from devops_agents.vcs import CommandError, git

CODING_STATES = ("coding", "testing", "reviewing")
FAILURES = (CursorError, CommandError, PolicyViolation, HarnessError)

Coder = Callable[[str, Path], str]
Tester = Callable[[RepoTarget, Path], SuiteRun]
Reviewer = Callable[[str, Path], ReviewReport]
Publisher = Callable[[Path, RepoTarget, str, str, str], str]


def review_with_cursor(prompt: str, worktree: Path) -> ReviewReport:
    """A read-only (`ask`) Cursor pass that answers with the review JSON."""
    return parse_review(run_agent(prompt, worktree, mode="ask", timeout=300))


def load_run_inputs(root: Path, item: TicketWorkItem, known_repos: set[str]) -> tuple[JiraTicket, ExecutionPlan]:
    folder = run_dir(root, item.ticket_key, item.run_id)
    raw = json.loads((folder / "ticket.json").read_text(encoding="utf-8"))
    for name in ("labels", "components", "remote_links"):
        raw[name] = tuple(raw.get(name, ()))
    ticket = JiraTicket(**raw)
    plan = parse_plan((folder / "plan.json").read_text(encoding="utf-8"), item.ticket_key, known_repos)
    return ticket, plan


def run_harness(
    *,
    root: Path,
    item: TicketWorkItem,
    ticket: JiraTicket,
    plan: ExecutionPlan,
    target: RepoTarget,
    apply: bool,
    fetch: bool = True,
    coder: Coder = run_coding_agent,
    tester: Tester = run_tests,
    reviewer: Reviewer = review_with_cursor,
    publisher: Publisher = publish_pull_request,
) -> TicketWorkItem:
    """Return the item after this run. Without apply the run stops at reviewing and pushes or opens nothing."""
    if item.state != "planned":
        raise HarnessError(f"{item.ticket_key} is {item.state}; only a planned ticket can run")
    if not plan.requires_code_change:
        return item
    if len(plan.targets) > 1:
        raise HarnessError("a plan that touches several repositories is not supported yet; split the ticket")
    branch = agent_branch(ticket.key, ticket.summary)
    item.dry_run = not apply
    worktree = prepare_worktree(root, target, ticket.key, fetch=fetch)
    try:
        _run_passes(
            root=root, item=item, ticket=ticket, plan=plan, target=target, worktree=worktree,
            branch=branch, apply=apply, coder=coder, tester=tester, reviewer=reviewer, publisher=publisher,
        )  # fmt: skip
    except FAILURES as exc:
        if item.state not in CODING_STATES:
            raise
        write_artifact(root, item.ticket_key, item.run_id, "error.txt", f"{type(exc).__name__}: {exc}")
        item.transition("escalated")
    finally:
        save_item(root, item)
        _remove_worktree(target, worktree)
    return item


def _run_passes(
    *,
    root: Path,
    item: TicketWorkItem,
    ticket: JiraTicket,
    plan: ExecutionPlan,
    target: RepoTarget,
    worktree: Path,
    branch: str,
    apply: bool,
    coder: Coder,
    tester: Tester,
    reviewer: Reviewer,
    publisher: Publisher,
) -> None:
    key, run_id = item.ticket_key, item.run_id
    git(worktree, "switch", "-C", branch)
    item.transition("coding")
    save_item(root, item)
    feedback = ""
    while True:
        number = item.iteration
        answer = coder(build_coding_prompt(ticket, plan, feedback), worktree)
        write_artifact(root, key, run_id, f"coder-{number}.txt", answer)
        message = write_artifact(
            root, key, run_id, f"commit-{number}.txt", f"{ticket.key}: {ticket.summary}\n\nPass {number} by devops-agents.\n"
        )
        if not commit_all(worktree, message):
            raise HarnessError(f"coding pass {number} changed no files")
        diff = branch_diff(worktree, target.base_branch)
        write_artifact(root, key, run_id, f"diff-{number}.patch", diff)
        problems = gate_problems(branch=branch, diff=diff)
        if problems:
            raise HarnessError("gate: " + "; ".join(problems))

        item.transition("testing")
        save_item(root, item)
        tests = tester(target, worktree)
        write_artifact(root, key, run_id, f"tests-{number}.txt", tests.output)
        if not tests.passed:
            feedback = f"The tests failed. Output (tail):\n{tests.output}"
            _back_to_coding(root, item, f"tests still fail after {number} coding passes")
            continue

        item.transition("reviewing")
        save_item(root, item)
        report = reviewer(build_review_prompt(ticket, plan, diff), worktree)
        write_artifact(root, key, run_id, f"review-{number}.json", json.dumps(report.to_dict(), indent=2))
        if not report.passed:
            feedback = "The independent review blocked this change:\n" + _blocking_lines(report)
            _back_to_coding(root, item, f"review still blocks after {number} coding passes")
            continue
        break

    if not apply:
        write_artifact(
            root, key, run_id, "dry-run.txt",
            f"Dry run: {branch} is committed in a temporary worktree only. Nothing was pushed and no PR was opened. "
            "Re-run with --apply to open a draft PR.\n",
        )  # fmt: skip
        return

    title = f"{ticket.key}: {ticket.summary}"
    body = _pr_body(ticket, plan, report, target)
    write_artifact(root, key, run_id, "pr-body.md", body)
    item.pr_urls.append(publisher(worktree, target, branch, title, redact(body)))
    item.head_sha = git(worktree, "rev-parse", "HEAD").stdout.strip()
    item.transition("pr_opened")
    save_item(root, item)


def _back_to_coding(root: Path, item: TicketWorkItem, reason: str) -> None:
    if item.iteration >= item.max_iterations:
        raise HarnessError(f"{reason}; the limit is {item.max_iterations}")
    item.transition("coding")
    save_item(root, item)


def _blocking_lines(report: ReviewReport) -> str:
    return "\n".join(
        f"- {finding.file}:{finding.line or '?'} {finding.message} Fix: {finding.suggested_fix}"
        for finding in report.findings
        if finding.blocking
    )


def _pr_body(ticket: JiraTicket, plan: ExecutionPlan, report: ReviewReport, target: RepoTarget) -> str:
    checks = "\n".join(f"- {check}" for check in plan.acceptance_checks) or "- (none listed)"
    commands = "; ".join(shlex.join(argv) for argv in target.test_commands)
    return f"""Opened by devops-agents for {ticket.key}. This is a draft: a person reviews and approves it. Nothing is merged automatically.

Review: {report.summary or "no blocking findings"}
Tests passed: {commands}
Plan risk: {plan.risk_level}

Acceptance checks:
{checks}
"""


def _remove_worktree(target: RepoTarget, worktree: Path) -> None:
    try:
        remove_worktree(target, worktree)
    except (CommandError, PolicyViolation) as exc:
        print(f"warning: could not remove {worktree}: {exc}", file=sys.stderr)
