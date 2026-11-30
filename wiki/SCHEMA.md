# Schema

Wiki vận hành này theo [LLM Wiki của Andrej Karpathy](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f): nguồn thô bất biến, wiki do curator biên tập, schema này là quy ước.

`AGENTS.md` và `CLAUDE.md` giữ guideline khi viết code. File này chỉ điều khiển wiki.

## Ba lớp

- `sources/` là nguồn thô. Curator được tạo file mới trong `sources/incidents/` và checklist được tạo file mới trong `sources/health/`. Không sửa file đã có.
- `wiki/` là trang đã biên tập: `symptoms/`, `runbooks/`, `playbooks/`, `services/`, `index.md`, `log.md`.
- Schema là file này.

## Trang

### Symptom

Mã lỗi ổn định. Frontmatter có `id`. Thân trang link tới runbook.

### Runbook

Một symptom, một cách sửa, kết thúc bằng pull request GitOps. Không có lệnh merge.

```yaml
id: crashloopbackoff-rndclo-dev
symptom_ids:
  - CrashLoopBackOff
runtimes:
  - rndclo-dev
risk: pr
status: draft
sources:
  - sources/incidents/inc-example.md
gitops:
  - path: apps/example/values.yaml
    content: |
      replicaCount: 2
```

`status` là `sample`, `draft`, hoặc `active`. Chỉ `active` có `gitops` mới được mở pull request. `sample` dùng để thử matcher và không sửa hệ thống. `risk` luôn là `pr`.

### Playbook

Cây quyết định khi một alert chưa đủ để chọn một runbook. Frontmatter có `id` và `runbook_ids`. Playbook không tự mở pull request.

## Thao tác

### Ingest

Sau khi người merge pull request sự cố hoặc đánh dấu incident đã xử lý, curator mở một pull request tài liệu. Pull request đó thêm source, runbook draft, một dòng trong `index.md`, và một dòng trong `log.md`. Runbook draft chưa phải `active`. Người merge pull request wiki thì trang mới được dùng cho lần sau.

### Query

Đọc `index.md` trước, rồi mở đúng trang. Khớp runbook bằng `symptom_id` và runtime, không tìm gần đúng trên toàn bộ `sources/`.

### Lint

`devops-agents lint-wiki` báo: trang không có trong `index.md`, runbook thiếu `symptom_ids`, runbook `draft` hoặc `active` không có source còn tồn tại, hai runbook `active` cùng symptom và cùng runtime.
