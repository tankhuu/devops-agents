# devops-agents

AI agents for Azure and Kubernetes operations, powered by the open-source [OpenHands](https://www.openhands.dev/) SDK.

Daily checks and runbook matching are deterministic. A language model is used only to investigate an unknown incident, draft a GitOps change, or write the wiki after a person has resolved it. Every change is a pull request. Nothing in this package merges a pull request or runs `kubectl apply`.

## Layout

- `runtimes/` — one file per installation and environment. `enabled: false` is loaded but not executed. Names starting with `_` are templates.
- `checklists/daily.yaml` — the daily checks.
- `wiki/` — Karpathy-style LLM wiki. Read `wiki/SCHEMA.md`.
- `sources/` — immutable incident and health reports.
- `src/devops_agents/` — orchestrator, policy, and OpenHands tool wrappers.

Only `rndclo-dev` is enabled.

## Commands

```bash
uv run devops-agents runtimes
uv run devops-agents check --runtime rndclo-dev
uv run devops-agents lint-wiki
uv run devops-agents incident --runtime rndclo-dev --symptom-id CrashLoopBackOff --evidence "pod edge-0"
uv run devops-agents ingest --incident <id> --symptom-id CrashLoopBackOff --resolution "what a person did"
```

Jira tickets (project `ECOPFM`, never Epics). Needs `JIRA_*` and Cursor credentials; see `.env.example`.

```bash
uv run devops-agents tickets scan
uv run devops-agents tickets plan --key ECOPFM-1234 --dry-run
uv run devops-agents tickets plan --key ECOPFM-1234 [--repo NAME] [--no-fetch] [--force]
```

`scan` only reads Jira. `plan` runs a read-only Cursor agent in a detached worktree and writes `var/runs/<KEY>/<run>/plan.md`.

`--apply` opens the pull request or issue. Without it, the command only reports what it would do. Set `LLM_MODEL` and `LLM_API_KEY` before `devops-agents agent`.

Cluster reads use `$HOME/.kube/<installation>/<environment>`. Set `DEVOPS_AGENTS_FETCH_KUBECONFIG=1` to call `get_k8s_credential.sh` when that file is missing. Grafana alerts are read when `GRAFANA_TOKEN` is set; otherwise that check is skipped.

## Tests

```bash
uv run pytest
```
