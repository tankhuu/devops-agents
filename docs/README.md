# Kế Hoạch Xây Dựng Hệ Thống Tự Vận Hành OpenHands + Cursor Agents + Jira (`ECOPFM`)

> **Trạng thái:** Design & Planning Only (chưa implement code).  
> **Phạm vi:** Mở rộng repo `devops-agents` thành hệ thống tự vận hành từ Jira Ticket (`ECOPFM`) -> Lập kế hoạch -> Fix code / Tạo feature & PR -> Review -> OpenHands Harness Loop -> Slack Approval (Socket Mode) -> Validate trên `beta-dev` & `delta-test` -> Lưu kết quả & Cập nhật `devops-agents/wiki/`.

---

## 1. Mục tiêu & Yêu cầu cốt lõi

Hệ thống tự động hóa vòng đời xử lý Jira tickets thuộc project **`ECOPFM`** (chỉ `Story`, `Task`, `Sub-task` được assign cho user hiện tại; **loại trừ `Epic`**) theo pipeline khép kín nhưng **có chốt kiểm soát bởi con người (Human-in-the-Loop)** trước các hành động tác động cluster hoặc merge code:

1. **Scan Jira (`ECOPFM`)**: Lấy danh sách ticket mở được assign cho mình (`Story`, `Task`, `Sub-task`, bỏ `Epic`), lọc trùng lặp theo state local.
2. **Automated Planning (Cursor Agents)**: Phân tích yêu cầu ticket, map tới repository mục tiêu dưới `~/Backbase/GitHub/agentic-banking/`, sinh kế hoạch thực thi (`plan.md` + `plan.json`) ở chế độ read-only (`--mode plan`).
3. **Code Implementation & PR (Cursor Agents)**: Sửa code / thêm feature trong git worktree tách biệt của repo tương ứng, commit theo quy chuẩn, chạy test/lint cơ bản, mở Pull Request (`gh pr create`, tuyệt đối không auto-merge).
4. **Independent Code Review (Review Agent)**: Chạy agent review độc lập trên git diff vừa tạo (kiểm tra logic, bảo mật, convention, `CLAUDE.md`, Terraform/Helm/Python rules) trước và trong vòng lặp tinh chỉnh.
5. **OpenHands Harness Loop**: Sử dụng **OpenHands SDK v1.64.1** làm Control Plane điều phối vòng lặp `plan -> code -> test -> review -> verify -> notify`, có giới hạn số vòng lặp, ngân sách token/USD và stuck-detection.
6. **Slack Review & Approval (Socket Mode)**: Gửi bản tóm tắt Plan, kết quả fix/feature, Review report và link PR qua **Slack App Bot (Socket Mode)** kèm nút bấm tương tác (`Approve & Validate`, `Request Revisions`, `Reject`).
7. **Cluster Validation (`beta-dev`, `delta-test`)**: Chỉ khi nhận được **Approve hợp lệ từ Slack**, hệ thống mới chạy validation trên hai cluster **`beta-dev`** (`aks-beta-dev`) và **`delta-test`** (`aks-delta-test`) theo policy **Read-only K8s/ArgoCD/Grafana + chạy test suite (`gct` / `run-tests.sh` trong namespace `gc-test`)**, giữ nguyên rào chắn cấm `kubectl apply` trực tiếp và cấm auto-merge PR.
8. **Artifact Storage & Summary Notification**: Lưu toàn bộ log, JSON reports, JUnit test outputs, snapshot cluster vào `var/runs/` và gửi summary kết quả về đúng thread Slack ban đầu.
9. **Karpathy Wiki Logging**: Dùng Curator Agent tạo tài liệu nguồn bất biến (`sources/tickets/`) và cập nhật `devops-agents/wiki/` (`wiki/tickets/`, `wiki/index.md`, `wiki/log.md`) qua curator PR, đảm bảo `devops-agents lint-wiki` pass 100%.

---

## 2. Quyết định kiến trúc đã chốt

| Hạng mục | Quyết định đã chọn | Lý do & Ý nghĩa |
|---|---|---|
| **Phân vai Agent** | **Hybrid**: OpenHands SDK làm Harness Loop / State Machine; gọi Cursor CLI (`agent -p`) cho Plan, Code & Review | Tận dụng thế mạnh code-editing theo codebase local của Cursor CLI và khả năng quản lý loop, persistence, condenser, safety rail của OpenHands SDK đang có sẵn trong `devops-agents`. |
| **Phạm vi Jira** | Chỉ scan project key **`ECOPFM`**, loại **`Epic`**, lấy `Story`, `Task`, `Sub-task` được assign cho `currentUser()` | Giảm nhiễu, kiểm soát blast radius ở phạm vi Grand Central Platform (`ECOPFM`). |
| **Cơ chế Slack** | **Slack App Bot qua Socket Mode** + Interactive Block Kit Buttons | Chạy nền an toàn trên máy local / runner nội bộ không cần mở port public hay ngrok; nhận phản hồi Approve / Revise real-time. |
| **Policy trên `beta-dev` & `delta-test`** | **Read-only checks + chạy test suite (`gct` / `run-tests.sh`)**; vẫn cấm `kubectl apply` trực tiếp & cấm auto-merge PR | Tương thích triết lý GitOps của `devops-agents/policy.py` và quy trình thực tế của `gc-infra-config` (`gc-test` namespace). |
| **Đích cập nhật Wiki** | **`devops-agents/wiki/`** (Karpathy LLM Wiki nội bộ qua `curator.py` & PR) | Giữ nguyên hệ sinh thái bất biến (`sources/` write-once, `index.md`, `log.md`, `lint-wiki`) đã có sẵn tests và schema. |

---

## 3. Kiến trúc tổng thể End-to-End

```mermaid
flowchart TD
    J[1. Jira ECOPFM Scanner<br/>Story, Task, Sub-task != Epic] --> SM[OpenHands Harness State Machine<br/>var/tickets/KEY/state.json]
    SM --> P[2. Cursor CLI Planner<br/>agent -p --mode plan]
    P --> LOOP

    subgraph LOOP [5. OpenHands Harness Loop v1.64.1]
        direction TB
        C[3. Cursor CLI Coder<br/>agent -p -w worktree] --> T[Local Tests & Lint<br/>pytest / terraform validate / helm lint]
        T --> R[4. Cursor Review Agent<br/>Diff & Security Review]
        R -->|Cần sửa & chưa quá max_iter| C
        R -->|Pass Gate| PR[Tạo/Cập nhật GitHub PR<br/>gh pr create - NO MERGE]
    end

    LOOP --> SLACK[6. Slack Bot Socket Mode<br/>Gửi Plan + Fix + Review + PR + Nút Approve]
    SLACK -->|Request Revisions| C
    SLACK -->|Rejected| DONE_REJ[Dừng & Log Wiki]
    SLACK -->|Approved by Authorized User| VAL

    subgraph VAL [7. Cluster Validation Gate]
        direction LR
        B[beta-dev<br/>aks-beta-dev<br/>ENV=dev]
        D[delta-test<br/>aks-delta-test<br/>ENV=test]
    end

    VAL --> ART[8. Lưu Artifacts var/runs/<br/>+ Gửi Summary vào Slack Thread]
    ART --> WIKI[9. Curator Agent<br/>sources/tickets/ + wiki/tickets/ + index.md + log.md]
```

---

## 4. Tương quan với Codebase `devops-agents` hiện tại

Baseline hiện tại (đã kiểm chứng `uv run pytest`: **30 passed**, `lint-wiki`: **0 errors**) cung cấp nền tảng vững chắc:

| Thành phần hiện có | Vai trò hiện tại | Hướng mở rộng trong kế hoạch |
|---|---|---|
| `src/devops_agents/orchestrator.py` | State machine cho `Incident` (`check`, `incident`) | Giữ nguyên luồng incident; thêm `ticket_orchestrator.py` cho vòng đời `TicketWorkItem` |
| `src/devops_agents/agents.py` & `tools/sdk.py` | Khởi tạo OpenHands `Agent` & `Conversation` cho `remediate`, `investigate`, `curate` | Thêm harness agent/tools (`cursor_plan`, `cursor_code`, `cursor_review`, `repo_test`, `slack_notify`, `cluster_validate`, `ticket_curate`) |
| `src/devops_agents/policy.py` | Chặn ghi K8s/Azure, chặn `gh pr merge`, chặn shell metacharacter | Bổ sung policy tách biệt cho repo worktree, `terraform plan`, và wrapper `run-tests.sh` / `gct` sau khi có approval token |
| `src/devops_agents/k8s.py` & `checklist.py` | Đọc kubeconfig `~/.kube/<inst>/<env>` và kiểm tra health | Thêm runtime config `runtimes/beta-dev.yaml` và `runtimes/delta-test.yaml`, tái sử dụng `load_snapshot()` & `run_checklist()` |
| `src/devops_agents/tools/gitops_pr.py` | Tạo branch & PR cho `*-applications-live` | Tách/mở rộng thành `multi_repo_pr.py` hỗ trợ bất kỳ repo nào trong `repos/registry.yaml` (cùng rule không push `main`, không auto-merge) |
| `src/devops_agents/curator.py` & `lint_wiki.py` | Ghi `sources/incidents/`, `wiki/runbooks/`, `index.md`, `log.md` | Hỗ trợ thêm `sources/tickets/` (immutable) và `wiki/tickets/` trong `PAGE_DIRS` & `lint_wiki()` |

---

## 5. Danh mục tài liệu kế hoạch chi tiết trong `./docs/`

1. **[01-architecture-and-state-machine.md](./01-architecture-and-state-machine.md)** — Kiến trúc tổng thể, sơ đồ luồng dữ liệu, data models (`TicketWorkItem`, `ExecutionPlan`, `ReviewReport`, `ValidationReport`), state machine transitions, Repo Registry mapping cho `ECOPFM`, và cấu trúc thư mục dự kiến.
2. **[02-jira-cursor-openhands-harness.md](./02-jira-cursor-openhands-harness.md)** — Thiết kế chi tiết Jira `ECOPFM` Scanner, giao tiếp headless với Cursor CLI (`agent -p`), và thiết kế OpenHands SDK v1.64.1 Harness Loop (`Conversation`, `Condenser`, `Critic`, custom tools, retry budget, multi-repo handling).
3. **[03-slack-approval-and-cluster-validation.md](./03-slack-approval-and-cluster-validation.md)** — Thiết kế Slack App Bot (Socket Mode, Block Kit payloads, Interactive Approve/Revise/Reject, bảo mật người duyệt) và quy trình Validation trên `beta-dev` & `delta-test` (Pre-merge vs Post-merge semantics, `checklist.py`, `run-tests.sh` / `gct` traps, VPN/kubeconfig).
4. **[04-security-policy-and-wiki-curator.md](./04-security-policy-and-wiki-curator.md)** — Mô hình bảo mật, mở rộng `policy.py` không phá vỡ safety invariants, cơ chế secret redaction, và mở rộng Karpathy Wiki (`wiki/SCHEMA.md`, `sources/tickets/`, `wiki/tickets/`, `lint_wiki.py`).
5. **[05-implementation-roadmap-and-testing.md](./05-implementation-roadmap-and-testing.md)** — Lộ trình triển khai 6 phases, danh sách file tạo/sửa theo từng phase, chuẩn bị môi trường/credentials, chiến lược testing (unit, contract, E2E `--dry-run`), và Risk Register.
