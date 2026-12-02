---
id: devops-agents
updated: 2026-12-02
---

# devops-agents

Hệ thống tự vận hành: quét ticket Jira ECOPFM, lập kế hoạch bằng Cursor agent ở chế độ chỉ đọc, và (theo kế hoạch) sửa code, mở PR, validate trên cluster, báo Slack, ghi wiki. Kế hoạch đầy đủ nằm trong `docs/05-implementation-roadmap-and-testing.md`. Trang này là bản tóm tắt trạng thái thực tế.

## Trạng thái theo phase

| Phase | Trạng thái | Ghi chú |
|---|---|---|
| 1. Config, models, state machine, redaction, policy | Xong | Commit `502e1b5` |
| 2. Jira scanner và Cursor CLI bridge | Xong, đã chạy thật | Commit `862b5fd`. Scan và plan thật đã chạy được. |
| 3. Vòng harness (code → commit → gate → test → review → PR nháp) | Code và test xong, chưa chạy thật | `harness/loop.py`, `steps.py`, `critic.py`; lệnh `tickets run`. Chưa dùng OpenHands `Conversation` (cần `LLM_MODEL`, `LLM_API_KEY`). Chưa chạy dry-run trên ticket thật. |
| 4. Slack bot và phê duyệt | Chưa làm | `config/slack.yaml` còn trống |
| 5. Validate trên beta-dev và delta-test | Chưa làm | Hai runtime đang `enabled: false` |
| 6. Curator wiki và daemon | Chưa làm | Chưa có curator cho ticket; `lint-wiki` chưa hỗ trợ `tickets/` |

Test: 203 pass (trạng thái ngày 2026-12-02, sau Phase 3).

## Đã kiểm chứng trên hệ thống thật (Phase 2)

- `tickets scan` đọc được project ECOPFM bằng token cá nhân, bỏ qua Epic, nhận `Sub-Task` và `Tech Story`.
- Cursor CLI sau `agent login` trả về JSON đúng định dạng đã parse (`type: result`, `is_error`, `result`).
- `tickets plan` đã chạy thật cho ECOPFM-6066, 6069, 6175, 6204 và 5385. Mỗi lần chạy tạo `ticket.json`, `plan.json`, `plan.md` trong `var/runs/`. Không có thay đổi code nào được tạo ra.

## Lệnh hiện có

```bash
set -a; source .env; set +a
uv run devops-agents tickets scan
uv run devops-agents tickets plan --key ECOPFM-XXXX [--repo NAME] [--dry-run] [--no-fetch] [--force]
```

`scan` chỉ đọc Jira và không lưu gì. `plan` chạy Cursor ở `--mode plan` trong worktree tách từ `origin/<base>`, rồi lưu kết quả và dọn worktree.

## Ticket đã xử lý

Trạng thái Jira ghi tại thời điểm 2026-12-01.

| Ticket | Loại | Trạng thái Jira | Việc đã làm | Trạng thái nội bộ |
|---|---|---|---|---|
| ECOPFM-6066 | Sub-Task | Done | Gỡ writer `platform_license` trong `bootstrap_output.tf`, gộp với 6069 qua PR gc-infra #2150 (đã merge, commit `5cfd36a2`). Đã đăng evidence lên PR và ticket. | planned |
| ECOPFM-6069 | Sub-Task | In Progress | Phần repo gc-infra đã có trong PR #2150. Phần docs (Confluence, runbook, onboarding) và đóng ECOPFM-5791 chưa làm. | planned |
| ECOPFM-6175 | Task | Closed (Invalid) | Plan đã tạo nhưng đã lỗi thời (PR #2067 đã merge). Người dùng xác nhận không cần xử lý. | planned |
| ECOPFM-6204 | Task | Open | Plan đã tạo trong `gc-platform-tests` (`var/runs/ECOPFM-6204/20261201T141332Z-e31b51`). Chưa có quyết định về SARIF, cách hiển thị trên PR và cluster kiểm tra. | planned |
| ECOPFM-5385 | Tech Story | Ready for Dev | Scanner đã nhận loại này. Dry-run Phase 3 (`var/runs/ECOPFM-5385/20261202T043228Z-25d4d4`, code trong sandbox): lượt 1 review chặn một lỗi (`${self_service_url}` có thể lộ URL self-service nội bộ cho khách); lượt 2 sửa xong, test pre-commit pass, review pass, 19 file. Test pre-commit không kiểm được file `.tpl`. Chưa mở PR. Còn quyết định về phạm vi README và cách phát hành skill. | reviewing (dry-run) |

## Kế hoạch còn lại

**Phase 3, vòng harness (đã làm code).** Có `harness/steps.py`, `harness/critic.py`, `harness/loop.py` và lệnh `tickets run --key ... [--apply]`. Chỉ chạy khi ticket ở `planned`; không `--apply` thì dừng ở `reviewing`, không push, không mở PR. Với `--apply` chỉ push nhánh `auto/ecopfm-<id>-<slug>` và mở PR nháp; không merge, không push `main`. Test bằng fake Cursor, fake test runner, fake publisher và git thật trên remote bare.

Còn lại của Phase 3 theo `docs/05`: (a) chạy vòng qua OpenHands `Conversation` và `LLMSummarizingCondenser` cần `LLM_MODEL`, `LLM_API_KEY`; hiện vòng do Python điều khiển, Cursor chỉ viết code và review; (b) chạy dry-run thật trên một ticket; cần chọn ticket có plan đã chốt phạm vi (ECOPFM-6204 và ECOPFM-5385 còn mở quyết định).

**Phase 4, Slack.** Tạo `slack/blocks.py`, `slack/bot.py`, và lệnh `slack-worker` (Socket Mode). Cần `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `channel_id` và danh sách `allowed_approver_user_ids`.

**Phase 5, cluster.** Tạo `validation/preflight.py`, `runner.py`, `report.py`, và lệnh `tickets validate`. Chỉ chạy khi có `ApprovalRecord` khớp `pr_head_sha`. Dùng `ENV=dev` cho beta-dev, `ENV=test` cho delta-test, `TEST_NAMESPACE=gc-test`. Cần VPN, đúng kubeconfig context, và xác nhận namespace cùng `grafana_url` của hai runtime.

**Phase 6, wiki và daemon.** Tạo `ticket_curator.py`, thêm `tickets` vào `PAGE_DIRS` của `lint_wiki.py`, cập nhật `SCHEMA.md`, và lệnh `daemon`.

Thứ tự: 3 → 4 → 5 → 6. Phase 4 cần card từ Phase 3, Phase 5 cần `ApprovalRecord` từ Phase 4.

## Rủi ro và lưu ý vận hành

- Atlassian MCP đang dùng endpoint `/v1/mcp`, sẽ bị gỡ vào 2027-03-01. Cần chuyển sang `https://mcp.atlassian.com/v2/mcp`.
- `kubectl` trên beta-dev từng bị treo ở bước đăng nhập device-code khi token hết hạn. Phase 5 phải có preflight kiểm tra token trước.
- Token Jira và Cursor nằm trong `.env`, đã git-ignore. Không được đưa vào log, prompt hay artifact.
- Có thay đổi chưa commit: hỗ trợ `Tech Story` (`ticket_models.py`, `config/jira.yaml`, hai file test).

## Nguồn

- Commit: `502e1b5` (Phase 1), `862b5fd` (Phase 2).
- PR gc-infra #2150, merge commit `5cfd36a2` (ECOPFM-6066, 6069).
- Kế hoạch: `docs/05-implementation-roadmap-and-testing.md`, `docs/01` đến `docs/04`.
