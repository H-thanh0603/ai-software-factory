# Một vòng thí điểm có người kiểm soát

Đầu tiên chạy `python3 demo.py`. Sau đó chọn **một task nhỏ** trên bản sao repo anh sở hữu, không có secret. Ba nhãn `codex-builder`, `opencode-reviewer`, `operator` là ví dụ; chúng không xác thực người đăng nhập.

## 1. Chuẩn bị
Chọn commit gốc và đánh dấu spec bắt buộc, ca phải qua, ca phải fail. File policy và evaluator nằm trong thư mục anh kiểm soát ngoài checkout builder. Trong JSON thật, dùng đường dẫn tuyệt đối đến chương trình/evaluator đáng tin; thay các placeholder trước khi chạy.

```json
{
  "schema_version": 1,
  "protected_paths": ["AGENTS.md", "tests/acceptance/"],
  "trusted_files": {"/approved/verify.py": "<sha256 của evaluator>"},
  "checks": [
    {"id":"acceptance","argv":["/usr/bin/python3","-B","/approved/verify.py"],
     "timeout_s":30,"evidence":"json"}
  ]
}
```

Với JSON, verifier in đúng một object stdout như `{"ran":9,"passed":true}` và trả 0 khi thành công. `ran:0`, JSON thiếu, quá thời gian hoặc process lỗi không thể pass. Có thể dùng mode `unittest` để đọc số tests chạy; `exit` chỉ thêm để lint/build, không đủ làm bằng chứng duy nhất. Đặt timeout và số check sao cho **lease dài hơn tổng thời gian chạy** cộng thời gian review. Mặc định chỉ giữ môi trường tối thiểu; không đưa secret vào allowlist.

## 2. Tạo và giao nhiệm vụ
Dùng cùng ba tham số với mọi lệnh:

```sh
FACTORY=/path/to/ai-software-factory/factory.py
REPO=/path/to/your/disposable-repo
DB=/operator/private/factory.sqlite3
POLICY=/operator/private/policy.json
f() { python3 "$FACTORY" --repo "$REPO" --db "$DB" --policy "$POLICY" "$@"; }

f create my-task --base "$(git -C "$REPO" rev-parse HEAD)" --spec /operator/spec.md --rubric /operator/rubric.md
f agent-plan codex builder --worktree /path/to/builder --prompt /operator/prompt.md
```

Agent builder chỉ nhận spec và worktree. Operator xem lại lệnh, tự mở agent, yêu cầu commit; **agent không cần thấy DB, policy hay bộ kiểm bên ngoài**. Lấy SHA full và nộp:

```sh
f submit my-task --head "$HEAD_SHA" --builder codex-builder
f claim --task my-task --reviewer opencode-reviewer --wait 15 --lease 900
f status my-task
```

## 3. Reviewer và kiểm tra
Reviewer đọc spec, rubric và diff của đúng SHA trong phiên độc lập ở checkout riêng; gửi nhận xét cho operator. Không dùng lời builder làm bằng chứng. Operator tạm nạp token của kết quả `claim` qua môi trường cục bộ, không commit hoặc chia sẻ; đặt `REV` theo số revision.

```sh
f verify my-task --revision "$REV" --head "$HEAD_SHA" --reviewer opencode-reviewer
f report my-task --revision "$REV" --head "$HEAD_SHA" --reviewer opencode-reviewer \
  --verdict pass --evidence /operator/review.md
unset FACTORY_LEASE_TOKEN
f approve my-task --revision "$REV" --head "$HEAD_SHA" --approver operator
```

Verify đỏ trả exit 2 và ghi bằng chứng; dùng `report --verdict fail` khi cần sửa, hoặc `blocked` khi thiếu điều kiện. Không báo pass cho kiểm sai hoặc bỏ qua ca. Mỗi claim chỉ được khởi chạy verify một lần; nếu môi trường lỗi, đóng lượt là blocked rồi tạo task mới, hoặc để claim hết hạn để người khác nhận lại. Kiểm tra vị trí revision bằng `f status my-task`. Approval không sửa Git. Nếu muốn GitHub CI, dùng workflow mẫu `ci/github-actions.example.yml` (chép vào `.github/workflows/` khi anh muốn bật) trong repo riêng và cấu hình branch protection sau khi kiểm bằng pass/fail/missing, không tự mở repo công khai hoặc deploy.

## 4. Đo trước khi mở rộng
Ghi `task, commit, tool/model, test, chấp nhận lần đầu?, phút người, thời gian chờ, chi phí mọi lượt, lỗi`. Đối chứng với cùng hai vai trò, repo và phép kiểm nhưng bàn giao thủ công. Một thí điểm không đủ kết luận tiết kiệm chi phí.
