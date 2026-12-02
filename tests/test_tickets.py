"""Phase 1: ticket models, state machine, redaction, store, config, and policy guards."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from devops_agents.policy import (
    PolicyViolation,
    assert_auto_branch,
    assert_inside_worktree,
    assert_validation_cluster,
)
from devops_agents.redact import MASK, contains_secret, redact
from devops_agents.runtime import enabled_runtimes, get_runtime
from devops_agents.ticket_config import (
    SlackConfig,
    build_jql,
    load_jira_config,
    load_repos,
    load_slack_config,
    pick_repo,
    rank_repos,
)
from devops_agents.ticket_models import (
    ApprovalRecord,
    ClusterValidationResult,
    JiraTicket,
    ReviewFinding,
    ReviewReport,
    TicketWorkItem,
    ValidationReport,
    approved_clusters,
    make_approval_id,
    new_run_id,
    should_skip,
)
from devops_agents.ticket_store import load_item, run_dir, save_item, write_artifact

ROOT = Path(__file__).resolve().parents[1]
RUN = "20261130T130000Z-a1b2c3"
SHA = "a" * 40
ALLOWED = ("U123",)


def _ticket(**changes) -> JiraTicket:
    base = dict(
        key="ECOPFM-6067",
        issue_type="Task",
        summary="Bump Knative in beta",
        description="",
        status="To Do",
        updated_at="2026-11-30T10:00:00Z",
    )
    return JiraTicket(**{**base, **changes})


def _item(state: str = "discovered") -> TicketWorkItem:
    return TicketWorkItem(ticket_key="ECOPFM-6067", run_id=RUN, ticket_updated_at="t1", state=state)


def _approval(decision: str = "approved_all", user: str = "U123", sha: str = SHA) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=make_approval_id("ECOPFM-6067", RUN, sha),
        decision=decision,
        approved_by=user,
        approved_at="2026-11-30T11:00:00Z",
        pr_head_sha=sha,
    )


# --- tickets ---------------------------------------------------------------


def test_epic_is_rejected():
    with pytest.raises(ValueError, match="Epics are excluded"):
        _ticket(issue_type="Epic")


@pytest.mark.parametrize(
    ("given", "canonical"),
    [
        ("Story", "Story"),
        ("Task", "Task"),
        ("Sub-Task", "Sub-Task"),
        ("Sub-task", "Sub-Task"),
        ("sub-task", "Sub-Task"),
        ("Tech Story", "Tech Story"),
        ("tech story", "Tech Story"),
    ],
)
def test_handled_issue_types_ignore_case(given: str, canonical: str):
    assert _ticket(issue_type=given).issue_type == canonical


@pytest.mark.parametrize("given", ["Epic", "epic", "Bug", "Subtask"])
def test_other_issue_types_are_refused(given: str):
    with pytest.raises(ValueError, match="not handled"):
        _ticket(issue_type=given)


def test_jql_has_scope_and_never_asks_for_epics():
    jql = build_jql(load_jira_config(ROOT))
    assert jql.startswith("project = ECOPFM AND assignee = currentUser()")
    assert 'issuetype IN ("Story", "Tech Story", "Task", "Sub-Task")' in jql
    assert "Epic" not in jql
    assert 'status NOT IN ("Done"' in jql


def test_jira_config_rejects_epic(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "jira.yaml").write_text("project: ECOPFM\nissue_types: [Story, Epic]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Epic"):
        load_jira_config(tmp_path)


# --- state machine ---------------------------------------------------------


def test_happy_path_reaches_the_terminal_state():
    item = _item()
    for state in ("planning", "planned", "coding", "testing", "reviewing", "pr_opened", "awaiting_approval"):
        item.transition(state)
    item.approval = _approval()
    for state in ("validating", "validated", "summarizing", "wiki_proposed"):
        item.transition(state)
    assert item.state == "wiki_proposed"


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("discovered", "coding"),
        ("planned", "validating"),
        ("coding", "pr_opened"),
        ("pr_opened", "validating"),
        ("rejected", "validating"),
        ("wiki_proposed", "planning"),
    ],
)
def test_invalid_edges_are_refused(start: str, target: str):
    with pytest.raises(ValueError, match="cannot move"):
        _item(start).transition(target)


def test_plan_only_ticket_skips_coding():
    item = _item("planned")
    item.transition("awaiting_approval")
    assert item.state == "awaiting_approval"


def test_failed_tests_retry_until_the_cap_then_escalate():
    item = _item("planned")
    item.transition("coding")
    for _ in range(item.max_iterations - 1):
        item.transition("testing")
        item.transition("coding")
    assert item.iteration == item.max_iterations
    item.transition("testing")
    with pytest.raises(ValueError, match="coding passes"):
        item.transition("coding")
    item.transition("escalated")
    item.transition("summarizing")


def test_review_findings_count_against_the_same_cap():
    item = _item("planned")
    item.transition("coding")
    item.transition("testing")
    item.transition("reviewing")
    item.transition("coding")
    assert item.iteration == 2


def test_revision_request_starts_a_new_round_and_drops_the_approval():
    item = _item("awaiting_approval")
    item.iteration = 3
    item.approval = _approval("revise_requested")
    item.transition("coding")
    assert item.iteration == 1
    assert item.approval is None


@pytest.mark.parametrize("decision", [None, "revise_requested", "rejected"])
def test_validating_needs_an_approving_decision(decision: str | None):
    item = _item("awaiting_approval")
    item.approval = _approval(decision) if decision else None
    with pytest.raises(ValueError, match="no approval"):
        item.transition("validating")


# --- approval binding ------------------------------------------------------


def test_approval_covers_the_chosen_clusters():
    for decision, clusters in (
        ("approved_all", ("beta-dev", "delta-test")),
        ("approved_beta_dev", ("beta-dev",)),
        ("approved_delta_test", ("delta-test",)),
    ):
        item = _item("awaiting_approval")
        item.approval = _approval(decision)
        assert approved_clusters(item, SHA, ALLOWED) == clusters


def test_approval_for_an_older_commit_is_refused():
    item = _item("awaiting_approval")
    item.approval = _approval()
    with pytest.raises(ValueError, match="different commit"):
        approved_clusters(item, "b" * 40, ALLOWED)


def test_approval_from_another_user_is_refused():
    item = _item("awaiting_approval")
    item.approval = _approval(user="U999")
    with pytest.raises(ValueError, match="may not approve"):
        approved_clusters(item, SHA, ALLOWED)


def test_empty_allow_list_approves_nobody():
    item = _item("awaiting_approval")
    item.approval = _approval()
    with pytest.raises(ValueError, match="may not approve"):
        approved_clusters(item, SHA, ())


def test_approval_id_from_another_run_is_refused():
    item = _item("awaiting_approval")
    forged = _approval()
    item.approval = ApprovalRecord(**{**forged.to_dict(), "approval_id": make_approval_id("ECOPFM-1", RUN, SHA)})
    with pytest.raises(ValueError, match="does not match"):
        approved_clusters(item, SHA, ALLOWED)


def test_missing_approval_is_refused():
    with pytest.raises(ValueError, match="no approval"):
        approved_clusters(_item("awaiting_approval"), SHA, ALLOWED)


# --- idempotency -----------------------------------------------------------


def test_scan_skips_open_runs_and_unchanged_finished_runs():
    ticket = _ticket(updated_at="t1")
    assert should_skip(None, ticket) is False
    assert should_skip(_item("awaiting_approval"), _ticket(updated_at="t2")) is True
    assert should_skip(_item("wiki_proposed"), ticket) is True
    assert should_skip(_item("wiki_proposed"), _ticket(updated_at="t2")) is False


# --- reports ---------------------------------------------------------------


def test_review_passes_only_without_blocking_findings():
    note = ReviewFinding(severity="low", blocking=False, file="a.tf", message="style")
    block = ReviewFinding(severity="high", blocking=True, file="a.tf", message="bad")
    assert ReviewReport(findings=(note,)).passed is True
    assert ReviewReport(findings=(note, block)).to_dict()["passed"] is False


def test_validation_needs_every_cluster_clean():
    ok = ClusterValidationResult("beta-dev", "pre_merge", True, 0, True, True)
    failed = ClusterValidationResult("delta-test", "pre_merge", True, 0, True, False)
    unhealthy = ClusterValidationResult("delta-test", "pre_merge", True, 2, False)
    assert ValidationReport(RUN, (ok,)).overall_passed is True
    assert ValidationReport(RUN, (ok, failed)).overall_passed is False
    assert ValidationReport(RUN, (ok, unhealthy)).overall_passed is False
    assert ValidationReport(RUN, ()).overall_passed is False


def test_run_id_shape():
    run_id = new_run_id(datetime(2026, 11, 30, 13, 0, 0, tzinfo=timezone.utc))
    assert run_id.startswith("20261130T130000Z-")
    assert len(run_id) == len("20261130T130000Z-a1b2c3")


# --- redaction -------------------------------------------------------------


@pytest.mark.parametrize(
    "secret",
    [
        "xoxb-1234567890-abcdefghij",
        "xapp-1-A0123456789-abcdefghij",
        "ghp_" + "a" * 36,
        "github_pat_" + "A1b2" * 10,
        "ATATT3xFfGF0" + "x" * 30,
        "AKIAABCDEFGHIJKLMNOP",
        "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIB\n-----END RSA PRIVATE KEY-----",
    ],
)
def test_known_tokens_are_masked(secret: str):
    assert contains_secret(f"see {secret} here")
    assert secret not in redact(f"see {secret} here")


def test_assignments_keep_the_name_and_hide_the_value():
    text = "password=hunter2 and api_key: abc123 and client-secret = zzz"
    out = redact(text)
    assert "hunter2" not in out and "abc123" not in out and "zzz" not in out
    assert f"password={MASK}" in out
    assert f"api_key: {MASK}" in out


def test_bearer_and_azure_strings_are_masked():
    out = redact("Authorization: Bearer abcdef123456 and AccountKey=Zm9vYmFy;Endpoint=x")
    assert "abcdef123456" not in out and "Zm9vYmFy" not in out
    assert "Authorization: Bearer" in out


def test_plain_text_is_untouched_and_redaction_is_idempotent():
    plain = "Bump Knative to 1.22.1 on delta-test (ECOPFM-5797)."
    assert redact(plain) == plain
    assert contains_secret(plain) is False
    once = redact("token=abc12345")
    assert redact(once) == once


# --- store -----------------------------------------------------------------


def test_store_round_trips_a_work_item(tmp_path: Path):
    item = _item("awaiting_approval")
    item.pr_urls.append("https://github.com/o/r/pull/1")
    item.approval = _approval()
    save_item(tmp_path, item)
    loaded = load_item(tmp_path, "ECOPFM-6067")
    assert loaded == item
    assert load_item(tmp_path, "ECOPFM-1") is None


@pytest.mark.parametrize("key", ["../etc/passwd", "ecopfm-1", "ECOPFM-1/../x", ""])
def test_store_rejects_bad_keys(tmp_path: Path, key: str):
    with pytest.raises(ValueError):
        load_item(tmp_path, key)


@pytest.mark.parametrize("name", ["../x", "a/b", ""])
def test_store_rejects_bad_artifact_names(tmp_path: Path, name: str):
    with pytest.raises(ValueError):
        write_artifact(tmp_path, "ECOPFM-6067", RUN, name, "x")


def test_store_rejects_bad_run_id(tmp_path: Path):
    with pytest.raises(ValueError):
        run_dir(tmp_path, "ECOPFM-6067", "../../x")


def test_artifacts_are_redacted_on_disk(tmp_path: Path):
    path = write_artifact(tmp_path, "ECOPFM-6067", RUN, "plan.md", "use token=abc12345 for jira")
    assert "abc12345" not in path.read_text(encoding="utf-8")
    assert path.parent == run_dir(tmp_path, "ECOPFM-6067", RUN)


# --- slack and repo config -------------------------------------------------


def test_shipped_slack_config_approves_nobody():
    assert load_slack_config(ROOT).is_authorized("U123") is False


def test_slack_allow_list():
    config = SlackConfig(channel_id="C1", allowed_approver_user_ids=("U123",))
    assert config.is_authorized("U123") and not config.is_authorized("U999")


def test_shipped_repos_load():
    repos = {repo.name: repo for repo in load_repos(ROOT)}
    assert {"gc-infra-config", "gc-infra", "devops-agents"} <= set(repos)
    assert repos["gc-infra-config"].slug == "backbase-grand-central/gc-infra-config"
    assert repos["gc-infra-config"].local_path.startswith("/")
    assert repos["devops-agents"].test_commands[0] == ("uv", "run", "pytest", "-q")


def test_duplicate_repo_names_are_refused(tmp_path: Path):
    (tmp_path / "config").mkdir()
    entry = "  - {name: a, slug: o/a, local_path: /x}\n"
    (tmp_path / "config" / "repos.yaml").write_text("repos:\n" + entry * 2, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_repos(tmp_path)


def test_ticket_maps_to_the_repo_it_names():
    repos = load_repos(ROOT)
    ticket = _ticket(summary="Bump Knative in beta", description="Edit tfvars for the beta runtime.")
    assert pick_repo(ticket, repos).name == "gc-infra-config"


def test_github_link_outranks_keywords():
    repos = load_repos(ROOT)
    ticket = _ticket(
        summary="Fix beta tfvars drift",
        description="See https://github.com/backbase-grand-central/gc-platform-tests/pull/9",
    )
    ranked = rank_repos(ticket, repos)
    assert ranked[0][0].name == "gc-platform-tests"


def test_keywords_match_whole_words_only():
    repos = load_repos(ROOT)
    assert pick_repo(_ticket(summary="Betamax review", description="alphabet"), repos) is None


def test_ties_and_no_match_return_none():
    repos = load_repos(ROOT)
    assert pick_repo(_ticket(summary="Upgrade kyverno and terraform"), repos) is None
    assert pick_repo(_ticket(summary="Write a retro", description="nothing technical"), repos) is None


# --- policy guards ---------------------------------------------------------


@pytest.mark.parametrize("name", ["beta-dev", "delta-test"])
def test_validation_clusters_allowed(name: str):
    assert_validation_cluster(name)


@pytest.mark.parametrize("name", ["tstop-prd", "agsim-prd", "beta-test", "rndclo-dev", ""])
def test_other_clusters_are_refused(name: str):
    with pytest.raises(PolicyViolation):
        assert_validation_cluster(name)


@pytest.mark.parametrize("branch", ["auto/ecopfm-6067-bump-knative", "auto/ecopfm-1-x"])
def test_agent_branches_allowed(branch: str):
    assert_auto_branch(branch)


@pytest.mark.parametrize(
    "branch",
    ["main", "master", "feature/x", "auto/ecopfm-x-slug", "auto/ecopfm-1-", "auto/ecopfm-1-A", "auto/ecopfm-1-a/../main"],
)
def test_other_branches_are_refused(branch: str):
    with pytest.raises(PolicyViolation):
        assert_auto_branch(branch)


def test_worktree_guard(tmp_path: Path):
    root = tmp_path / ".worktrees"
    inside = root / "ECOPFM-1" / "repo"
    inside.mkdir(parents=True)
    assert_inside_worktree(inside, root)
    for outside in (root, tmp_path, tmp_path / "other", root / ".." / "x", Path("/")):
        with pytest.raises(PolicyViolation):
            assert_inside_worktree(outside, root)


def test_worktree_guard_follows_symlinks(tmp_path: Path):
    root = tmp_path / ".worktrees"
    root.mkdir()
    link = root / "escape"
    link.symlink_to(tmp_path)
    with pytest.raises(PolicyViolation):
        assert_inside_worktree(link, root)


# --- runtimes --------------------------------------------------------------


def test_beta_and_delta_runtimes_load_but_stay_disabled():
    beta, delta = get_runtime("beta-dev", ROOT), get_runtime("delta-test", ROOT)
    assert (beta.installation, beta.environment, beta.enabled) == ("beta", "dev", False)
    assert (delta.installation, delta.environment, delta.enabled) == ("delta", "test", False)
    assert beta.gitops_repo == "backbase-grand-central/gc-infra-config"
    assert [runtime.id for runtime in enabled_runtimes(ROOT)] == ["rndclo-dev"]
