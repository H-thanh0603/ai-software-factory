# Pilot có builder và reviewer độc lập

Repo Git tạm, task duy nhất: tính phí giao hàng giả lập. Không dùng NẾP Studio hay dữ liệu giao dịch thật.

- Base: `70deedb0313f3b90d60022bafe98adcb271e2260`.
- Candidate: `86992bc9a9b3b66a0caab3f80fb6a5312dc45141`.
- Agent phụ builder và reviewer là hai phiên khác nhau (GPT-6.2 Astra, mức Ultra), được Dot điều phối thủ công. Builder chỉ thay `shipping.py`, smoke 16/16 tự báo. Reviewer kiểm tra chính commit, chỉ thấy một file thay đổi và tự kiểm 20/20 ca. Không dùng số tự báo của builder làm điều kiện pass.
- Operator dùng CLI Factory submit → claim → verify → report. Evaluator thứ ba do operator viết trước và giữ ngoài vùng builder chạy 13 ca, gắn kết quả với đúng SHA, policy, spec và lease. Trạng thái dừng ở `ready_for_approval`. Không có approval thật, merge, push hoặc deploy. Xem bản ghi có SHA trong `pilot-status.json`.
- Đây là kiểm thử luồng thủ công với agent phụ thật; **không** chứng minh factory tự gọi agent, chạy Codex/OpenCode trên tài khoản của anh, rẻ hơn, hoặc chạy được production.
