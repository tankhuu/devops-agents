# 05 — Phased Implementation Roadmap, Environment Setup & Testing Plan

Tài liệu này chia nhỏ việc xây dựng hệ thống thành từng phase rõ ràng, có tiêu chí nghiệm thu kiểm chứng được cho mỗi phase trước khi chuyển tiếp.

---

## 1. Điều kiện tiên quyết về Môi trường & Credentials (Phase 0)

Trước khi viết code phase đầu tiên, cần chuẩn bị và kiểm tra các thành phần ngoài repo:

| Thành phần | Mục đích | Cách kiểm tra / Thiết lập |
|---|---|---|
| **Python & `uv`** | Runtime & dependencies của `devops-agents` | Đã có Python 3.12 + `openhands-sdk>=1.64.1` + `openhands-tools>=1.64.1`. Khi implement sẽ thêm `httpx`, `slack-bolt` vào `pyproject.toml`. |
| **LLM Credentials** | Chạy OpenHands SDK (`Agent`, `LLMSummarizingCondenser`) | Biến môi trường `LLM_MODEL`, `LLM_API_KEY` (và `LLM_BASE_URL` nếu dùng proxy/Azure/LiteLLM). |
| **Cursor Agent CLI** | Chạy Plan / Code / Review headless | Đã có `/Users/tank@backbase.com/.local/bin/agent` (`2026.11.22-e9042b2`). Kiểm tra đăng nhập bằng `agent status`. |
| **Jira API Credentials** | Scan `ECOPFM` headless không cần UI IDE | Biến `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` (tạo Atlassian API Token có quyền read Jira + xem remote links). |
| **GitHub CLI (`gh`)** | Tạo PR, đọc `gh pr checks`, đọc trạng thái merge | Kiểm tra `gh auth status` có quyền trên org `backbase-grand-central` và `tankhuu`. |
| **Slack App (Socket Mode)** | Gửi review card, nhận Approve/Revise/Reject | Tạo Slack App nội bộ: bật Socket Mode, cấp `SLACK_BOT_TOKEN` (`xoxb-...`), `SLACK_APP_TOKEN` (`xapp-...`), `SLACK_CHANNEL_ID`, `SLACK_ALLOWED_USER_IDS`. |
| **Cluster Validation (`beta-dev`, `delta-test`)** | Chạy `checklist.py` & `run-tests.sh` (`gct`) | Đã có `~/.kube/beta/dev`, `~/.kube/delta/test`, Homebrew Bash (`/opt/homebrew/bin/bash`), `gc-platform-tests` (`gct`), `gc-infra-config`. Yêu cầu bật Backbase VPN khi chạy validation. |

> Toàn bộ secrets lưu trong `.env` (đã nằm trong `.gitignore`) hoặc macOS Keychain, đi kèm file `.env.example` chỉ chứa tên biến mẫu.

---

## 2. Lộ trình triển khai theo Phases

### Phase 1 — Config, Data Models, State Machine & Security Foundation
> **Trạng thái: ĐÃ HOÀN THÀNH** (108 test pass: 30 cũ + 78 mới). Khác với dự kiến ban đầu:
> - `runtimes/beta-dev.yaml`, `runtimes/delta-test.yaml` đặt `enabled: false` (không phải `true`) vì test hiện có khẳng định chỉ `rndclo-dev` được bật. `namespace: grandcentral` và `grafana_url` (placeholder) **chưa xác minh**; Phase 5 phải xác nhận và bật runtime.
> - `config/slack.yaml` để trống `channel_id` và `allowed_approver_user_ids`; danh sách rỗng = không ai approve được. Cần điền trước Phase 4.
> - Thêm cạnh `failed -> summarizing` vào state machine để ticket lập kế hoạch lỗi vẫn được báo Slack và ghi wiki.
> - Policy chỉ thêm hàm mới (`assert_validation_cluster`, `assert_auto_branch`, `assert_inside_worktree`); các rule cũ không đổi.
> - Chưa có `.env.example` (chưa có code đọc biến môi trường mới); sẽ thêm ở Phase 2/4 cùng code dùng chúng.

- **Mục tiêu**: Thiết lập khung xương dữ liệu và hợp đồng an toàn trước khi nối AI hay API ngoài.
- **Files dự kiến tạo/sửa**:
  - `config/jira.yaml`, `config/repos.yaml`, `config/slack.yaml`
  - `runtimes/beta-dev.yaml`, `runtimes/delta-test.yaml`
  - `src/devops_agents/ticket_models.py` (`JiraTicket`, `ExecutionPlan`, `ReviewReport`, `ApprovalRecord`, `ValidationReport`, `TicketWorkItem` + `TICKET_EDGES`)
  - `src/devops_agents/ticket_store.py` (lưu `var/tickets/<KEY>.json` & `var/runs/<KEY>/<run_id>/`)
  - `src/devops_agents/redact.py` (secret redaction filter)
  - Mở rộng `src/devops_agents/policy.py` (worktree guard, `beta-dev`/`delta-test` validation allowlist)
- **Tiêu chí nghiệm thu (Verify)**:
  - `uv run pytest` pass toàn bộ 30 test cũ + unit tests mới cho state transitions, approval hash binding, repo mapping, secret redaction và policy blocks.

### Phase 2 — Jira `ECOPFM` Scanner & Cursor CLI Bridge (Plan-Only & Review Dry-Run)
> **Trạng thái: ĐÃ HOÀN THÀNH, ĐÃ CHẠY THẬT** (188 test pass; `tickets scan` và `tickets plan` đã chạy trên ECOPFM thật; Cursor CLI đã `agent login`). Chi tiết: `wiki/services/devops-agents.md`. Ghi chú:
> - Loại ticket thật trên Jira là `Sub-Task` (không phải `Sub-task`); Phase 1 từng từ chối nhầm → đã sửa bằng so khớp không phân biệt hoa thường (`canonical_issue_type`), vẫn từ chối `Epic`/`Bug`.
> - Chưa chạy được `tickets scan`/`tickets plan` thật: môi trường chưa có `JIRA_BASE_URL`/`JIRA_EMAIL`/`JIRA_API_TOKEN`, và Cursor CLI chưa đăng nhập (`agent -p` trả "Authentication required" dù `agent status` báo đã login). Cần `agent login` hoặc `CURSOR_API_KEY`.
> - Định dạng JSON output của `agent -p` được parse theo tài liệu (`{"type":"result","is_error":...,"result":"..."}`), **chưa bắt được từ bản chạy thật**. Fixture trong test là tổng hợp, không chép nội dung ticket nội bộ.
> - `tickets scan` hoàn toàn read-only (không lưu state, để ticket không bị `should_skip` che mất). `tickets plan` lưu state `planning → planned|failed`, luôn dọn worktree; ticket đã có run phải dùng `--force` để chạy lại.
> - Worktree là `--detach` tại `origin/<base_branch>` (có `git fetch` trừ khi `--no-fetch`), nên kế hoạch dựa trên code mới nhất chứ không phải checkout đang sửa dở của bạn. Policy cho phép thêm `git fetch` và `git worktree add|remove|prune|list` (không `--force`).
> - Chưa làm phần "review dry-run" của tiêu đề phase; thuộc Phase 3 cùng reviewer agent.
- **Mục tiêu**: Quét đúng ticket `ECOPFM` được assign cho mình (bỏ `Epic`), gọi Cursor CLI sinh `plan.json` / `plan.md` hoàn toàn ở chế độ `--mode plan`.
- **Files dự kiến tạo/sửa**:
  - `src/devops_agents/jira/client.py` (REST API v3 + ADF -> Markdown converter)
  - `src/devops_agents/jira/scanner.py` (JQL `project = ECOPFM`, lọc type != Epic, dedup với `ticket_store`)
  - `src/devops_agents/cursor/runner.py` (subprocess wrapper cho `agent -p`, parse JSON output, timeout handling)
  - `src/devops_agents/cursor/worktree.py` (tạo/dọn isolated worktree `.worktrees/<KEY>/<repo>/`, đảm bảo không chạm checkout chính)
  - CLI command: `devops-agents tickets scan`, `devops-agents tickets plan --key ECOPFM-XXXX`
- **Tiêu chí nghiệm thu (Verify)**:
  - Contract tests với mock Jira payload kiểm chứng JQL filter không lấy `Epic`, lấy đúng `Story`/`Task`/`Sub-task`.
  - Chạy thử `tickets scan` (read-only) trên `ECOPFM` thật và `tickets plan --dry-run` sinh `plan.json` hợp lệ.

### Phase 3 — OpenHands Harness Loop (`code -> test -> review -> PR`)
> **Trạng thái: CODE + TEST ĐÃ XONG (207 test pass). Đã dry-run thật một ticket (ECOPFM-5385, chưa `--apply`); chưa có OpenHands.** Chi tiết: `wiki/services/devops-agents.md`. Khác với kế hoạch bên dưới:
> - Vòng do Python điều khiển (`harness/loop.py`), không qua OpenHands `Conversation`. Lý do: `ticket_models` quy định orchestrator là bên đổi state; Cursor chỉ sinh text và text được kiểm tra xác định. Phần OpenHands cần `LLM_MODEL`/`LLM_API_KEY` và chưa được cấu hình.
> - Mỗi lượt: code → commit → gate (`harness/critic.py`) → test (`repo.test_commands`) → review độc lập (Cursor `--mode ask`, fail-closed) → PR nháp khi `--apply`. Tối đa `max_iterations` lượt rồi escalate.
> - Chỉ hỗ trợ ticket một repo; plan nhiều repo bị từ chối.
> - Không có `tools/multi_repo_pr.py`; PR nháp được mở qua `gh pr create --draft`.
- **Mục tiêu**: Vận hành OpenHands SDK `Conversation` + custom tools + `TicketHarnessCritic` điều phối Cursor CLI code trong worktree -> chạy test/lint local -> Cursor CLI review độc lập -> mở PR (khi `--apply`).
- **Files dự kiến tạo/sửa**:
  - `src/devops_agents/harness/tools.py` (`cursor_plan`, `cursor_code`, `repo_test`, `cursor_review`, `git_commit_pr`)
  - `src/devops_agents/harness/critic.py` (`TicketHarnessCritic` kiểm tra test + review + secret scan)
  - `src/devops_agents/harness/loop.py` (`OpenHands` `Agent` + `LLMSummarizingCondenser` + `Conversation` persistence & budget limits)
  - `src/devops_agents/tools/multi_repo_pr.py` (tạo branch `auto/ecopfm-*`, commit, push, `gh pr create` với `--draft` tuỳ chọn)
  - CLI command: `devops-agents tickets run --key ECOPFM-XXXX [--apply]`
- **Tiêu chí nghiệm thu (Verify)**:
  - Test tự động bằng fake Cursor runner & fake `gh` kiểm chứng:
    1. Test fail -> loop gửi stderr về `cursor_code` và retry thành công ở lần 2.
    2. Review blocking -> loop sửa tiếp; quá `max_iterations` thì escalate chứ không mở PR lỗi.
    3. Không bao giờ chạy `gh pr merge` hoặc push vào `main`.

### Phase 4 — Slack Bot (Socket Mode) & Interactive Approval Flow
- **Mục tiêu**: Gửi thông tin Plan, Fix, Review, PR lên Slack và lắng nghe phản hồi `Approve` / `Request Revisions` / `Reject` qua Socket Mode.
- **Files dự kiến tạo/sửa**:
  - `src/devops_agents/slack/blocks.py` (dựng Block Kit review card + Revision Modal + Thread summary)
  - `src/devops_agents/slack/bot.py` (`SocketModeHandler`, xác thực `allowed_approver_user_ids`, validate `approval_id` + `pr_head_sha`, trigger callback)
  - `src/devops_agents/harness/tools.py` (bổ sung `slack_notify` tool)
  - CLI command: `devops-agents slack-worker` (chạy lắng nghe Socket Mode)
- **Tiêu chí nghiệm thu (Verify)**:
  - Unit tests payload Block Kit + authorization rejection khi sai Slack user ID + replay button idempotency.
  - Smoke test gửi card mẫu và bấm `Approve` / `Request Revisions` trên kênh Slack test cá nhân.

### Phase 5 — `beta-dev` & `delta-test` Cluster Validation Runner & Artifact Reporting
- **Mục tiêu**: Khi có Slack `ApprovalRecord`, chạy validate trên `beta-dev` & `delta-test` (Pre-Merge vs Post-Merge), lưu artifact `var/runs/` và trả summary về thread Slack.
- **Files dự kiến tạo/sửa**:
  - `src/devops_agents/validation/preflight.py` (VPN/proxy, kubeconfig check, verify đúng context `aks-beta-dev` / `aks-delta-test`)
  - `src/devops_agents/validation/runner.py` (kết hợp `k8s.py` + `checklist.py` + gọi `/opt/homebrew/bin/bash run-tests.sh` với đúng `ENV=dev`/`ENV=test` & `TEST_NAMESPACE=gc-test`, thu thập JUnit XML)
  - `src/devops_agents/validation/report.py` (tổng hợp `ValidationReport` & ghi `var/runs/`)
  - CLI command: `devops-agents tickets validate --key ECOPFM-XXXX --run-id <id> [--mode pre_merge|post_merge]`
- **Tiêu chí nghiệm thu (Verify)**:
  - Unit tests đảm bảo không thể chạy validate nếu thiếu `ApprovalRecord` hoặc `pr_head_sha` không khớp.
  - Kiểm chứng argv của `run-tests.sh` luôn truyền `ENV=dev` cho `beta-dev`, `ENV=test` cho `delta-test`, `TEST_NAMESPACE=gc-test`.
  - Chạy live read-only + `gct` canary trên `beta-dev` và `delta-test` (khi bật VPN) và xác nhận summary đổ đúng vào Slack thread.

### Phase 6 — Karpathy Wiki Curator & Autonomous Loop Daemon
- **Mục tiêu**: Ghi log toàn bộ ticket, thay đổi và kết quả validation vào `devops-agents/wiki/` qua Curator PR; hoàn thiện chế độ chạy daemon định kỳ (`poll Jira + Socket Mode`).
- **Files dự kiến tạo/sửa**:
  - `wiki/SCHEMA.md` (cập nhật đặc tả `sources/tickets/` và `wiki/tickets/`)
  - `src/devops_agents/lint_wiki.py` (thêm `"tickets"` vào `PAGE_DIRS`, validate sources của trang ticket)
  - `src/devops_agents/ticket_curator.py` (tạo immutable `sources/tickets/<KEY>-<date>-<run>.md`, cập nhật `wiki/tickets/<KEY>.md`, `wiki/index.md`, `wiki/log.md`, mở curator PR)
  - CLI command: `devops-agents daemon` (kết hợp Jira poller + worker queue + Slack Socket Mode)
- **Tiêu chí nghiệm thu (Verify)**:
  - `uv run devops-agents lint-wiki` trả về `wiki ok` (0 errors).
  - Test E2E hoàn chỉnh trên 1 ticket giả lập hoặc ticket sandbox `ECOPFM` ở chế độ `--dry-run` và 1 ticket canary thực tế.

---

## 3. Chiến lược Testing tổng thể

| Tầng Test | Phương pháp | Mục tiêu |
|---|---|---|
| **Unit Tests (`pytest`)** | Mock toàn bộ Jira HTTP, Cursor CLI subprocess, `gh` CLI, Slack SDK, `kubectl` | Kiểm tra state machine, policy rails, JQL/ADF parser, `ENV=dev`/`test` mapping, redaction, wiki immutability |
| **Contract Tests** | Fixture JSON thật từ Jira API v3, `agent --output-format json`, `gct` JUnit XML | Đảm bảo không vỡ khi parse response thật từ các công cụ ngoài |
| **Dry-Run E2E** | `devops-agents tickets run --key ECOPFM-XXXX` (không `--apply`) | Chạy thật Jira Read + Cursor Plan/Code/Review trong worktree tạm + OpenHands loop mà không push PR thật hay notify channel team |
| **Canary Live Run** | 1 ticket nhỏ thuộc `devops-agents` hoặc `gc-infra-config` (`beta-dev`) gửi vào DM Slack cá nhân | Kiểm chứng end-to-end từ Jira -> PR -> Slack Approve -> `beta-dev`/`delta-test` -> Wiki PR |

---

## 4. Bảng Rủi ro & Cách giảm thiểu (Risk Register)

| Rủi ro | Mức độ | Biện pháp giảm thiểu |
|---|---|---|
| **Cursor CLI / OpenHands loop sửa sai repo hoặc hiểu sai ticket `ECOPFM` phức tạp** | Cao | Bắt buộc có bước Plan riêng (`--mode plan`), kiểm tra `RepoTarget` theo `config/repos.yaml`, nếu mơ hồ thì pause báo Slack; Review Agent độc lập chấm diff trước khi tạo PR; mọi PR chỉ mở chứ không tự merge. |
| **Chạy `run-tests.sh` trên `beta-dev` bị nhận nhầm `ENV=test`** | Cao | Wrapper Python tự map tường minh `ENV=dev` cho `beta-dev` và `ENV=test` cho `delta-test` (không phụ thuộc mặc định của script), luôn dùng `/opt/homebrew/bin/bash`. |
| **Lệch kỳ vọng Pre-merge vs Post-merge trên `gc-infra-config`** | Trung bình | `gc-infra-config` chỉ chạy OpenTofu `apply` sau khi PR merge vào `main`. Slack card + báo cáo validation phân biệt rõ `Mode A (Pre-Merge)` và cung cấp nút `Re-validate After Merge` cho `Mode B`. |
| **kubelogin hết hạn: `kubectl` treo chờ đăng nhập device-code** (đã gặp thật trên `beta-dev` ngày 2026-11-30, in ra "To sign in, use a web browser…") | Cao | Pre-flight Phase 5 phải chạy `kubectl` với `--request-timeout` + timeout tiến trình, nhận diện chuỗi `login.microsoft.com/device` trong output và chuyển sang `paused_auth` + ping Slack, không bao giờ tự đăng nhập thay người dùng. |
| **VPN ngắt hoặc token Azure/Jira/Slack hết hạn khi chạy nền** | Trung bình | Pre-flight check trước khi vào loop nặng; lỗi auth/VPN chuyển sang trạng thái `paused_auth` và ping Slack nhắc user re-auth thay vì fail mất trạng thái. |
| **Chi phí LLM tăng cao do retry loop dài** | Trung bình | Giới hạn cứng `max_iterations = 3` (harness), `max_budget_per_run` (OpenHands `Conversation`), dùng `LLMSummarizingCondenser`, và dedup không chạy lại ticket đã xử lý khi `updated_at` không đổi. |
| **Lộ token/secret trong PR body, Slack hoặc Wiki git history** | Cao | Tầng `redact.py` lọc mọi text outbound trước khi rời máy; tuyệt đối không commit `var/` hay `.env`; `sources/tickets/` chỉ lưu bản đã redact. |
