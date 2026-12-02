"""`devops-agents tickets scan` and `tickets plan`. Both only read Jira; plan also calls a read-only Cursor agent."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from devops_agents.cursor.runner import CursorError, run_agent
from devops_agents.harness.loop import load_run_inputs, run_harness
from devops_agents.harness.steps import HarnessError
from devops_agents.jira.client import JiraClient, JiraError, client_from_env, parse_issue
from devops_agents.jira.scanner import scan
from devops_agents.planning import PlanError, build_plan_prompt, plan_ticket
from devops_agents.policy import PolicyViolation
from devops_agents.ticket_config import load_jira_config, load_repos, pick_repo, rank_repos
from devops_agents.ticket_models import RepoTarget
from devops_agents.ticket_store import load_item, run_dir
from devops_agents.vcs import CommandError

EXPECTED_ERRORS = (JiraError, CursorError, PlanError, HarnessError, PolicyViolation, CommandError, ValueError)


def make_client() -> JiraClient:
    return client_from_env()


def add_parsers(sub: argparse._SubParsersAction) -> None:
    tickets = sub.add_parser("tickets", help="Scan Jira and plan tickets")
    actions = tickets.add_subparsers(dest="tickets_command", required=True)
    actions.add_parser("scan", help="List ECOPFM tickets that need a run (read-only)")
    plan = actions.add_parser("plan", help="Plan one ticket with a read-only Cursor agent")
    plan.add_argument("--key", required=True)
    plan.add_argument("--repo", default=None, help="Repository name from config/repos.yaml; skips auto-detection")
    plan.add_argument("--dry-run", action="store_true", help="Show the repo and prompt; call no agent, save nothing")
    plan.add_argument("--no-fetch", action="store_true", help="Use the existing origin/<base> ref without git fetch")
    plan.add_argument("--force", action="store_true", help="Start a new run even if the ticket already has one")
    code = actions.add_parser("run", help="Code, test and review a planned ticket; a draft PR only with --apply")
    code.add_argument("--key", required=True)
    code.add_argument("--repo", default=None, help="Repository name from config/repos.yaml; defaults to the plan's repo")
    code.add_argument("--apply", action="store_true", help="Push the branch and open a draft PR (never merges)")
    code.add_argument("--no-fetch", action="store_true", help="Use the existing origin/<base> ref without git fetch")


def run(root: Path, args: argparse.Namespace) -> int:
    try:
        if args.tickets_command == "scan":
            return _scan(root)
        if args.tickets_command == "plan":
            return _plan(root, args)
        return _run_ticket(root, args)
    except EXPECTED_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _scan(root: Path) -> int:
    result = scan(make_client(), root)
    for label, tickets in (("NEW", result.new), ("SKIP", result.skipped)):
        for ticket in tickets:
            print(f"{label:4} {ticket.key} {ticket.issue_type} [{ticket.status}] {ticket.summary}")
    for key, reason in result.rejected:
        print(f"REJECTED {key}: {reason}")
    print(f"new={len(result.new)} skipped={len(result.skipped)} rejected={len(result.rejected)}")
    return 0


def _plan(root: Path, args: argparse.Namespace) -> int:
    project = load_jira_config(root).project
    if not args.key.startswith(f"{project}-"):
        raise PlanError(f"{args.key} is not in project {project}")
    client = make_client()
    ticket = parse_issue(client.get_issue(args.key), client.remote_links(args.key))
    repos = load_repos(root)
    target = _choose_repo(ticket, repos, args.repo)
    if args.dry_run:
        print(f"repo: {target.name} ({target.slug})\n\n{build_plan_prompt(ticket, target)}")
        return 0
    item = plan_ticket(
        root=root,
        ticket=ticket,
        target=target,
        known_repos={repo.name for repo in repos},
        agent=lambda prompt, workspace: run_agent(prompt, workspace, mode="plan"),
        fetch=not args.no_fetch,
        force=args.force,
    )
    print(f"{item.ticket_key} {item.state} run={item.run_id}")
    print(run_dir(root, item.ticket_key, item.run_id) / "plan.md")
    return 0


def _run_ticket(root: Path, args: argparse.Namespace) -> int:
    project = load_jira_config(root).project
    if not args.key.startswith(f"{project}-"):
        raise HarnessError(f"{args.key} is not in project {project}")
    item = load_item(root, args.key)
    if item is None or item.state != "planned":
        state = "has no plan" if item is None else f"is {item.state}"
        raise HarnessError(f"{args.key} {state}; only a planned ticket can run (tickets plan --key {args.key} --force)")
    repos = load_repos(root)
    ticket, plan = load_run_inputs(root, item, {repo.name for repo in repos})
    if not plan.requires_code_change:
        print(f"{args.key} needs no code change; read {run_dir(root, item.ticket_key, item.run_id) / 'plan.md'}")
        return 0
    target = _choose_repo(ticket, repos, args.repo or (plan.targets[0] if plan.targets else None))
    item = run_harness(
        root=root, item=item, ticket=ticket, plan=plan, target=target,
        apply=args.apply, fetch=not args.no_fetch,
    )  # fmt: skip
    print(f"{item.ticket_key} {item.state} run={item.run_id} apply={args.apply}")
    for url in item.pr_urls:
        print(url)
    print(run_dir(root, item.ticket_key, item.run_id))
    return 0


def _choose_repo(ticket, repos: list[RepoTarget], name: str | None) -> RepoTarget:
    if name:
        for repo in repos:
            if repo.name == name:
                return repo
        raise PlanError(f"unknown repository: {name}")
    target = pick_repo(ticket, repos)
    if target is None:
        ranked = ", ".join(f"{repo.name}={score}" for repo, score in rank_repos(ticket, repos)) or "no repository matched"
        raise PlanError(f"cannot tell which repository {ticket.key} is about ({ranked}); pass --repo NAME")
    return target
