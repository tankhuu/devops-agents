# 03 — Slack Approval Gate (Socket Mode) & Cluster Validation (`beta-dev`, `delta-test`)

Tài liệu này thiết kế chi tiết kênh tương tác Slack hai chiều qua **Socket Mode** và quy trình kiểm chứng thay đổi trên hai cluster **`beta-dev`** và **`delta-test`**.

---

## 1. Slack App Bot qua Socket Mode (`src/devops_agents/slack/`)

### 1.1 Tại sao chọn Socket Mode
- Hệ thống chạy trên máy Mac cá nhân hoặc internal runner phía sau corporate firewall/VPN của Backbase.
- **Socket Mode** (`slack-bolt` / `slack-sdk` với `SLACK_BOT_TOKEN` `xoxb-...` + `SLACK_APP_TOKEN` `xapp-...`) kết nối outbound WebSocket tới Slack API -> **không cần public IP, không cần ngrok, không cần ingress**.

### 1.2 Cấu hình Slack App cần chuẩn bị
- **Socket Mode**: Enabled (App-level token scope: `connections:write`).
- **Bot Token Scopes**: `chat:write`, `im:write`, `users:read`, `commands` (tùy chọn slash command như `/devops-status`).
- **Interactivity & Shortcuts**: Enabled (không cần Request URL khi bật Socket Mode).
- **Authorization Allowlist (`config/slack.yaml`)**:
  - Khai báo `allowed_approver_user_ids: ["U..."]` (chỉ Slack user ID của bạn).
  - Mọi bấm nút từ user ID khác đều bị từ chối và trả về ephemeral message cảnh báo, đồng thời ghi audit log.

### 1.3 Luồng thông điệp & Slack Threading
Mỗi `run_id` của một Jira ticket giữ **1 message gốc** (anchor message) trong channel/DM chỉ định (`slack_channel` + `slack_thread_ts`), toàn bộ tiến trình sau đó trả lời vào **thread** để tránh trôi channel:

1. **Message gốc (Ready for Review)**:
   - Header: `[ECOPFM-XXXX] <Ticket Summary> (<Issue Type>)`
   - **Section 1 — Execution Plan**: Tóm tắt mục tiêu, danh sách repo/file dự kiến, rủi ro (`low/medium/high`).
   - **Section 2 — Implementation & Local Tests**: Nhánh `auto/ecopfm-...`, số file sửa, kết quả `pytest` / `tofu fmt` / `helm lint`.
   - **Section 3 — Independent Code Review**: Verdict (`PASS` / `PASS WITH NOTES`), số findings theo severity.
   - **Section 4 — Pull Request(s)**: Link tới từng PR đã mở (`gh pr create`) + trạng thái GitHub CI checks hiện tại.
   - **Section 5 — Validation Target**: Dự kiến chạy trên `beta-dev`, `delta-test` (chế độ pre-merge / post-merge).
   - **Interactive Action Block** (gắn `value = {"ticket_key": ..., "run_id": ..., "approval_id": ..., "head_sha": ...}`):
     - `[Approve & Validate (beta-dev + delta-test)]` (Primary / Green)
     - `[Approve beta-dev only]`
     - `[Approve delta-test only]`
     - `[Request Revisions]` (Mở Slack Modal nhập `feedback` -> đẩy lại vào OpenHands `coding` loop)
     - `[Reject / Pause]` (Danger / Red -> dừng ticket, cập nhật message thành Rejected)

2. **Thread Reply 1 (Khi nhận Approve)**:
   - Ghi nhận: *"Approved by `<@U...>` at `<timestamp>`. Starting cluster validation on `beta-dev`, `delta-test`..."*
   - Cập nhật lại message gốc: khoá/ẩn các nút Approve để tránh bấm trùng (idempotent button handler).

3. **Thread Reply 2 (Summary kết quả Validation)**:
   - Bảng tóm tắt kết quả từng cluster (`beta-dev`, `delta-test`), thời gian chạy, chi phí OpenHands LLM, đường dẫn artifact `var/runs/...`, và link Wiki PR vừa tạo.

---

## 2. Cluster Validation trên `beta-dev` và `delta-test` (`src/devops_agents/validation/`)

### 2.1 Thực trạng hạ tầng đã xác minh trên môi trường
Từ việc kiểm tra thực tế trên máy và kiến thức Grand Central:
- Kubeconfig đã tồn tại tại:
  - `~/.kube/beta/dev` (context/cluster: `aks-beta-dev`)
  - `~/.kube/delta/test` (context/cluster: `aks-delta-test`)
- Cần tạo thêm 2 file runtime config trong `devops-agents/runtimes/`:
  - `runtimes/beta-dev.yaml` (`installation: beta`, `environment: dev`, `enabled: true`)
  - `runtimes/delta-test.yaml` (`installation: delta`, `environment: test`, `enabled: true`)
- Hai cluster thuộc **test tier** của `gc-infra-config`:
  - `beta-dev` dùng để thử nghiệm observability, Ops Agent, log archive, WAF, **Kyverno policies OFF ở runtime `dev`**.
  - `delta-test` dùng để thử nghiệm Cilium, Argo CD `10.17.1`, Knative `1.22.1`, Alloy log forwarder, **Kyverno policies ENFORCE ở runtime `test`**.

### 2.2 Vấn đề cốt lõi: Pre-Merge Validation vs Post-Merge Live Verification

Vì chính sách bất biến của hệ thống là **KHÔNG tự động merge PR** và **KHÔNG chạy `kubectl apply` trực tiếp**, hệ thống bắt buộc phải phân biệt rõ 2 trạng thái khi người dùng bấm **Approve** trên Slack:

| Trường hợp | Điều kiện nhận biết | Các bước Validate thực thi trên `beta-dev` & `delta-test` | Ý nghĩa kết quả |
|---|---|---|---|
| **Mode A: Pre-Merge Validation** | PR vẫn đang ở trạng thái `OPEN` (chưa merge vào `main`) | 1. Kiểm tra PR CI status (`gh pr checks`) — vd: OpenTofu Plan comment trong `gc-infra-config` đã pass chưa.<br/>2. Kiểm tra VPN + kết nối `beta-dev` & `delta-test` + snapshot health nền (`checklist.py`).<br/>3. Chạy non-destructive validation cục bộ/cluster (`helm template`, `terraform validate`, và `gc-infra-config/run-tests.sh` / `gct` trên `gc-test` nếu ticket sửa test suite hoặc muốn verify baseline/feature flag). | Xác nhận code/test hợp lệ và cluster đang lành mạnh **trước khi người dùng bấm Merge PR**. Không khẳng định thay đổi infra chưa apply đã có hiệu lực trên cluster! |
| **Mode B: Post-Merge Live Verification** | Người dùng đã merge PR trước (hoặc bấm nút `Re-validate Post-Merge` sau khi merge & GitHub Actions/ArgoCD chạy xong) | 1. Kiểm tra GHA apply / ArgoCD Application sync status đã `Synced` & `Healthy`.<br/>2. Chạy full `checklist.py` snapshot trên `beta-dev` & `delta-test` (`pods_not_ready`, `crashloop`, `restart_spike`, `deployment_rollout`, `warning_events`, `grafana_firing`).<br/>3. Chạy `gc-infra-config/run-tests.sh` / `gct` với tag phù hợp (`TAGS=all` hoặc tag từ `ExecutionPlan`).<br/>4. So sánh trước/sau (regression check). | Kiểm chứng **thực tế trên cluster đang chạy** rằng thay đổi sau khi merge hoạt động đúng và không gây regression. |

> **Thiết kế Slack đề xuất**: Khi PR đang `OPEN`, nút Approve chạy **Mode A (Pre-Merge Validation)** và tự động gửi kèm một nút phụ **`Re-validate After Merge`** ngay trong Slack thread. Sau khi user review và tự tay bấm Merge PR trên GitHub, user chỉ cần bấm 1 click trên Slack để harness chạy **Mode B** trên `beta-dev` & `delta-test`!

### 2.3 Quy trình chạy Validation từng bước cho mỗi cluster (`beta-dev`, `delta-test`)

#### Bước 1: Pre-flight Connectivity & Credentials
1. Kiểm tra kubeconfig `~/.kube/beta/dev` và `~/.kube/delta/test` tồn tại và còn hạn token.
2. Nếu token hết hạn hoặc thiếu file, gọi có kiểm soát `kubelogin` / `az aks get-credentials` (hoặc script tương ứng nếu có cấu hình), kiểm tra VPN + `http://webproxy.infra.backbase.cloud:8888`.
3. Xác minh cluster context thực sự khớp `aks-beta-dev` / `aks-delta-test` (chặn tuyệt đối nhầm lẫn context sang `prd`!).

#### Bước 2: Read-Only Cluster Health & GitOps Status
1. Tái sử dụng `devops_agents.k8s.load_snapshot()` và `devops_agents.checklist.run_checklist()` cho cả `beta-dev` và `delta-test`.
2. Đọc trạng thái ArgoCD Applications / Knative / Kyverno policies (chỉ dùng `kubectl get`, `describe`, `logs` qua `policy.py`).
3. Lưu raw snapshot vào `var/runs/<KEY>/<run_id>/clusters/<cluster>/health.json`.

#### Bước 3: Thực thi Infrastructure Test Suite (`run-tests.sh` / `gct`)
Dựa trực tiếp vào các bẫy đã được ghi nhận trong `gc-infra-config/run-tests.sh` và `bb-2nd-brain`:
1. **Bắt buộc dùng Bash 4+ trên macOS**: gọi `/opt/homebrew/bin/bash` (macOS `/bin/bash` 3.2 sẽ fail ngay ở dòng kiểm tra `BASH_VERSINFO`).
2. **Bắt buộc truyền tường minh biến môi trường theo từng cluster** (tránh bẫy `ENV` mặc định là `test` cho mọi cluster!):
   - Với `beta-dev`:
     - `KUBECONFIG=$HOME/.kube/beta/dev`
     - `INSTALLATION=beta`
     - `ENV=dev`
     - `TEST_NAMESPACE=gc-test`
     - `GCT_PATH=~/Backbase/GitHub/agentic-banking/backbase-grand-central/gc-platform-tests`
     - `TAGS=<từ ExecutionPlan, mặc định smoke/kyverno/all tùy ticket>`
   - Với `delta-test`:
     - `KUBECONFIG=$HOME/.kube/delta/test`
     - `INSTALLATION=delta`
     - `ENV=test`
     - `TEST_NAMESPACE=gc-test`
     - `GCT_PATH=...`
3. **Xử lý `DEVHUB_ENABLED` và `ACR_NAME`**:
   - Cho phép `run-tests.sh` đọc từ Azure Key Vault `kv-gc-bootstrap-output` (khi VPN/az login hợp lệ) hoặc đọc cấu hình rõ ràng từ `config/validation.yaml` nếu chạy trong môi trường giới hạn, **không bao giờ đoán mò tên cluster**.
   - Chú ý xử lý jq boolean (`false` không được biến thành rỗng).
4. **Phân lập kết quả**: Thu thập stdout/stderr + exit code + JUnit XML (`gc-platform-tests/junits/`) copy về `var/runs/<KEY>/<run_id>/clusters/<cluster>/`.
5. **Cleanup verification**: Kiểm tra lại namespace `gc-test` sau khi test xong để bảo đảm không sót pod rác làm ảnh hưởng lần chạy sau.

---

## 3. Lưu kết quả & Gửi Summary về Slack

### 3.1 Cấu trúc thư mục Artifact (`var/runs/<KEY>/<run_id>/`)
```text
var/runs/ECOPFM-6067/20261129T160000Z-a1b2c3/
├── ticket.json                  # Snapshot Jira ticket tại thời điểm chạy
├── plan.json                    # ExecutionPlan chuẩn cấu trúc
├── plan.md                      # Bản mô tả kế hoạch dễ đọc
├── code_changes.json            # Branch, commits, changed files, PR URLs
├── review.json                  # Kết quả Review Agent độc lập
├── approval.json                # Slack ApprovalRecord (user, ts, head_sha)
├── local_tests.log              # Output test/lint local trong worktree
├── clusters/
│   ├── beta-dev/
│   │   ├── health.json          # Kết quả checklist.py trên beta-dev
│   │   ├── run-tests.log        # Output run-tests.sh / gct
│   │   └── junit.xml            # Kết quả JUnit (nếu có)
│   └── delta-test/
│       ├── health.json
│       ├── run-tests.log
│       └── junit.xml
└── summary.json                 # Tổng hợp status, duration, LLM cost, wiki PR URL
```

### 3.2 Format Slack Summary Reply
Gửi vào đúng `slack_thread_ts` của ticket:
- **Trạng thái tổng thể**: `PASSED` / `FAILED` / `PARTIAL` (`Mode A: Pre-Merge` hoặc `Mode B: Post-Merge`)
- **Checklist kết quả**:
  - Local Tests & Lint: Pass / Fail
  - Independent Code Review: Pass (`0` blocking)
  - PR Link(s) & CI Checks: `<URL>`
  - `beta-dev`: Health (`X` findings) + `gct` (`passed/failed/skipped`)
  - `delta-test`: Health (`X` findings) + `gct` (`passed/failed/skipped`)
- **Metrics & Audit**: Tổng thời gian chạy, chi phí OpenHands LLM (`max_budget_per_run`), đường dẫn artifact local, và link **Wiki PR** ghi nhận lịch sử xử lý.
