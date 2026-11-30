# 04 — Security Guardrails (`policy.py`) & Karpathy Wiki Curator

Tài liệu này quy định rào chắn an toàn khi trao quyền tự động hóa cho Cursor CLI + OpenHands + Cluster Validation, và thiết kế mở rộng hệ thống **Karpathy LLM Wiki** trong `devops-agents/wiki/`.

---

## 1. Security Guardrails & Mở rộng `policy.py`

### 1.1 Các bất biến bảo mật không thay đổi
Dù hệ thống được mở rộng sang Jira/Cursor/Slack/Validation, các quy tắc cốt lõi trong `src/devops_agents/policy.py` vẫn giữ nguyên hiệu lực:

1. **Cấm auto-merge PR**: `gh pr merge` và `gh pr review --approve` luôn raise `PolicyViolation`.
2. **Cấm trực tiếp sửa cluster**: `kubectl apply`, `kubectl delete`, `kubectl patch`, `kubectl edit`, `kubectl create`, `kubectl scale`, `helm upgrade/install/uninstall` từ phía LLM/OpenHands tools luôn bị chặn.
3. **Cấm force-push & cấm commit lên `main`/`master`**: `git push --force`, `git push --force-with-lease`, hoặc checkout/commit trực tiếp lên default branch luôn bị chặn.
4. **Cấm shell composition tùy tiện**: Giữ rule chặn `|`, `;`, `&&`, `||`, `$(`, `` ` ``, `>` trong các wrapper command trừ khi đi qua runner Python có kiểm soát tham số.

### 1.2 Các năng lực mới & cách kiểm soát rủi ro

| Hành động mới | Rủi ro tiềm ẩn | Cơ chế kiểm soát (Guardrails) |
|---|---|---|
| **Cursor CLI Coding (`agent -p --force`)** | Sửa nhầm repo, sửa nhầm nhánh `main`, chạy lệnh phá hoại trong repo | 1. Chỉ chạy trên **isolated git worktree** `.worktrees/<KEY>/<repo>/` với branch `auto/ecopfm-*`.<br/>2. Kiểm tra `origin` slug khớp `config/repos.yaml` (tương tự `assert_origin()` trong `gitops_pr.py`).<br/>3. Bật sandbox (`--sandbox enabled` nếu tương thích workspace) và chạy bước quét `git diff` phát hiện thay đổi ngoài phạm vi repo hoặc file nhạy cảm (`.env`, `*.pem`, `*.key`, `secrets/`). |
| **Chạy `run-tests.sh` / `gct` trên `beta-dev`, `delta-test`** | Chạy nhầm lên cluster `prd`/`external`, hoặc chạy khi chưa có phê duyệt, hoặc tạo resource ngoài `gc-test` | 1. **Approval Gate cứng**: `cluster_validate` yêu cầu `ApprovalRecord` hợp lệ còn khớp `pr_head_sha`.<br/>2. **Cluster Allowlist cứng**: chỉ chấp nhận tập `{"beta-dev", "delta-test"}` cho ticket validation (hardcode/config guard chống trỏ nhầm `prd`, `tstop-prd`, `agsim-prd`).<br/>3. **Namespace Allowlist cứng**: bắt buộc `TEST_NAMESPACE=gc-test`.<br/>4. Thực thi trực tiếp argv list (`["/opt/homebrew/bin/bash", "./run-tests.sh", ...]`) không ghép chuỗi shell. |
| **Slack Interactive Bot** | Người lạ trong channel bấm nút `Approve` kích hoạt test cluster | Kiểm tra `body["user"]["id"] in config.allowed_approver_user_ids` trước mọi state transition hoặc action execution. |
| **Rò rỉ Secrets vào LLM / GitHub PR / Slack / Wiki** | Jira description, log cluster hoặc biến môi trường chứa token bị AI copy vào PR description, Slack hoặc Wiki markdown | Viết module `src/devops_agents/redact.py` chạy regex mask (Bearer tokens, `xoxb-`, `xapp-`, `ghp_`, `ATATT...`, Azure connection strings, base64 key blocks) trước khi ghi mọi artifact, PR body, Slack message và Wiki page. |
| **Vòng lặp OpenHands chạy vô hạn / đốt tiền** | Bug khó sửa làm OpenHands loop mãi giữa `code -> test -> review` | Cứng hoá `max_iterations = 3` ở cấp harness, `max_iteration_per_run = 40` và `max_budget_per_run` trên `Conversation`, cộng `stuck_detection=True`. |

### 1.3 Bảo vệ SOPS / Secrets trong Repo
Nếu một Jira ticket liên quan đến file SOPS encrypted hoặc thư mục `secrets/`:
- Cursor Coding Agent **không được tự tạo hoặc tự giải mã/mã hoá secret key thật**.
- Nếu phát hiện diff chạm vào file SOPS hoặc `*.tfvars` có key nhạy cảm, hệ thống đánh dấu `risk_level = high` và cảnh báo nổi bật trên Slack kèm yêu cầu user tự kiểm tra bằng tay.

---

## 2. Mở rộng Karpathy LLM Wiki (`devops-agents/wiki/`)

Hiện tại `wiki/SCHEMA.md` định nghĩa kiến trúc 3 lớp theo mô hình Karpathy:
- `sources/` (nguồn thô bất biến)
- `wiki/` (`symptoms/`, `runbooks/`, `playbooks/`, `services/`, `index.md`, `log.md`)
- `lint-wiki` kiểm tra trang mồ côi, claim không có nguồn, và mâu thuẫn.

Để *"Dùng Agent cập nhật wiki để ghi log các tickets và các thay đổi, actions đã làm cho tickets"* mà **giữ nguyên tính bất biến của `sources/`** và không làm hỏng 30 test hiện có:

### 2.1 Cập nhật quy ước `wiki/SCHEMA.md` (Planned)

1. **Lớp nguồn thô `sources/tickets/` (Write-Once / Immutable)**:
   - Mỗi lần hoàn tất xử lý một run của ticket (có PR, reject, hoặc validation), Curator tạo **1 file mới** theo định dạng không trùng:
     `sources/tickets/<ISSUE_KEY>-<YYYYMMDD>-<short_run_id>.md`
   - Tại sao gắn `<YYYYMMDD>-<short_run_id>`? Vì một Jira ticket có thể chạy lại nhiều vòng (VD: Revision sau feedback hoặc Post-merge validation). Đặt tên theo run giúp mỗi file `sources/tickets/*.md` giữ nguyên quy tắc **write-once bất biến** (`ImmutableSourceError` nếu cố ghi đè file cũ).
   - Nội dung source file gồm:
     - Frontmatter: `id`, `ticket_key`, `issue_type`, `run_id`, `date`, `outcome`, `repos`, `prs`, `clusters_validated`.
     - `## Ticket Summary` (snapshot yêu cầu từ Jira)
     - `## Actions Taken` (Plan -> Code -> Review -> PR -> Slack Approval -> Cluster Validation)
     - `## Artifacts & Evidence` (đường dẫn tới `var/runs/...` hoặc kết quả tóm tắt, **đã redact secrets**)

2. **Lớp biên tập `wiki/tickets/<ISSUE_KEY>.md` (Living Ticket Page)**:
   - Mỗi ticket `ECOPFM-xxxx` có **1 trang tổng hợp sống** tại `wiki/tickets/ECOPFM-xxxx.md` (tương ứng một mục trong `PAGE_DIRS` của `lint_wiki.py`).
   - Frontmatter:
     ```yaml
     ---
     id: ECOPFM-6067
     issue_type: Task
     status: validated   # planned | pr_opened | awaiting_approval | validated | validation_failed | rejected | escalated
     repos:
       - gc-infra-config
     prs:
       - https://github.com/backbase-grand-central/gc-infra-config/pull/1234
     clusters:
       - beta-dev
       - delta-test
     sources:
       - sources/tickets/ECOPFM-6067-20261129-a1b2c3.md
     ---
     ```
   - Thân trang trình bày: Tóm tắt vấn đề, quyết định thiết kế đã chọn (Plan), các thay đổi đã thực hiện (Files & PRs), kết quả Review, bảng kết quả kiểm chứng trên `beta-dev` & `delta-test`, và lịch sử các lần chạy (append thêm nguồn vào `sources:` khi có run mới).

3. **Cập nhật `wiki/index.md` và `wiki/log.md`**:
   - `wiki/index.md`: Thêm section `## Tickets` (bên cạnh `## Symptoms`, `## Runbooks`, `## Playbooks`, `## Services`) liệt kê link tới `tickets/ECOPFM-xxxx.md` kèm 1 dòng mô tả trạng thái & PR.
   - `wiki/log.md`: Append 1 dòng theo chuẩn ngày tháng đang dùng:
     `- YYYY-MM-DD — [ECOPFM-xxxx] <outcome>: <tóm tắt ngắn thay đổi, PR & validation beta-dev/delta-test>.`

4. **Mở rộng `src/devops_agents/lint_wiki.py`**:
   - Thêm `"tickets"` vào `PAGE_DIRS = ("runbooks", "playbooks", "services", "symptoms", "tickets")`.
   - Kiểm tra trang trong `wiki/tickets/` phải có mặt trong `wiki/index.md` (không orphan) và mọi file liệt kê trong `sources:` của trang ticket phải tồn tại thực sự dưới `sources/tickets/` (không có unsourced claims).

5. **Quy trình Curator Agent PR**:
   - Đọc `wiki/index.md`, `wiki/tickets/<KEY>.md` (nếu đã có từ run trước), và `var/runs/<KEY>/<run_id>/summary.json`.
   - OpenHands `ticket_curate` role / `ticket_curator.py` tạo branch `wiki/ecopfm-<id>-<short_run_id>` trên repo `devops-agents`, viết `sources/tickets/...`, cập nhật `wiki/tickets/...`, `wiki/index.md`, `wiki/log.md`, chạy `lint_wiki()` ngay trước khi commit; nếu pass 0 lỗi thì mở PR vào `devops-agents` (`gh pr create`, không auto-merge) và gửi link Wiki PR vào Slack thread!
   - *(Tuỳ chọn cấu hình `wiki.mode`: `pr` mặc định an toàn theo triết lý `devops-agents`, hoặc `local_commit` nếu user muốn auto-commit lên nhánh wiki riêng cho cá nhân).*
