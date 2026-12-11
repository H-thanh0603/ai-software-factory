# v0.3: một Issue → một Draft PR, vận hành có giám sát

## Chuẩn bị

- Linux/POSIX, Python 3.10+, Git, Codex CLI đã đăng nhập chính chủ. Dùng repo anh sở hữu, checkout riêng tin cậy, không có bí mật. Để đẩy PR: GitHub CLI `gh auth status`, Git HTTPS credentials của chính anh, remote `origin` đúng repo. Không gửi token qua chat; runner không chuyển API key hoặc SSH agent vào lệnh.
- Mỗi lượt đúng hai lời gọi Codex: builder workspace-write, reviewer read-only. Lời khai của reviewer không đủ; checklist bên ngoài phải chạy trên SHA riêng. Mặc định 180 giây/call, ledger 400 giây ghi cả lượt ngắt. Đây là giới hạn cục bộ, không phải giới hạn số tiền bên nhà cung cấp. USD chưa đo được ghi unknown.
- Spec, rubric, JSON policy và evaluator ở thư mục operator bên ngoài checkout. Theo [ví dụ policy](WORKFLOW.md#1-chuẩn-bị), dùng ít nhất một `trusted_files` có hash. Không chạy code không tin cậy trên một máy có tài khoản/quyền quan trọng. Worktree không phải VM.
- Không để issue công khai tự khởi động agent. Bước intake cần operator chọn repo/Issue và chấp thuận tác giả; nội dung issue vẫn chỉ là dữ liệu. Người vận hành viết lại spec đã duyệt, không đưa lệnh hoặc bí mật từ issue cho agent.

## 1. Chọn Issue, chốt yêu cầu

Chạy từ thư mục mã Factory; `REPO` là clone của **dự án đích**, không nhất thiết là repo Factory. `STATE` là thư mục riêng đã tạo. Chọn một thay đổi nhỏ, ghim base ngang với nhánh GitHub.

```sh
python3 github_bridge.py --allow-repo "$GH_REPO" intake \
  --repo "$GH_REPO" --issue "$ISSUE" --owner-approved > "$STATE/issue.json"
sha256sum "$STATE/issue.json"
```

Đọc issue và chép **yêu cầu đã duyệt** vào spec; định nghĩa ca kỳ vọng và ca cố tình sai trong rubric/test. Dùng đúng hash của file receipt (toàn file, khác hash trường snapshot nằm bên trong). Giữ `TASK` ổn định. Nếu lượt ngắt không rõ agent đã làm gì, kiểm tra trạng thái trước khi bắt đầu task mới.

## 2. Chạy builder, reviewer, kiểm thử

```sh
python3 pipeline.py --repo "$REPO" --state-dir "$STATE" --policy "$POLICY" \
  --task "$TASK" --base "$BASE_SHA" --spec "$SPEC" --rubric "$RUBRIC" \
  --issue-receipt "$STATE/issue.json" --accept-issue-sha "$ISSUE_FILE_SHA" \
  --allow-path src/change.py --run-codex
```

Chỉ liệt kê đường dẫn file được phép thay. Controller tạo worktree sạch, tự commit các file trong phạm vi, giữ nhánh `asf/<task>`, chuyển đúng SHA cho reviewer rồi chạy evaluator đã ghim. Nếu reviewer sai SHA/bỏ test hoặc verifier thất bại, pipeline không được đánh dấu sẵn sàng. Xem `$STATE/runs/<task>.json`. Không dùng receipts như bằng chứng đã chạy lệnh khi chúng chỉ ghi lỗi/auth hoặc timeout.

## 3. Mở Draft PR

```sh
python3 publish_draft.py --repo "$REPO" --state-dir "$STATE" --policy "$POLICY" \
  --github-repo "$GH_REPO" --task "$TASK" --base-branch main \
  --title "Implement approved change" --confirm-draft
```

Lệnh đọc evidence hiện tại từ SQLite, kiểm tra nhánh/commit, tạo nhánh theo điều kiện remote chưa có (không ghi đè), mở **draft** và kiểm lại đích. Nếu base đổi, phải kiểm lại trên base mới; không ghi đè nhánh có sẵn. Nếu mạng mất sau thao tác, xem GitHub trước; bản ghi remote trùng SHA được dùng lại, không cố push khác vào cùng nhánh. Không tự merge. Không tự gửi toàn bộ spec hoặc dữ liệu Issue ra ngoài.

## 4. CI và staging

Repo Factory có job `factory-v03-required-verification` với quyền đọc, không deploy. Trên repo đích, chủ repo cài workflow kiểm thử phù hợp và đặt required check nếu muốn ép luật trên GitHub. Tóm tắt job ghi SHA được checkout và head/base của PR riêng biệt; không dùng chữ xanh của commit khác để duyệt. Bản v0.3 **không** tự sửa branch protection.

Nếu đã có một preview HTTPS công khai, bất biến và có quyền kiểm tra, phía deploy phải cung cấp `/.well-known/factory-deployment.json` và `/healthz`, mỗi endpoint có `revision`, `deployment_id`, `fixture_id`; health thêm `"status":"ok"`. Không dùng endpoint do chính ứng viên tự khai làm nguồn độc lập.

```sh
python3 staging_check.py --url "$STAGING_ORIGIN" --revision "$DEPLOYED_SHA" \
  --deployment-id "$DEPLOYMENT_ID" --fixture-id "$FIXTURE_ID"
```

Staging checker chỉ kiểm ID và health được quan sát, không chứng minh toàn bộ sản phẩm chạy đúng, không ký artifact và không tự deploy. Không có staging thật thì ghi *chưa kiểm chứng*, không gán PASS. Người duyệt kiểm cả local receipt, CI trên đúng cây tích hợp và kết quả staging trước khi merge/phát hành.

## Dừng hay mở rộng

Chọn trước 3–5 task nhỏ cùng nhóm. Cặp A/B giữ cùng model, repo, dữ liệu và evaluator: A bàn giao tay, B dùng Factory. Ghi phút người chủ động thao tác, wall time, số lượt fail/rework, chi phí đo được của **mọi** lượt trên mỗi task chấp nhận và độ đúng. Lần đầu chỉ là smoke test, không phải chứng minh ROI. Xem [nghiên cứu mới](V03_RESEARCH.md).
