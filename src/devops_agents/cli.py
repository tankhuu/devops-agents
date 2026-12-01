"""Command line. The console script devops-agents calls main. Nothing else in the repo parses these commands."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from devops_agents import ticket_cmds
from devops_agents.k8s import load_snapshot
from devops_agents.lint_wiki import lint_wiki
from devops_agents.models import Finding
from devops_agents.orchestrator import handle_finding, mark_resolved, no_safe_diff, observe
from devops_agents.paths import find_repo_root
from devops_agents.runtime import enabled_runtimes, get_runtime
from devops_agents.store import load_incident, save_incident


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="devops-agents")
    parser.add_argument("--root", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("runtimes", help="List enabled runtimes")

    check = sub.add_parser("check", help="Run the daily checklist")
    check.add_argument("--runtime", required=True)
    check.add_argument("--apply", action="store_true", help="Open pull requests or issues")
    check.add_argument("--day", default=None)

    incident = sub.add_parser("incident", help="Handle one finding")
    incident.add_argument("--runtime", required=True)
    incident.add_argument("--symptom-id", required=True)
    incident.add_argument("--evidence", required=True)
    incident.add_argument("--severity", default="critical")
    incident.add_argument("--apply", action="store_true")

    ingest = sub.add_parser("ingest", help="Propose a wiki update after a human resolution")
    ingest.add_argument("--incident", required=True)
    ingest.add_argument("--resolution", required=True)
    ingest.add_argument("--symptom-id", required=True)
    ingest.add_argument("--apply", action="store_true")

    sub.add_parser("lint-wiki", help="Check the wiki for orphans and unsourced claims")

    ticket_cmds.add_parsers(sub)

    agent = sub.add_parser("agent", help="Start one OpenHands role conversation")
    agent.add_argument("--role", required=True, choices=("remediate", "investigate", "curate"))
    agent.add_argument("--message", required=True)
    agent.add_argument("--runtime", default="rndclo-dev")
    agent.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)
    root = (args.root or find_repo_root()).resolve()
    if args.command == "runtimes":
        for runtime in enabled_runtimes(root):
            print(runtime.id)
        return 0
    if args.command == "lint-wiki":
        errors = lint_wiki(root)
        if errors:
            print("\n".join(errors))
            return 1
        print("wiki ok")
        return 0
    if args.command == "tickets":
        return ticket_cmds.run(root, args)
    if args.command == "check":
        return _check(root, args)
    if args.command == "incident":
        return _incident(root, args)
    if args.command == "ingest":
        return _ingest(root, args)
    if args.command == "agent":
        return _agent(root, args)
    parser.error(f"unknown command {args.command}")
    return 2


def _check(root: Path, args: argparse.Namespace) -> int:
    runtime = get_runtime(args.runtime, root)
    day = date.fromisoformat(args.day) if args.day else date.today()
    snapshot = load_snapshot(runtime, grafana_alerts(runtime))
    observation = observe(
        repo_root=root,
        runtime=runtime,
        snapshot=snapshot,
        day=day,
        dry_run=not args.apply,
        push=args.apply,
    )
    skipped = ",".join(observation.report.skipped) or "-"
    print(f"findings={len(observation.report.findings)} skipped={skipped}")
    for incident in observation.incidents:
        print(f"{incident.id} {incident.state} runbook={incident.runbook_id or '-'} pr={incident.pr_url or '-'}")
    return 0


def _incident(root: Path, args: argparse.Namespace) -> int:
    runtime = get_runtime(args.runtime, root)
    finding = Finding(
        runtime=runtime.id,
        symptom_id=args.symptom_id,
        severity=args.severity,
        evidence=args.evidence,
    )
    incident = handle_finding(
        repo_root=root,
        runtime=runtime,
        finding=finding,
        day=date.today(),
        dry_run=not args.apply,
        push=args.apply,
        decider=no_safe_diff,
    )
    print(json.dumps(incident.to_dict(), indent=2))
    return 0


def _ingest(root: Path, args: argparse.Namespace) -> int:
    from devops_agents.curator import propose_wiki_update

    incident = load_incident(root, args.incident)
    if incident.state != "resolved":
        mark_resolved(incident)
    proposal = propose_wiki_update(
        repo_root=root,
        incident=incident,
        resolution=args.resolution,
        symptom_id=args.symptom_id,
        day=date.today(),
        push=args.apply,
        dry_run=not args.apply,
    )
    if proposal.dry_run:
        print(proposal.runbook_path)
        return 0
    incident.wiki_pr_url = proposal.pr_url
    incident.transition("wiki_proposed")
    save_incident(root, incident)
    print(proposal.pr_url)
    return 0


def _agent(root: Path, args: argparse.Namespace) -> int:
    from devops_agents.agents import build_agent
    from devops_agents.tools.sdk import start_conversation

    os.environ["DEVOPS_AGENTS_RUNTIME"] = args.runtime
    if args.apply:
        os.environ["DEVOPS_AGENTS_APPLY"] = "1"
    else:
        os.environ.pop("DEVOPS_AGENTS_APPLY", None)
    agent = build_agent(args.role)
    conversation = start_conversation(agent, root)
    conversation.send_message(args.message)
    conversation.run()
    return 0


def grafana_alerts(runtime) -> list[str] | None:
    token = os.environ.get("GRAFANA_TOKEN")
    if not token:
        return None
    url = runtime.grafana_url.rstrip("/") + "/api/alertmanager/grafana/api/v2/alerts"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode())
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError):
        return None
    names: list[str] = []
    for alert in payload:
        labels = alert.get("labels") or {}
        names.append(str(labels.get("alertname") or "alert"))
    return names
