---
id: sample-crashloop
symptom_ids:
  - CrashLoopBackOff
runtimes:
  - "*"
risk: pr
status: sample
---

# CrashLoopBackOff (mẫu)

Trang này chỉ để matcher thử symptom `CrashLoopBackOff`. `status: sample` nên orchestrator không mở pull request và không sửa GitOps.

## Khi nào dùng

Pod có `waiting.reason=CrashLoopBackOff`.

## Các bước

1. Đọc log của pod bằng `kubectl logs`.
2. Khi đã có cách sửa trong GitOps, viết runbook `status: active` với khối `gitops`.
3. Mở pull request. Người merge.
