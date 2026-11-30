# 02 — Jira Scanner, Cursor Agent Orchestration & OpenHands Harness Loop

Tài liệu này mô tả chi tiết cách hệ thống kết hợp **Jira API**, **Cursor Agent CLI (`/Users/tank@backbase.com/.local/bin/agent`)**, và **OpenHands SDK v1.64.1** để hoàn thành vòng lặp tự động `scan -> plan -> code -> test -> review -> PR -> notify`.

---

## 1. Jira `ECOPFM` Scanner (`src/devops_agents/jira/`)

### 1.1 Truy vấn JQL chuẩn
Theo đúng yêu cầu phạm vi đã chốt:
- Chỉ scan project **`ECOPFM`**
- Chỉ lấy **`Story`**, **`Task`**, **`Sub-task`** (**loại trừ hoàn toàn `Epic`**)
- Chỉ lấy ticket được assign cho user hiện tại và còn đang mở

```text
project = ECOPFM
AND assignee = currentUser()
AND issuetype IN ("Story", "Task", "Sub-task")
AND issuetype != Epic
AND status NOT IN ("Done", "Closed", "Cancelled", "Rejected")
ORDER BY priority DESC, updated DESC
```

> Cấu hình trong `config/jira.yaml` cho phép tinh chỉnh danh sách status cần scan (ví dụ thêm `sprint in openSprints()` hoặc giới hạn theo label nếu muốn chạy canary trước).

### 1.2 Authentication cho Headless Daemon vs Interactive Session
- **Headless mode (chuẩn cho hệ thống tự vận hành / OpenHands daemon)**:
  - Dùng **Jira Cloud REST API v3** (`/rest/api/3/search/jql`, `/rest/api/3/issue/{key}`, `/rest/api/3/issue/{key}/remotelink`) với Basic Auth (`JIRA_EMAIL` + `JIRA_API_TOKEN` từ `.env` hoặc macOS Keychain, **không lưu trong git**).
  - Bổ sung bộ chuyển đổi Atlassian Document Format (ADF) -> Markdown sạch để đưa vào prompt cho Cursor & OpenHands.
- **Interactive mode (khi người dùng chạy trực tiếp từ Cursor IDE)**:
  - Có thể dùng MCP `plugin-atlassian-Atlassian` (`searchJiraIssuesUsingJql`, `getJiraIssue`), nhưng kiến trúc code chính phải chạy độc lập qua REST client để chạy được không cần UI IDE.
- **Lưu ý bảo vệ Jira**: Giai đoạn đầu chỉ **READ** từ Jira (hoặc chỉ comment link PR / kết quả nếu bật cờ `jira.post_comment: true` riêng sau này). Mặc định không tự transition status Jira bừa bãi.

---

## 2. Tích hợp Cursor Agent CLI (`src/devops_agents/cursor/`)

Từ kiểm tra trực tiếp binary `/Users/tank@backbase.com/.local/bin/agent` (version `2026.11.22-e9042b2`), Cursor CLI hỗ trợ đầy đủ chế độ headless cho automation:

### 2.1 Ba chế độ gọi Cursor CLI

#### (A) Planning Mode — Lên kế hoạch thực thi
- **Mục đích**: Đọc ticket + codebase của repo mục tiêu (và repo liên quan nếu cần qua `--add-dir`), phân tích ảnh hưởng, đưa ra kế hoạch cấu trúc.
- **Cách gọi dự kiến**:
  ```text
  agent -p --mode plan --output-format json --workspace <target_repo> --trust "<planning_prompt>"
  ```
- **Đặc điểm an toàn**: `--mode plan` là chế độ read-only của Cursor CLI (chỉ phân tích và lập kế hoạch, **không sửa file**).
- **Output bắt buộc**: Cursor CLI trả về JSON envelope; prompt yêu cầu sinh chuẩn schema `ExecutionPlan` và lưu thành:
  - `var/runs/<KEY>/<run_id>/plan.json`
  - `var/runs/<KEY>/<run_id>/plan.md`

#### (B) Coding Mode — Fix code / Tạo feature trong Isolated Worktree
- **Mục đích**: Thực thi đúng kế hoạch đã duyệt nội bộ, sửa code hoặc tạo file mới trong repo tương ứng.
- **Quản lý Git Worktree an toàn**:
  - Trước khi gọi Cursor, orchestrator chuẩn bị git worktree sạch tách biệt từ `origin/main` (hoặc `origin/<base_branch>`) tại `.worktrees/<KEY>/<repo_name>` với nhánh `auto/ecopfm-<id>-<slug>` (hoặc tận dụng flag `-w <name> --worktree-base main` của `agent` CLI kèm kiểm tra `vcs.py`).
  - **Không bao giờ** cho Cursor CLI chạy trực tiếp trên thư mục checkout chính nơi người dùng đang code dở!
- **Cách gọi dự kiến**:
  ```text
  agent -p --output-format json --workspace <isolated_worktree_path> --force --trust "<coding_prompt>"
  ```
- **Ràng buộc trong Coding Prompt**:
  - Tuân thủ `CLAUDE.md` / `AGENTS.md` / `.cursor/rules` của repo mục tiêu.
  - Chỉ sửa những file liên quan trực tiếp đến ticket (surgical changes).
  - Không chạy lệnh `git push`, `gh pr merge`, `kubectl apply` bên trong Cursor session — việc commit/push/tạo PR do OpenHands / orchestrator `git_pr_tool` kiểm soát qua `policy.py`!

#### (C) Review Mode — Đánh giá độc lập diff vừa tạo
- **Mục đích**: Thực hiện bước *"Chạy Agent để review các code vừa được tạo nếu có"* bằng một phiên hoàn toàn tách biệt (fresh context, không dùng lại session chat đã viết code để tránh thiên vị xác nhận).
- **Đầu vào cho Reviewer**:
  - Tóm tắt yêu cầu Jira (`Acceptance Criteria`, `Description`)
  - `git diff origin/main...HEAD` và danh sách file đã thay đổi
  - Kết quả chạy test/linter cục bộ
  - Tiêu chuẩn của repo (`CLAUDE.md`, `CODEOWNERS`, Terraform/Helm/Python best practices)
- **Cách gọi dự kiến**:
  ```text
  agent -p --mode ask --output-format json --workspace <isolated_worktree_path> --trust "<review_prompt>"
  ```
  (`--mode ask` là read-only Q&A/analysis mode, đảm bảo Reviewer không tự ý sửa code khi đang chấm điểm).
- **Output bắt buộc**: `ReviewReport` JSON (`passed`, `findings[]` với `severity`, `blocking`, `file`, `line`, `message`, `suggested_fix`).

---

## 3. Thiết kế OpenHands Harness Loop (`src/devops_agents/harness/`)

OpenHands SDK (`openhands-sdk==1.64.1`, `openhands-tools==1.64.1`) đóng vai trò **Harness Control Plane** vận hành vòng lặp `code -> test -> verify -> notify`.

### 3.1 Cách sử dụng các API thực tế của OpenHands SDK v1.64.1

1. **`Agent` & `LLM` + `LLMSummarizingCondenser`**:
   - Khởi tạo `LLM(...)` (giữ cách đọc `LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL` tương thích `src/devops_agents/tools/sdk.py`).
   - Gắn `LLMSummarizingCondenser` vào `Agent(condenser=...)` để tránh tràn context window khi vòng lặp test-fix-review chạy nhiều lượt.
2. **`Conversation` với Persistence & Safety Limits**:
   - `persistence_dir = repo_root / "var" / "openhands" / ticket_key / run_id` — giúp tạm dừng tại điểm chờ Slack Approval và resume hoặc audit lại toàn bộ event log.
   - `max_iteration_per_run` (VD: `40`) và `max_budget_per_run` (VD: `$3.00` mỗi ticket) để chặn vòng lặp đốt token vô hạn.
   - `stuck_detection=True` (có sẵn trong `Conversation`) để phát hiện agent lặp lại cùng một hành động lỗi.
   - Gắn `EnsembleSecurityAnalyzer([PolicyRailSecurityAnalyzer(), PatternSecurityAnalyzer()])` tương tự `sdk.py` hiện tại.
3. **Custom OpenHands `ToolDefinition`s đăng ký qua `register_tool()`**:
   Thay vì giao cho LLM shell tự do (`TerminalTool` trần trụi có thể lách `policy.py`), Harness Agent chỉ được cấp tập tool hẹp và có kiểm soát:

| Tool Name | Action / Responsibility | Bảo vệ bởi Policy |
|---|---|---|
| `cursor_plan` | Chạy `agent -p --mode plan` trên target repo(s) | Read-only, timeout cứng (VD: 180s) |
| `cursor_code` | Chạy `agent -p` trên isolated worktree với plan + feedback | Chỉ ghi trong `.worktrees/<KEY>/`, cấm chạm `.git/hooks` hay `main` |
| `repo_test` | Chạy bộ test/linter khai báo sẵn trong `config/repos.yaml` | Whitelist command theo repo registry, không chạy shell tự do |
| `cursor_review` | Chạy `agent -p --mode ask` review diff vừa sinh | Read-only, fresh session |
| `git_commit_pr` | Stage, commit trên branch `auto/ecopfm-*`, push branch, `gh pr create` | Qua `policy.py`: cấm push `main`, cấm `--force`, cấm `gh pr merge` |
| `slack_notify` | Gửi thông báo Plan/PR/Summary qua Slack Bot Socket Mode | Redact secret trước khi gửi |
| `cluster_validate` | Chạy preflight + `checklist.py` + `run-tests.sh`/`gct` trên `beta-dev`/`delta-test` | **Bắt buộc kiểm tra `ApprovalRecord` hợp lệ** trước khi chạy |
| `wiki_curate` | Ghi immutable `sources/tickets/` + update `wiki/tickets/`, `index.md`, `log.md`, mở wiki PR | Tái sử dụng invariant từ `curator.py` & `lint_wiki.py` |

### 3.2 Vòng lặp Iterative Harness (`code -> test -> verify -> review -> notify`)

```mermaid
flowchart LR
    START([ExecutionPlan Ready]) --> CODE[Step 1: cursor_code<br/>in isolated worktree]
    CODE --> TEST[Step 2: repo_test<br/>pytest / tofu fmt / helm lint]
    TEST -->|Fail| CHECK1{attempt < max_iter?}
    TEST -->|Pass| REV[Step 3: cursor_review<br/>Independent diff review]
    REV -->|Blocking Findings| CHECK2{attempt < max_iter?}
    REV -->|Pass| VERIFY[Step 4: Deterministic Gate<br/>git status clean, diff non-empty,<br/>branch != main, secret scan]
    CHECK1 -->|Yes: truyền test stderr| CODE
    CHECK2 -->|Yes: truyền review findings| CODE
    CHECK1 -->|No| ESC[Escalate to Slack]
    CHECK2 -->|No| ESC
    VERIFY -->|Pass| PR[Step 5: git_commit_pr<br/>Commit + Push + Open PR]
    PR --> NOTIFY[Step 6: slack_notify<br/>Plan + PR + Review + Approve Buttons]
```

### 3.3 Sử dụng `CriticBase` (`openhands.sdk.critic`) làm Verification Gate
Trong OpenHands SDK v1.64.1 đã có sẵn module `openhands.sdk.critic` (`CriticBase`, `CriticResult`, `IterativeRefinementConfig`). Kế hoạch đề xuất triển khai một `TicketHarnessCritic(CriticBase)` **mang tính xác định (deterministic)** kiểm tra 4 điều kiện trước khi cho phép OpenHands kết thúc vòng code/verify:
1. Có ít nhất 1 thay đổi hợp lệ trong worktree (hoặc `requires_code_change == False` nếu là ticket chỉ phân tích).
2. `repo_test` pass 100% ở lần chạy mới nhất tương ứng với `HEAD` hiện tại của worktree.
3. `cursor_review` đạt `passed == True` (0 blocking findings) cho đúng `git diff` mới nhất.
4. Secret scan (regex kiểm tra token/password/key) trên diff trả về sạch 100%.

Nếu thiếu bất kỳ điều kiện nào, Critic trả về `CriticResult(score=0.0, message=...)` buộc vòng lặp tiếp tục sửa cho đến khi pass hoặc chạm ngưỡng `max_iterations` (mặc định: 3 vòng).

---

## 4. Xử lý các tình huống biên (Edge Cases)

1. **Ticket có nhiều repo phụ thuộc (Multi-repo)**:
   - VD: Một ticket `ECOPFM` sửa module trong `gc-infra` và bật biến mới trong `gc-infra-config`.
   - Giải pháp: `ExecutionPlan.targets` là danh sách có thứ tự (`order`). Mỗi repo có worktree riêng, PR riêng nhưng liên kết chéo nhau trong PR body (`Related PR: ...`) và gom chung vào **1 Slack Approval Message** theo `ticket_key`.
2. **Ticket không cần sửa code (Investigation / Documentation / Access guidance)**:
   - Nếu Cursor Plan xác định `requires_code_change = false`, bỏ qua bước `cursor_code`/`gh pr create`, xuất `plan.md` / `analysis.md` và gửi thẳng lên Slack để user xem xét, rồi log lại vào Wiki.
3. **Ticket mô tả mơ hồ hoặc thiếu Acceptance Criteria**:
   - Planner đặt `confidence = low` và điền `assumptions_and_gaps`. Harness **không tự bịa code**, chuyển thẳng sang thông báo Slack nêu rõ thông tin đang thiếu để user bổ sung trên Jira hoặc hướng dẫn qua nút `Request Revisions`.
4. **Hàng đợi & Đồng thời (Concurrency)**:
   - Mỗi ticket chạy tuần tự qua worker queue (hoặc tối đa 1-2 worker với file lock theo `repo_slug` + worktree riêng biệt), tránh 2 ticket cùng lúc tranh chấp `git fetch` hoặc kubeconfig context trên máy local.
