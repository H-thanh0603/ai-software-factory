# AI Software Factory v0.2

**Mục đích:** tái sử dụng coding agent anh đã có, nhưng không để lời “xong rồi” thay cho kiểm thử. Factory quản lý bàn giao và ghi bằng chứng cho đúng commit; người vận hành quyết định có merge hay không.

`Đặc tả + tiêu chí → builder → commit → hàng đợi → reviewer độc lập → kiểm tra tại đúng SHA → người duyệt`

## Chạy ngay

Cần **Linux/POSIX, Python 3.10+ và Git**. Không cần pip, Docker, key hay tài khoản để chạy demo.

```sh
python3 preflight.py
python3 -m unittest discover -s tests -v
python3 demo.py
```

Demo tạo repo tạm: chặn sửa file bảo vệ, từ chối tự review và lời báo pass thiếu kết quả, chạy bộ kiểm cho bản sai và bản sửa, từ chối kết quả cũ, rồi ghi phê duyệt **giả lập, không merge**. Không sửa repo đang có.

## Bản này có gì?

- Nhận công việc từ một đặc tả và tiêu chí bất biến trong SQLite; sử dụng lease để hai reviewer không nhận cùng lượt và để khôi phục khi reviewer ngắt.
- Gắn mỗi lượt với commit SHA, nội dung tiêu chí, policy và claim cụ thể. Commit mới thay thế thì kết quả cũ không còn hiệu lực.
- Kiểm tra file bảo vệ trước khi vào hàng đợi. Chạy từng phép kiểm trên Git worktree sạch, detached và đúng SHA. Bằng chứng bắt buộc phải cho thấy có phép thử thực sự, không chỉ exit 0.
- Sinh bản nháp lệnh local cho Codex, OpenCode và Antigravity. **Bản nháp không gọi agent.** Quy trình chuẩn: mở hai agent thủ công, cho factory giữ workflow và chạy kiểm tra.
- Phê duyệt chỉ là bản ghi local. Không tự merge, push, deploy, cấp quyền hay giữ API key.

[Hướng dẫn thí điểm](docs/WORKFLOW.md) · [Kiến trúc và giới hạn](docs/ARCHITECTURE.md) · [Lệnh agent](docs/ADAPTERS.md) · [Nghiên cứu](docs/RESEARCH.md) · [Chọn công cụ](docs/ADOPT_ADAPT_DEFER.md)

## Ranh giới

Không chạy factory trên code không tin cậy hoặc trong môi trường có bí mật. Worktree tách file, **không** phải sandbox của hệ điều hành. Operator phải giữ DB, policy, fixtures và evaluator bên ngoài repo do builder sửa; không cho builder quyền ghi vào đó. Danh tính CLI là nhãn tin cậy nội bộ, không phải đăng nhập hay RBAC. Đọc [kiến trúc](docs/ARCHITECTURE.md) trước khi đem vào repo thật. Không bật webhooks, gọi provider thật hay chạy CI hosted chỉ vì có file cấu hình mẫu.
