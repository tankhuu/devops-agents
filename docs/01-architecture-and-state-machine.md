# 01 — System Architecture, Data Models & State Machine

Tài liệu này định nghĩa cấu trúc module, hợp đồng dữ liệu (data contracts), state machine cho từng Jira ticket, và cơ chế ánh xạ từ Jira `ECOPFM` sang các repository local.

---

## 1. Nguyên tắc thiết kế (Design Invariants)

Kế thừa triết lý của `devops-agents` và `CLAUDE.md`:

1. **Deterministic Outer State Machine, LLM Inside Bounded Steps**: OpenHands và Cursor Agent chỉ thực thi bên trong các bước đã định nghĩa ranh giới rõ ràng (`plan`, `code`, `review`, `curate`). Toàn bộ chuyển trạng thái, lưu state, gating phê duyệt, tạo PR và chạy script cluster đều do Python orchestrator kiểm soát tường minh.
2. **Zero Silent Side-Effects (`--dry-run` mặc định)**: Chế độ mặc định không push branch, không mở PR thật, không gửi Slack approve request thật, không chạy test tạo resource trên cluster nếu không truyền `--apply` (hoặc cấu hình daemon production).
3. **Human Gate trước khi đụng Cluster & Merge PR**:
   - Không bao giờ tự động chạy `gh pr merge`.
   - Không bao giờ chạy validation test suite lên `beta-dev` / `delta-test` khi chưa có bản ghi `ApprovalRecord` hợp lệ từ Slack.
4. **Không phá vỡ luồng Incident hiện có**: Tất cả CLI cũ (`runtimes`, `check`, `incident`, `ingest`, `lint-wiki`, `agent`) và `tests/test_system.py` phải tiếp tục pass 100%.

---

## 2. Cấu trúc thư mục mở rộng (Target Layout)

```text
devops-agents/
├── config/                          # [NEW] Cấu hình cho hệ thống Jira + Slack + Repo map
│   ├── jira.yaml                    # Project=ECOPFM, JQL filter, poll interval, status mapping
│   ├── repos.yaml                   # Mapping keyword/component/label -> local repo paths & test commands
│   └── slack.yaml                   # Channel ID, allowed approver Slack user IDs, thread policy
├── runtimes/
│   ├── rndclo-dev.yaml              # Existing (enabled: true)
│   ├── beta-dev.yaml                # [NEW] aks-beta-dev, ENV=dev, validation profile
│   └── delta-test.yaml              # [NEW] aks-delta-test, ENV=test, validation profile
├── sources/
│   ├── health/                      # Existing (immutable daily snapshots)
│   ├── incidents/                   # Existing (immutable incident records)
│   └── tickets/                     # [NEW] Immutable per-run ticket records (write-once)
├── wiki/
│   ├── SCHEMA.md                    # Update schema bổ sung ticket source & wiki/tickets/
│   ├── index.md                     # Auto-updated by curator
│   ├── log.md                       # Auto-updated by curator
│   ├── runbooks/                    # Existing
│   ├── symptoms/                    # Existing
│   └── tickets/                     # [NEW] Living summary page per ECOPFM ticket
├── var/                             # Git-ignored runtime state
│   ├── incidents/                   # Existing
│   ├── tickets/                     # [NEW] Per-ticket state machine snapshots (ECOPFM-xxxx.json)
│   ├── runs/                        # [NEW] Artifacts per run (plans, diffs, reviews, junit, logs)
│   └── openhands/                   # [NEW] OpenHands persistence_dir cho resume & audit
└── src/devops_agents/
    ├── ...                          # Existing modules giữ nguyên hợp đồng
    ├── jira/                        # [NEW] Jira REST v3 client, JQL scanner, dedup filter
    ├── cursor/                      # [NEW] Wrapper gọi Cursor CLI (`agent -p`), worktree manager
    ├── harness/                     # [NEW] OpenHands SDK harness loop, critic, custom tools
    ├── slack/                       # [NEW] Slack Socket Mode bot, Block Kit builder, approval store
    ├── validation/                  # [NEW] Validation runner cho beta-dev & delta-test
    └── ticket_orchestrator.py       # [NEW] Deterministic state machine cho TicketWorkItem
```

---

## 3. Data Models (Hợp đồng dữ liệu)

Các dataclass bất biến / serializable JSON (đặt trong `src/devops_agents/ticket_models.py` hoặc mở rộng `models.py`):

### 3.1 `JiraTicket`
- `key: str` — VD: `"ECOPFM-6067"`
- `issue_type: Literal["Story", "Task", "Sub-task"]` — Bắt buộc validate không bao giờ nhận `"Epic"`
- `summary: str`
- `description: str` — Text đã chuẩn hóa từ ADF (Atlassian Document Format)
- `status: str` — VD: `"To Do"`, `"In Progress"`
- `priority: str`
- `assignee_account_id: str`
- `labels: tuple[str, ...]`
- `components: tuple[str, ...]`
- `parent_key: str | None` — Nếu là `Sub-task`, giữ link tới `Story`/`Task`/`Epic` cha để lấy thêm ngữ cảnh read-only
- `remote_links: tuple[str, ...]` — Các link GitHub PR / Confluence phát hiện trong description hoặc Jira remote links
- `updated_at: str` — ISO timestamp dùng cho idempotency check (tránh xử lý lại cùng snapshot nếu ticket không đổi)

### 3.2 `RepoTarget` & `ExecutionPlan`
- `RepoTarget`:
  - `name: str` — VD: `"gc-infra-config"`
  - `slug: str` — VD: `"backbase-grand-central/gc-infra-config"`
  - `local_path: Path` — VD: `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-infra-config`
  - `base_branch: str` — `"main"`
  - `test_commands: tuple[str, ...]` — VD: `("terraform fmt -check -recursive",)` hoặc `("uv run pytest",)`
  - `cluster_relevant: bool` — Có cần validate trên `beta-dev` / `delta-test` không
- `ExecutionPlan`:
  - `ticket_key: str`
  - `requires_code_change: bool` — Phân biệt ticket cần sửa code/config vs ticket chỉ điều tra/tài liệu
  - `targets: tuple[RepoTarget, ...]`
  - `steps: tuple[PlanStep, ...]` — Từng bước rõ ràng, file dự kiến chạm tới
  - `acceptance_checks: tuple[str, ...]` — Tiêu chí kiểm chứng (local + cluster)
  - `validation_clusters: tuple[Literal["beta-dev", "delta-test"], ...]`
  - `risk_level: Literal["low", "medium", "high"]`
  - `assumptions_and_gaps: tuple[str, ...]` — Nếu thiếu thông tin phải báo rõ thay vì đoán mò
  - `plan_markdown_path: str`

### 3.3 `CodeChangeResult` & `ReviewReport`
- `CodeChangeResult`:
  - `repo_name: str`
  - `worktree_path: str`
  - `branch_name: str` — Quy ước: `auto/ecopfm-<id>-<slug>`
  - `commit_shas: tuple[str, ...]`
  - `changed_files: tuple[str, ...]`
  - `local_test_passed: bool`
  - `local_test_summary: str`
  - `pr_url: str | None`
  - `pr_number: int | None`
- `ReviewFinding`:
  - `severity: Literal["critical", "high", "medium", "low"]`
  - `blocking: bool`
  - `file: str`
  - `line: int | None`
  - `message: str`
  - `suggested_fix: str`
- `ReviewReport`:
  - `passed: bool` — Chỉ `True` khi không có finding nào `blocking=True`
  - `reviewer_engine: str` — `"cursor-cli-review"`
  - `findings: tuple[ReviewFinding, ...]`
  - `summary: str`

### 3.4 `ApprovalRecord` & `ValidationReport`
- `ApprovalRecord`:
  - `approval_id: str` — UUID/hash gắn với `ticket_key + run_id + pr_head_sha` (đổi commit là vô hiệu approval cũ!)
  - `decision: Literal["approved_all", "approved_beta_dev", "approved_delta_test", "revise_requested", "rejected"]`
  - `approved_by_slack_user: str`
  - `approved_at: str`
  - `slack_channel: str`
  - `slack_thread_ts: str`
  - `revision_feedback: str | None`
- `ClusterValidationResult`:
  - `cluster: Literal["beta-dev", "delta-test"]`
  - `mode: Literal["pre_merge", "post_merge"]`
  - `kubeconfig_ok: bool`
  - `health_findings_count: int`
  - `argocd_sync_status: str | None`
  - `test_suite_executed: bool`
  - `test_suite_passed: bool | None`
  - `junit_report_path: str | None`
  - `summary: str`
- `ValidationReport`:
  - `run_id: str`
  - `clusters: tuple[ClusterValidationResult, ...]`
  - `overall_passed: bool`
  - `artifact_dir: str`

---

## 4. State Machine cho `TicketWorkItem`

Mọi bước chuyển trạng thái đều được kiểm tra qua bảng cạnh hợp lệ (`TICKET_EDGES`), tương tự `INCIDENT_EDGES` trong `src/devops_agents/models.py`:

```mermaid
stateDiagram-v2
    [*] --> discovered: Jira scan matches Story/Task/Sub-task
    discovered --> planning: Start Cursor Plan
    planning --> planned: Plan JSON/MD valid
    planning --> failed: Plan error / Ambiguous ticket
    failed --> summarizing: Notify Slack, then log to wiki

    planned --> coding: requires_code_change=true
    planned --> awaiting_approval: requires_code_change=false (plan-only)

    coding --> testing: Cursor CLI finished edits
    testing --> reviewing: Local tests/lint passed
    testing --> coding: Test failed & retry < max_iter
    testing --> escalated: Max retries exceeded

    reviewing --> pr_opened: Review passed (no blocking)
    reviewing --> coding: Blocking review finding & retry < max_iter
    reviewing --> escalated: Max retries exceeded

    pr_opened --> awaiting_approval: Notify Slack (Block Kit)
    awaiting_approval --> coding: Slack "Request Revisions"
    awaiting_approval --> rejected: Slack "Reject"
    awaiting_approval --> validating: Slack "Approve" + valid token

    validating --> validated: beta-dev & delta-test checks passed
    validating --> validation_failed: Health/gct test failed

    validated --> summarizing: Save artifacts + Slack thread summary
    validation_failed --> summarizing: Save artifacts + Slack failure summary
    escalated --> summarizing: Notify Slack escalation
    rejected --> summarizing: Notify Slack rejected

    summarizing --> wiki_proposed: Curator updates sources/ + wiki/tickets/ + PR
    wiki_proposed --> [*]
```

### Quy tắc bất biến của State Machine
- **Idempotency theo `(ticket_key, ticket_updated_at)`**: Nếu một ticket đã có `TicketWorkItem` đang ở `awaiting_approval` hoặc đã `wiki_proposed` với cùng `ticket_updated_at` và cùng tập PR commit SHA, lần scan tiếp theo sẽ **skip** (không spam Slack hay tạo lại PR).
- **Revision Loop reset Approval**: Khi user bấm `Request Revisions` trên Slack và nhập feedback, state chuyển từ `awaiting_approval` -> `coding`, OpenHands chạy lại vòng `code -> test -> review`, push commit mới lên cùng PR branch, tạo `approval_id` mới gắn với `head_sha` mới, rồi mới chuyển lại `awaiting_approval`.
- **Approval Binding**: Khi chạy validation, hệ thống bắt buộc kiểm tra `approval.pr_head_sha == current_pr_head_sha` (nếu PR vừa bị sửa thủ công hay tự động sau khi approve thì phải xin approve lại).

---

## 5. Cơ chế ánh xạ Ticket `ECOPFM` -> Local Repositories (`config/repos.yaml`)

Do team Platform & Infrastructure làm việc trên nhiều repo dưới `~/Backbase/GitHub/`, hệ thống dùng bảng registry khai báo tường minh trong `config/repos.yaml` thay vì tự đoán đường dẫn:

| Pattern / Keyword / Component trong Jira | Repo Slug | Local Path (dự kiến) | Test / Lint mặc định | Cluster Validate |
|---|---|---|---|---|
| `gc-infra-config`, `beta`, `delta`, `tfvars`, `tier_test` | `backbase-grand-central/gc-infra-config` | `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-infra-config` | `pre-commit` / `tofu fmt -check` / `bash -n run-tests.sh` | `beta-dev`, `delta-test` |
| `gc-infra`, `mh/`, `terraform`, `module`, `knative`, `cilium`, `argocd` | `backbase-grand-central/gc-infra` | `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-infra` | `tofu fmt -check`, `tflint`, `pytest` (nếu có) | `beta-dev`, `delta-test` |
| `gc-bootstrap-config`, `bootstrap` | `backbase-grand-central/gc-bootstrap-config` | `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-bootstrap-config` | `tofu fmt -check`, JSON schema lint | Tuỳ phạm vi |
| `gc-platform-tests`, `gct`, `behave`, `kyverno test` | `backbase-grand-central/gc-platform-tests` | `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-platform-tests` | `uv run pytest`, `ruff check` | `beta-dev`, `delta-test` |
| `gc-platform-ops-agent`, `opsagent` | `backbase-grand-central/gc-platform-ops-agent` | `~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-platform-ops-agent` | `uv run pytest` | `beta-dev` |
| `bb-ecos-core`, `bb-ecos-agbs` | `agentic-banking/bb-ecos-*` | `~/Backbase/GitHub/agentic-banking/bb-ecos-*` | Repo-specific test cmd | Theo runtime |
| `devops-agents` | `tankhuu/devops-agents` | `~/Backbase/GitHub/tankhuu/devops-agents` | `uv run pytest`, `uv run devops-agents lint-wiki` | `rndclo-dev` / `beta-dev` |

### Thuật toán Resolve Repo (Deterministic -> LLM Fallback)
1. **Explicit link / mention**: Quét regex URL GitHub hoặc tên repo trong `description`, `components`, `labels`, `remote_links` của ticket.
2. **Registry keyword scoring**: Đối chiếu với `config/repos.yaml`.
3. **Ambiguity Guard**: Nếu `score` có nhiều repo ngang nhau hoặc không match repo nào trong registry, Planner Agent được phép **read-only inspect** tối đa N repo ứng viên (`--add-dir`), và nếu vẫn không chắc chắn thì đánh dấu `assumptions_and_gaps` + gửi Slack hỏi thay vì sửa nhầm repo!
