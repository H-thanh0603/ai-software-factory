# Giao việc cho CLI đang có, không mua thêm dịch vụ

`adapters.plan(provider, role, worktree, prompt, *, model=None)` tạo **phiếu bàn giao**, không gọi model, đọc file, lấy API key hay tiếp xúc mạng. Nhận `codex`, `opencode`, `agy`; hai vai trò `builder` và `reviewer`. Worktree là đường dẫn của người chạy, không được module kiểm tra. Model mặc định là lựa chọn của CLI; nếu cần so sánh chi phí/chất lượng, pin model đã xác nhận có trong tài khoản và ghi lại phiên bản CLI. Không có tự động fallback sang model trả phí.

| CLI và nguồn chính thức | Hợp đồng cho phiên bản này | Điểm phải kiểm tra |
| --- | --- | --- |
| [Codex: non-interactive](https://developers.openai.com/codex/noninteractive/) | `exec`, task qua stdin; JSONL. Builder dùng `workspace-write`, reviewer `read-only`. | Trước khi gọi thật, kiểm tra cấu hình sandbox và integrations. Cờ giao diện đã đối chiếu với CLI cục bộ; không chạy model. |
| [OpenCode V2: commands](https://opencode.ai/docs/cli/commands), [agents](https://opencode.ai/docs/agents/) | `run --standalone`, `--format json`, agent `build` hoặc `plan`; chỉ V2. Thay marker cuối `argv` bằng `handoff_text` như **một** đối số, không ghép thành chuỗi shell. | `standalone` tách server, không tách quyền hệ điều hành. `plan` có thể ghi plan file và có shell tùy chính sách. Nếu bản đang cài thiếu cờ thì dừng hoặc giao tay, không hạ mức bảo vệ. |
| [Google Antigravity: headless](https://antigravity.google/docs/cli/headless/), [FAQ](https://antigravity.google/docs/faq/) | Một user event + newline trên stdin, stream JSON hai chiều; `--mode default --sandbox --print-timeout 10m`. | Chỉ dùng CLI chính thức và cơ chế đăng nhập của nó. Terminal sandbox không khóa ghi toàn bộ repository. Tool bị từ chối có thể vẫn exit 0. Không tái dùng hay trích xuất token. |

## Quy trình thủ công cho một thay đổi nhỏ

1. Người điều phối chọn một ticket, mô tả hành vi mong muốn, tiêu chí nghiệm thu, thư mục được sửa và revision gốc. Không dán credential, dữ liệu khách, hay toàn bộ .env.
2. Dùng `plan(..., "builder", ...)`; kiểm tra toàn bộ JSON **cục bộ**. `argv` không chứa nội dung ticket, nhưng `stdin/handoff_text` chứa nó: không đẩy cả phiếu lên log chung. Đọc lại quyền sandbox, model, quota và thời gian chạy trước khi vận hành CLI riêng. Ví dụ: ticket “giỏ 699.000₫ miễn phí; 698.999₫ cộng 30.000₫”.
3. Nếu vận hành thủ công: chỉ dùng repo tin cậy; dùng worktree sạch; lưu revision sau khi builder hoàn tất. Không dùng checkout, cấu hình plugin, credential hệ thống hay lịch sử chat của builder làm môi trường xác nhận độc lập. Tránh profile có công cụ ngoài đã được cấp quyền rộng. Worktree không phải sandbox.
4. Tạo phiếu reviewer riêng cho **SHA sau sửa**, tiêu chí gốc và đường dẫn liên quan. Môi trường reviewer cần checkout chỉ đọc, không secrets và tách process khi cần đảm bảo cứng; không coi câu “đừng sửa” là chốt kỹ thuật.
5. Một chương trình kiểm thử do bên độc lập quản lý phải tự kiểm tra đúng revision và các điều kiện; giữ kết quả đậu/rớt/không chạy riêng. SHA đổi thì chứng cứ cũ hết hiệu lực. Người sở hữu quyết định merge. **Có JSON, exit 0, hay lời xác nhận của agent đều chưa đủ.**
6. Ghi nhận số lần sửa, phút người dùng, thời gian chờ và chi phí đã biết của mọi lần chạy. Không biết giá/quota thì ghi “chưa rõ”, không ghi 0.

### Ví dụ sử dụng không cần cài provider

```python
from adapters import plan
p = plan("codex", "reviewer", "./worktrees/ticket-17", "Check shipping at 698999 and 699000 VND.")
print(p["argv"])          # danh sách tham số, không phải lệnh shell
print(p["verification"])  # không thực thi, không có bằng chứng pass
```

**Vai trò các công cụ sẵn có:** Paradev có thể là giao diện con người mở/điều phối phiên; không cần thay hàng đợi factory. Mistral là lựa chọn model khi chính CLI và tài khoản hỗ trợ, không suy ra miễn phí. Hermes, n8n, Make có thể nhận tín hiệu trong giai đoạn sau; không được tự xác nhận ticket hay thay test runner. Không cài/chạy hoặc kiểm tra phiên đăng nhập của bất kỳ dịch vụ nào trong bộ thử offline. Chưa xác minh phiên bản các CLI/quota trên máy của anh; riêng OpenCode và AGY mới đối chiếu tài liệu hãng. Khi xây executor sau này phải có timeout toàn tiến trình, phạm vi công cụ/mạng, bảo vệ credential, ngân sách, cách hủy, và tách bằng chứng khỏi dữ liệu provider tự báo.
