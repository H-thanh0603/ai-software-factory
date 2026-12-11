# Thay đổi

## v0.3
- Thu nhận một Issue đã duyệt; controller tự chuyển đúng SHA giữa hai phiên Codex có giám sát.
- Ghim nhánh được duyệt trước khi push / tạo Draft PR, với kiểm tra lại base.
- Sổ hạn mức lượt/thời gian, CI quyền đọc và staging health/identity checker.
- Mở rộng tài liệu vận hành, nghiên cứu và phép thử âm. Không tự merge hoặc deploy.

## v0.2
- Ghim policy và bảo vệ file; lưu bằng chứng chạy check tại đúng SHA, spec và phiên review.
- Git worktree riêng, timeout, giới hạn output, không lấy exit 0 thay cho số test thực.
- Thêm kế hoạch chạy thủ công cho Codex, OpenCode và Antigravity.
- Thêm nghiên cứu, ma trận lựa chọn công cụ, demo phủ trường hợp sai và pilot hai agent phụ riêng.
- Không bật CI hosted, không gọi tài khoản vendor hoặc tự merge/deploy.

## v0.1
- Prototype hàng đợi SQLite, chống tự review, từ chối revision cũ và ghi phê duyệt.
