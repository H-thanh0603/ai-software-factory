# Token do Codex CLI báo

`live_smoke.py` ghi `provider_elapsed_ms` và `provider_usage_tokens` theo
vai trò. Các bộ đếm lấy từ [sự kiện JSONL của Codex](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs);
thiếu sự kiện kết thúc, timeout hoặc dữ liệu sai kiểu thì `null`.
Token cache là một phần của input, không cộng thêm lần nữa. Bộ đếm không
đại diện cho số tiền; USD vẫn `null` khi chưa có hóa đơn quy thuộc. Không
đọc hoặc lưu transcript, stdout thô hay thông tin đăng nhập.
