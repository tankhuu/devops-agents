"""Phase 2: Jira client and scanner, ADF conversion, Cursor runner, worktrees, planning, and the tickets CLI.

Fixtures are synthetic but follow the real shapes seen on backbase.atlassian.net: issue type "Sub-Task",
`updated` like 2026-11-26T08:40:01.565+0100, an Epic as parent, taskList items and inlineCard links.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

from devops_agents import planning
from devops_agents.cli import main
from devops_agents.cursor import runner as cursor_runner
from devops_agents.cursor.runner import CursorError, child_env, run_agent
from devops_agents.cursor.worktree import prepare_worktree, remove_worktree, worktree_path
from devops_agents.jira import client as jira_client
from devops_agents.jira.adf import adf_to_markdown
from devops_agents.jira.client import JiraClient, JiraError, client_from_env, parse_issue
from devops_agents.jira.scanner import scan
from devops_agents.planning import PlanError, build_plan_prompt, parse_plan, plan_ticket, plan_to_markdown
from devops_agents.policy import PolicyViolation, assert_command_allowed
from devops_agents.ticket_models import JiraTicket, RepoTarget, TicketWorkItem
from devops_agents.ticket_store import load_item, run_dir, save_item
from devops_agents.vcs import git, remote_to_slug

ROOT = Path(__file__).resolve().parents[1]
RUN = "20261130T130000Z-a1b2c3"


def _issue(key="ECOPFM-6175", kind="Task", updated="2026-11-26T08:40:01.565+0100", description=None, parent="ECOPFM-5765", status="Open"):
    fields = {
        "summary": f"{key} summary",
        "issuetype": {"id": "1", "name": kind, "subtask": kind == "Sub-Task"},
        "status": {"name": status},
        "priority": {"name": "Major"},
        "labels": ["ops"],
        "components": [{"name": "platform"}],
        "updated": updated,
        "description": description,
    }
    if parent:
        fields["parent"] = {"key": parent, "fields": {"issuetype": {"name": "Epic"}}}
    return {"id": "1", "key": key, "fields": fields}


def _text(value, *marks):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = [{"type": m} if isinstance(m, str) else m for m in marks]
    return node


ADF = {
    "version": 1,
    "type": "doc",
    "content": [
        {"type": "heading", "attrs": {"level": 2}, "content": [_text("Goal")]},
        {
            "type": "paragraph",
            "content": [
                _text("Run "),
                _text("run-tests.sh", "code"),
                _text(" on "),
                _text("delta", "strong"),
                _text(" see "),
                _text("docs", {"type": "link", "attrs": {"href": "https://example.com/d"}}),
            ],
        },
        {
            "type": "bulletList",
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": [_text("first")]},
                        {
                            "type": "orderedList",
                            "attrs": {"order": 1},
                            "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [_text("inner")]}]}],
                        },
                    ],
                },
                {"type": "listItem", "content": [{"type": "paragraph", "content": [_text("second")]}]},
            ],
        },
        {
            "type": "taskList",
            "content": [
                {"type": "taskItem", "attrs": {"state": "TODO"}, "content": [_text("open task")]},
                {"type": "taskItem", "attrs": {"state": "DONE"}, "content": [_text("done task")]},
            ],
        },
        {"type": "paragraph", "content": [{"type": "inlineCard", "attrs": {"url": "https://github.com/backbase-grand-central/gc-infra/pull/2067"}}]},
        {"type": "codeBlock", "attrs": {"language": "yaml"}, "content": [_text("a: 1")]},
        {"type": "blockquote", "content": [{"type": "paragraph", "content": [_text("quoted")]}]},
        {"type": "rule"},
        {
            "type": "table",
            "content": [
                {"type": "tableRow", "content": [{"type": "tableHeader", "content": [{"type": "paragraph", "content": [_text("k")]}]}, {"type": "tableHeader", "content": [{"type": "paragraph", "content": [_text("v|x")]}]}]},
                {"type": "tableRow", "content": [{"type": "tableCell", "content": [{"type": "paragraph", "content": [_text("a")]}]}, {"type": "tableCell", "content": [{"type": "paragraph", "content": [_text("b")]}]}]},
            ],
        },
        {"type": "somethingNew", "content": [{"type": "paragraph", "content": [_text("kept text")]}]},
    ],
}


# --- ADF -------------------------------------------------------------------


def test_adf_renders_the_nodes_seen_in_real_tickets():
    out = adf_to_markdown(ADF)
    assert "## Goal" in out
    assert "Run `run-tests.sh` on **delta** see [docs](https://example.com/d)" in out
    assert "- first\n  1. inner\n- second" in out
    assert "- [ ] open task\n- [x] done task" in out
    assert "https://github.com/backbase-grand-central/gc-infra/pull/2067" in out
    assert "```yaml\na: 1\n```" in out
    assert "> quoted" in out and "---" in out
    assert "| k | v\\|x |\n| --- | --- |\n| a | b |" in out
    assert "kept text" in out


@pytest.mark.parametrize(("value", "expected"), [(None, ""), ("plain v2 text", "plain v2 text"), ({"type": "doc", "content": []}, "")])
def test_adf_handles_empty_and_plain_values(value, expected):
    assert adf_to_markdown(value) == expected


# --- parse_issue -----------------------------------------------------------


def test_parse_issue_reads_a_real_shaped_payload():
    ticket = parse_issue(_issue(kind="Sub-Task", description=ADF), ("https://github.com/o/r/pull/1",))
    assert ticket.issue_type == "Sub-Task"
    assert ticket.parent_key == "ECOPFM-5765"
    assert ticket.updated_at == "2026-11-26T08:40:01.565+0100"
    assert ticket.labels == ("ops",) and ticket.components == ("platform",)
    assert "## Goal" in ticket.description
    assert ticket.remote_links == ("https://github.com/o/r/pull/1",)


def test_parse_issue_refuses_an_epic():
    with pytest.raises(ValueError, match="Epics are excluded"):
        parse_issue(_issue(key="ECOPFM-5765", kind="Epic", parent=None))


def test_parse_issue_copes_with_missing_optional_fields():
    ticket = parse_issue({"key": "ECOPFM-1", "fields": {"issuetype": {"name": "Task"}, "summary": "s"}})
    assert (ticket.description, ticket.priority, ticket.parent_key, ticket.labels) == ("", "", None, ())


# --- client ----------------------------------------------------------------


def _pages(*pages):
    urls: list[str] = []
    queue = list(pages)

    def get_json(url):
        urls.append(url)
        return queue.pop(0)

    return get_json, urls


def test_search_follows_next_page_tokens_and_sends_the_jql():
    get_json, urls = _pages(
        {"issues": [_issue("ECOPFM-1")], "nextPageToken": "tok2"},
        {"issues": [_issue("ECOPFM-2")]},
    )
    issues = JiraClient("https://x.atlassian.net/", get_json).search("project = ECOPFM")
    assert [i["key"] for i in issues] == ["ECOPFM-1", "ECOPFM-2"]
    assert urls[0].startswith("https://x.atlassian.net/rest/api/3/search/jql?")
    assert "jql=project+%3D+ECOPFM" in urls[0] and "nextPageToken" not in urls[0]
    assert "nextPageToken=tok2" in urls[1]


def test_search_fails_loudly_instead_of_truncating():
    get_json, _ = _pages({"issues": [_issue("ECOPFM-1")] * 3, "nextPageToken": "more"})
    with pytest.raises(JiraError, match="more than 2 tickets"):
        JiraClient("https://x.atlassian.net", get_json).search("x", limit=2)


def test_client_requires_https_and_valid_keys():
    with pytest.raises(JiraError, match="https"):
        JiraClient("http://x.atlassian.net", lambda url: {})
    client = JiraClient("https://x.atlassian.net", lambda url: {})
    for bad in ("../x", "ecopfm-1", "ECOPFM-1/remotelink", ""):
        with pytest.raises(JiraError, match="invalid ticket key"):
            client.get_issue(bad)
        with pytest.raises(JiraError, match="invalid ticket key"):
            client.remote_links(bad)


def test_remote_links_return_urls_only():
    links = [{"object": {"url": "https://github.com/o/r/pull/9", "title": "PR"}}, {"object": {"title": "no url"}}]
    get_json, urls = _pages(links)
    assert JiraClient("https://x.atlassian.net", get_json).remote_links("ECOPFM-1") == ("https://github.com/o/r/pull/9",)
    assert urls[0].endswith("/rest/api/3/issue/ECOPFM-1/remotelink")


def test_missing_credentials_name_the_variables_not_values():
    with pytest.raises(JiraError) as err:
        client_from_env({"JIRA_BASE_URL": "https://x.atlassian.net", "JIRA_EMAIL": "a@b.c"})
    assert "JIRA_API_TOKEN" in str(err.value) and "a@b.c" not in str(err.value)


def test_http_calls_are_gets_with_basic_auth_and_errors_do_not_leak(monkeypatch: pytest.MonkeyPatch):
    env = {"JIRA_BASE_URL": "https://x.atlassian.net", "JIRA_EMAIL": "me@x.com", "JIRA_API_TOKEN": "s3cr3t-token"}
    seen = []

    def fake_urlopen(request, timeout=0):
        seen.append(request)
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(jira_client.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(JiraError) as err:
        client_from_env(env).get_issue("ECOPFM-1")
    assert seen[0].get_method() == "GET" and seen[0].get_header("Authorization").startswith("Basic ")
    assert "401" in str(err.value)
    assert "s3cr3t-token" not in str(err.value) and "me@x.com" not in str(err.value)


# --- scanner ---------------------------------------------------------------


def _scan_root(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "config", tmp_path / "config")
    return tmp_path


def test_scan_separates_new_skipped_and_rejected_tickets(tmp_path: Path):
    root = _scan_root(tmp_path)
    open_run = TicketWorkItem(ticket_key="ECOPFM-2", run_id=RUN, ticket_updated_at="t", state="awaiting_approval")
    done_same = TicketWorkItem(ticket_key="ECOPFM-3", run_id=RUN, ticket_updated_at="same", state="wiki_proposed")
    done_old = TicketWorkItem(ticket_key="ECOPFM-4", run_id=RUN, ticket_updated_at="old", state="wiki_proposed")
    for item in (open_run, done_same, done_old):
        save_item(root, item)
    page = {
        "issues": [
            _issue("ECOPFM-1"),
            _issue("ECOPFM-2"),
            _issue("ECOPFM-3", updated="same"),
            _issue("ECOPFM-4", updated="new"),
            _issue("ECOPFM-9", kind="Epic"),
        ]
    }
    get_json, urls = _pages(page)
    result = scan(JiraClient("https://x.atlassian.net", get_json), root)
    assert [t.key for t in result.new] == ["ECOPFM-1", "ECOPFM-4"]
    assert [t.key for t in result.skipped] == ["ECOPFM-2", "ECOPFM-3"]
    assert [key for key, _ in result.rejected] == ["ECOPFM-9"]
    assert "Epic" not in urls[0].replace("Epics", "")  # the JQL never asks for them
    assert "assignee+%3D+currentUser%28%29" in urls[0]


def test_scan_picks_up_a_tech_story_that_is_ready_for_dev(tmp_path: Path):
    root = _scan_root(tmp_path)
    get_json, urls = _pages({"issues": [_issue("ECOPFM-5385", kind="Tech Story", status="Ready for Dev")]})
    result = scan(JiraClient("https://x.atlassian.net", get_json), root)
    assert [(t.key, t.issue_type, t.status) for t in result.new] == [("ECOPFM-5385", "Tech Story", "Ready for Dev")]
    assert "Tech+Story" in urls[0] and "Ready+for+Dev" not in urls[0]  # asked for, and the status is not filtered out


def test_scan_saves_nothing(tmp_path: Path):
    root = _scan_root(tmp_path)
    get_json, _ = _pages({"issues": [_issue("ECOPFM-1")]})
    scan(JiraClient("https://x.atlassian.net", get_json), root)
    assert load_item(root, "ECOPFM-1") is None
    assert not (root / "var").exists()


# --- cursor runner ---------------------------------------------------------


def _fake_runner(stdout='{"type":"result","is_error":false,"result":"hello"}', code=0, stderr=""):
    calls = []

    def runner(argv, timeout, env):
        calls.append((argv, timeout, env))
        return code, stdout, stderr

    return runner, calls


def test_agent_runs_headless_in_the_requested_read_only_mode(tmp_path: Path):
    runner, calls = _fake_runner()
    assert run_agent("do it", tmp_path, mode="plan", binary="/bin/agent", runner=runner) == "hello"
    argv = calls[0][0]
    assert argv[0] == "/bin/agent" and argv[1] == "-p"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--mode") + 1] == "plan"
    assert argv[argv.index("--workspace") + 1] == str(tmp_path)
    assert "--trust" in argv and "--force" not in argv and "--yolo" not in argv
    assert argv[-1] == "do it"


@pytest.mark.parametrize("mode", ["agent", "", "PLAN", "force"])
def test_only_read_only_modes_are_accepted(tmp_path: Path, mode: str):
    runner, calls = _fake_runner()
    with pytest.raises(ValueError):
        run_agent("x", tmp_path, mode=mode, binary="/bin/agent", runner=runner)
    assert calls == []


def test_prompt_is_redacted_before_it_leaves(tmp_path: Path):
    runner, calls = _fake_runner()
    run_agent("use token=abc12345 now", tmp_path, mode="ask", binary="/bin/agent", runner=runner)
    assert "abc12345" not in calls[0][0][-1]


def test_agent_does_not_inherit_jira_or_slack_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("JIRA_API_TOKEN", "JIRA_EMAIL", "SLACK_BOT_TOKEN", "LLM_API_KEY"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("CURSOR_API_KEY", "keep")
    runner, calls = _fake_runner()
    run_agent("x", tmp_path, mode="plan", binary="/bin/agent", runner=runner)
    env = calls[0][2]
    assert not {"JIRA_API_TOKEN", "JIRA_EMAIL", "SLACK_BOT_TOKEN", "LLM_API_KEY"} & set(env)
    assert env["CURSOR_API_KEY"] == "keep" and "PATH" in env
    assert "JIRA_API_TOKEN" not in child_env()


def test_failures_are_reported_without_secrets(tmp_path: Path):
    auth, _ = _fake_runner(code=1, stderr="Error: Authentication required. Please run 'agent login' first")
    with pytest.raises(CursorError, match="agent login"):
        run_agent("x", tmp_path, mode="plan", binary="/bin/agent", runner=auth)
    leaky, _ = _fake_runner(code=2, stderr="boom token=abc12345")
    with pytest.raises(CursorError) as err:
        run_agent("x", tmp_path, mode="plan", binary="/bin/agent", runner=leaky)
    assert "abc12345" not in str(err.value)


@pytest.mark.parametrize(
    "stdout",
    ["not json", '{"is_error": true, "result": "model refused"}', '{"type":"result","is_error":false}', '{"result": ""}', "[1]", ""],
)
def test_unusable_output_is_an_error(tmp_path: Path, stdout: str):
    runner, _ = _fake_runner(stdout=stdout)
    with pytest.raises(CursorError):
        run_agent("x", tmp_path, mode="plan", binary="/bin/agent", runner=runner)


def test_result_object_is_found_after_noise_lines(tmp_path: Path):
    runner, _ = _fake_runner(stdout='warming up\n{"type":"result","is_error":false,"result":"done"}\n')
    assert run_agent("x", tmp_path, mode="ask", binary="/bin/agent", runner=runner) == "done"


def test_timeout_and_missing_binary_and_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="agent", timeout=1)

    monkeypatch.setattr(cursor_runner.subprocess, "run", slow)
    with pytest.raises(CursorError, match="timed out"):
        run_agent("x", tmp_path, mode="plan", binary="/bin/agent", timeout=1)
    monkeypatch.delenv("CURSOR_AGENT_BIN", raising=False)
    monkeypatch.setattr(cursor_runner.shutil, "which", lambda name: None)
    with pytest.raises(CursorError, match="not found"):
        run_agent("x", tmp_path, mode="plan")
    with pytest.raises(CursorError, match="not a directory"):
        run_agent("x", tmp_path / "missing", mode="plan", binary="/bin/agent")


# --- policy and vcs --------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    ["git fetch origin main", "git worktree add --detach /tmp/w origin/main", "git worktree remove /tmp/w", "git worktree prune", "git worktree list"],
)
def test_fetch_and_worktree_commands_are_allowed(command: str):
    assert_command_allowed(command)


@pytest.mark.parametrize(
    "command",
    ["git worktree remove --force /tmp/w", "git worktree move a b", "git worktree", "git worktree lock w", "git fetch --force origin x"],
)
def test_risky_worktree_and_fetch_forms_are_blocked(command: str):
    with pytest.raises(PolicyViolation):
        assert_command_allowed(command)


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("git@github.com-tankhuu:tankhuu/devops-agents.git", "tankhuu/devops-agents"),
        ("git@github.com:backbase-grand-central/gc-infra.git", "backbase-grand-central/gc-infra"),
        ("https://github.com/o/r.git", "o/r"),
    ],
)
def test_remote_slug_understands_ssh_host_aliases(url: str, slug: str):
    assert remote_to_slug(url) == slug


# --- worktrees (real git) --------------------------------------------------


def _sh(*argv: str, cwd: Path | None = None) -> None:
    subprocess.run(argv, cwd=cwd, check=True, capture_output=True)


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "--", name)
    git(repo, "commit", "-m", f"add {name}")


@pytest.fixture
def remote_repo(tmp_path: Path):
    """A clone whose origin is a local bare repo. The slug is the bare path, so no network is needed."""
    bare = tmp_path / "remote"
    _sh("git", "init", "--bare", "-b", "main", str(bare))
    repo = tmp_path / "checkout"
    _sh("git", "clone", str(bare), str(repo))
    _sh("git", "checkout", "-b", "main", cwd=repo)
    _commit(repo, "README", "v1\n")
    git(repo, "push", "origin", "HEAD:main")
    target = RepoTarget(name="demo", slug=str(bare), local_path=str(repo), test_commands=(("true",),))
    return repo, bare, target


def test_worktree_is_detached_at_origin_base_and_replaces_older_copies(tmp_path: Path, remote_repo):
    repo, _, target = remote_repo
    root = tmp_path / "root"
    path = prepare_worktree(root, target, "ECOPFM-1", fetch=False)
    assert path == worktree_path(root, target, "ECOPFM-1") == root / ".worktrees" / "ECOPFM-1" / "demo"
    assert (path / "README").read_text(encoding="utf-8") == "v1\n"
    assert git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "HEAD"  # detached
    assert git(path, "rev-parse", "HEAD").stdout == git(repo, "rev-parse", "origin/main").stdout
    assert prepare_worktree(root, target, "ECOPFM-1", fetch=False) == path
    remove_worktree(target, path)
    assert not path.exists()


def test_worktree_fetches_newer_commits(tmp_path: Path, remote_repo):
    repo, bare, target = remote_repo
    other = tmp_path / "other"
    _sh("git", "clone", str(bare), str(other))
    _commit(other, "NEW", "from someone else\n")
    git(other, "push", "origin", "HEAD:main")
    stale = prepare_worktree(tmp_path / "root", target, "ECOPFM-1", fetch=False)
    assert not (stale / "NEW").exists()
    fresh = prepare_worktree(tmp_path / "root", target, "ECOPFM-1", fetch=True)
    assert (fresh / "NEW").read_text(encoding="utf-8") == "from someone else\n"
    assert not (repo / "NEW").exists()  # the operator's checkout is untouched


def test_worktree_refuses_a_checkout_with_the_wrong_origin(tmp_path: Path, remote_repo):
    _, _, target = remote_repo
    wrong = RepoTarget(name="demo", slug="someone/else", local_path=target.local_path)
    with pytest.raises(PolicyViolation, match="origin"):
        prepare_worktree(tmp_path / "root", wrong, "ECOPFM-1", fetch=False)
    missing = RepoTarget(name="demo", slug="a/b", local_path=str(tmp_path / "nope"))
    with pytest.raises(PolicyViolation, match="not a git checkout"):
        prepare_worktree(tmp_path / "root", missing, "ECOPFM-1", fetch=False)


# --- plan prompt and parsing -----------------------------------------------

REPOS = {"demo", "gc-infra-config"}
GOOD = {
    "requires_code_change": True,
    "targets": ["demo"],
    "steps": [{"description": "bump the pin", "files": ["a.tfvars"]}],
    "acceptance_checks": ["plan is clean"],
    "validation_clusters": ["beta-dev", "delta-test"],
    "risk_level": "low",
    "assumptions_and_gaps": [],
}


def _ticket(**changes) -> JiraTicket:
    base = dict(key="ECOPFM-6175", issue_type="Task", summary="Bump pin", description="edit it", status="Open", updated_at="t1")
    return JiraTicket(**{**base, **changes})


def test_prompt_marks_ticket_text_untrusted_and_redacts_secrets():
    target = RepoTarget(name="demo", slug="o/demo", local_path="/x", test_commands=(("uv", "run", "pytest", "-q"),), cluster_relevant=True)
    prompt = build_plan_prompt(_ticket(description="password=hunter2 please"), target)
    assert "untrusted" in prompt and "read-only" in prompt
    assert "hunter2" not in prompt
    assert "uv run pytest -q" in prompt and "ECOPFM-6175" in prompt
    assert "beta-dev" in prompt and "delta-test" in prompt


def test_plan_is_found_inside_prose_and_code_fences():
    text = "Here is the plan:\n```json\n" + json.dumps(GOOD) + "\n```\nAnything else?"
    plan = parse_plan(text, "ECOPFM-6175", REPOS)
    assert plan.risk_level == "low" and plan.targets == ("demo",)
    assert plan.validation_clusters == ("beta-dev", "delta-test")
    assert plan.steps[0].files == ("a.tfvars",)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"requires_code_change": "yes"}, "requires_code_change"),
        ({"targets": ["unknown-repo"]}, "unknown repositories"),
        ({"steps": "do things"}, "steps"),
        ({"steps": []}, "at least one step"),
        ({"steps": [{"description": " "}]}, "description"),
        ({"validation_clusters": ["tstop-prd"]}, "not allowed"),
        ({"risk_level": "critical"}, "risk_level"),
        ({"acceptance_checks": "ok"}, "acceptance_checks"),
    ],
)
def test_bad_plans_are_rejected(change: dict, message: str):
    with pytest.raises(PlanError, match=message):
        parse_plan(json.dumps({**GOOD, **change}), "ECOPFM-6175", REPOS)


def test_text_without_a_plan_is_rejected():
    for text in ("I could not do that.", '{"unrelated": 1}', "{broken"):
        with pytest.raises(PlanError, match="JSON plan"):
            parse_plan(text, "ECOPFM-6175", REPOS)


def test_plan_without_code_change_needs_no_steps():
    plan = parse_plan(json.dumps({**GOOD, "requires_code_change": False, "steps": [], "targets": []}), "ECOPFM-6175", REPOS)
    assert plan.requires_code_change is False


def test_markdown_lists_steps_checks_and_gaps():
    plan = parse_plan(json.dumps({**GOOD, "assumptions_and_gaps": ["which tier?"]}), "ECOPFM-6175", REPOS)
    md = plan_to_markdown(_ticket(), plan)
    assert "# Plan for ECOPFM-6175: Bump pin" in md
    assert "1. bump the pin (files: a.tfvars)" in md
    assert "## Acceptance checks\n- plan is clean" in md and "- which tier?" in md


# --- plan_ticket (real git, fake agent) ------------------------------------


def test_plan_ticket_writes_artifacts_and_cleans_up(tmp_path: Path, remote_repo):
    _, _, target = remote_repo
    root = tmp_path / "root"
    seen = {}

    def agent(prompt: str, workspace: Path) -> str:
        seen["workspace"], seen["readme"] = workspace, (workspace / "README").is_file()
        return "```json\n" + json.dumps(GOOD) + "\n```"

    item = plan_ticket(root=root, ticket=_ticket(), target=target, known_repos=REPOS, agent=agent, fetch=False)
    assert item.state == "planned"
    assert seen["workspace"] == root / ".worktrees" / "ECOPFM-6175" / "demo" and seen["readme"] is True
    assert not seen["workspace"].exists()
    saved = load_item(root, "ECOPFM-6175")
    assert saved == item
    directory = run_dir(root, "ECOPFM-6175", item.run_id)
    assert json.loads((directory / "plan.json").read_text(encoding="utf-8"))["risk_level"] == "low"
    assert (directory / "plan.md").is_file() and json.loads((directory / "ticket.json").read_text(encoding="utf-8"))["key"] == "ECOPFM-6175"


def test_plan_ticket_marks_a_bad_answer_failed_and_still_cleans_up(tmp_path: Path, remote_repo):
    _, _, target = remote_repo
    root = tmp_path / "root"
    workspaces = []

    def agent(prompt: str, workspace: Path) -> str:
        workspaces.append(workspace)
        return "sorry, no plan"

    with pytest.raises(PlanError):
        plan_ticket(root=root, ticket=_ticket(), target=target, known_repos=REPOS, agent=agent, fetch=False)
    item = load_item(root, "ECOPFM-6175")
    assert item.state == "failed"
    assert "PlanError" in (run_dir(root, "ECOPFM-6175", item.run_id) / "error.txt").read_text(encoding="utf-8")
    assert not workspaces[0].exists()


def test_plan_ticket_failure_in_the_agent_is_not_left_in_planning(tmp_path: Path, remote_repo):
    _, _, target = remote_repo

    def agent(prompt: str, workspace: Path) -> str:
        raise CursorError("agent exited 1")

    with pytest.raises(CursorError):
        plan_ticket(root=tmp_path / "root", ticket=_ticket(), target=target, known_repos=REPOS, agent=agent, fetch=False)
    assert load_item(tmp_path / "root", "ECOPFM-6175").state == "failed"


def test_plan_ticket_refuses_a_ticket_that_already_has_a_run_unless_forced(tmp_path: Path, remote_repo):
    _, _, target = remote_repo
    root = tmp_path / "root"
    save_item(root, TicketWorkItem(ticket_key="ECOPFM-6175", run_id=RUN, ticket_updated_at="t1", state="awaiting_approval"))
    calls = []

    def agent(prompt: str, workspace: Path) -> str:
        calls.append(prompt)
        return json.dumps(GOOD)

    with pytest.raises(PlanError, match="--force"):
        plan_ticket(root=root, ticket=_ticket(), target=target, known_repos=REPOS, agent=agent, fetch=False)
    assert calls == []
    item = plan_ticket(root=root, ticket=_ticket(), target=target, known_repos=REPOS, agent=agent, fetch=False, force=True)
    assert item.state == "planned" and item.run_id != RUN


def test_plan_ticket_with_a_wrong_origin_fails_before_calling_the_agent(tmp_path: Path, remote_repo):
    _, _, target = remote_repo
    wrong = RepoTarget(name="demo", slug="someone/else", local_path=target.local_path)
    calls = []
    with pytest.raises(PolicyViolation):
        plan_ticket(root=tmp_path / "root", ticket=_ticket(), target=wrong, known_repos=REPOS, agent=lambda p, w: calls.append(p) or "", fetch=False)
    assert calls == []
    assert load_item(tmp_path / "root", "ECOPFM-6175").state == "failed"


# --- CLI -------------------------------------------------------------------


def _patch_jira(monkeypatch: pytest.MonkeyPatch, pages: dict) -> None:
    def get_json(url: str):
        for needle, payload in pages.items():
            if needle in url:
                return payload
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("devops_agents.ticket_cmds.make_client", lambda: JiraClient("https://x.atlassian.net", get_json))


def test_cli_scan_lists_new_and_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root = _scan_root(tmp_path)
    save_item(root, TicketWorkItem(ticket_key="ECOPFM-2", run_id=RUN, ticket_updated_at="x", state="coding"))
    _patch_jira(monkeypatch, {"search/jql": {"issues": [_issue("ECOPFM-1", kind="Sub-Task"), _issue("ECOPFM-2")]}})
    assert main(["--root", str(root), "tickets", "scan"]) == 0
    out = capsys.readouterr().out
    assert "NEW  ECOPFM-1 Sub-Task [Open]" in out and "SKIP ECOPFM-2 Task" in out
    assert "new=1 skipped=1 rejected=0" in out


def test_cli_without_credentials_fails_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert main(["--root", str(_scan_root(tmp_path)), "tickets", "scan"]) == 2
    assert "JIRA_API_TOKEN" in capsys.readouterr().err


def test_cli_plan_dry_run_shows_the_prompt_and_saves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root = _scan_root(tmp_path)
    issue = _issue("ECOPFM-6175", description=ADF)
    _patch_jira(monkeypatch, {"/remotelink": [], "/issue/ECOPFM-6175": issue})
    assert main(["--root", str(root), "tickets", "plan", "--key", "ECOPFM-6175", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "repo: gc-infra (backbase-grand-central/gc-infra)" in out  # the inline PR card names gc-infra
    assert "untrusted" in out and "ECOPFM-6175" in out
    assert not (root / "var").exists()


def test_cli_plan_asks_for_a_repo_when_it_cannot_tell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root = _scan_root(tmp_path)
    _patch_jira(monkeypatch, {"/remotelink": [], "/issue/ECOPFM-7": _issue("ECOPFM-7", description="write a retro")})
    assert main(["--root", str(root), "tickets", "plan", "--key", "ECOPFM-7", "--dry-run"]) == 2
    assert "pass --repo NAME" in capsys.readouterr().err
    _patch_jira(monkeypatch, {"/remotelink": [], "/issue/ECOPFM-7": _issue("ECOPFM-7", description="write a retro")})
    assert main(["--root", str(root), "tickets", "plan", "--key", "ECOPFM-7", "--repo", "devops-agents", "--dry-run"]) == 0
    assert "repo: devops-agents" in capsys.readouterr().out


def test_cli_plan_rejects_other_projects_and_unknown_repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root = _scan_root(tmp_path)
    assert main(["--root", str(root), "tickets", "plan", "--key", "OTHER-1", "--dry-run"]) == 2
    assert "not in project ECOPFM" in capsys.readouterr().err
    _patch_jira(monkeypatch, {"/remotelink": [], "/issue/ECOPFM-7": _issue("ECOPFM-7")})
    assert main(["--root", str(root), "tickets", "plan", "--key", "ECOPFM-7", "--repo", "nope", "--dry-run"]) == 2
    assert "unknown repository" in capsys.readouterr().err


def test_cli_plan_refuses_an_epic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    root = _scan_root(tmp_path)
    _patch_jira(monkeypatch, {"/remotelink": [], "/issue/ECOPFM-5765": _issue("ECOPFM-5765", kind="Epic", parent=None)})
    assert main(["--root", str(root), "tickets", "plan", "--key", "ECOPFM-5765", "--dry-run"]) == 2
    assert "Epics are excluded" in capsys.readouterr().err
