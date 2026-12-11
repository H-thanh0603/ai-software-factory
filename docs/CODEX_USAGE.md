# Token do Codex CLI báo

`live_smoke.py` ghi `provider_elapsed_ms` và `provider_usage_tokens` theo
vai trò. Các bộ đếm lấy từ [sự kiện JSONL của Codex](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs);
thiếu sự kiện kết thúc, timeout hoặc dữ liệu sai kiểu thì `null`.
Token cache là một phần của input, không cộng thêm lần nữa. Bộ đếm không
đại diện cho số tiền; USD vẫn `null` khi chưa có hóa đơn quy thuộc. Không
đọc hoặc lưu transcript, stdout thô hay thông tin đăng nhập.


### Khi review không đạt

Với `pipeline.py`, mở biên nhận cục bộ `runs/<task>.json` trong thư mục state.
`review_handoff` ghim SHA bị chặn, verdict và tối đa ba phát hiện có đường dẫn tương đối,
dòng (nếu biết), hành vi mong đợi và quan sát được. `no_findings` nghĩa là reviewer trả
verdict cũ mà không nêu được lý do; không được coi là pass. Biên nhận này dành cho người
vận hành: không đính vào PR hay đưa nguyên văn vào lệnh hoặc prompt sửa mã tự động.
Lý do review không thay thế bộ kiểm độc lập, không tự retry, push, merge hoặc deploy.


### Sửa lại một lần (chủ động bật)

Thêm `--repair-once` vào `pipeline.py` nếu chấp nhận tối đa bốn lượt model
(builder, reviewer, repair builder, repair reviewer). `--max-seconds` phải đủ cho
bốn lượt theo `--timeout`; đây không phải giới hạn USD. Nếu không bật, mặc định
vẫn tối đa hai lượt. Chỉ sửa khi reviewer trả `fail` trên đúng commit kèm
vị trí trong phạm vi file đã duyệt. Agent sửa bắt đầu từ commit bị chặn, nhận
vị trí đã kiểm tra và spec/rubric; không nhận văn bản tự do từ reviewer làm lệnh.
Commit mới phải qua review và bộ kiểm ghim. Nếu bị chặn lần nữa, thiếu bằng chứng,
lượt chạy lỗi hoặc test bắt buộc báo fail, dừng chờ người vận hành.
Biên nhận giữ cả SHA bị chặn và SHA thay thế. Luồng này không push, merge hay deploy.
