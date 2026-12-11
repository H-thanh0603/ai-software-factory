# Kiểm chứng v0.3

- Chạy toàn bộ unittest và demo bằng Python/Git trên máy phát triển. Kiểm bằng fixture: builder→reviewer tự chuyển đúng SHA, scope change, stale reviewer, verifier đỏ, không replay sau lỗi chưa rõ, và điều kiện mở draft. GitHub bridge được thử với adapter giả lập. Staging checker được thử với fixture; không dùng dữ liệu mua bán hay production.
- Đã **thử một lượt local Codex thật** cho bài tính phí giao hàng tổng hợp trên repo tạm. Builder thoát mã 1 (runner ghi `provider_error/provider_exit`); controller dừng trước commit/review, đã ghi 1 lượt, không coi chi phí chưa đo là 0 và không tự chạy lại. Đây là bằng chứng lỗi được chặn, không phải chứng minh đường Codex live chạy thành công.
- GitHub Actions và trạng thái merge candidate được xác minh riêng trên PR nếu có run; xem trang Checks. Staging công khai thực tế cần một endpoint/deployment do anh cung cấp. Không tự merge hoặc deploy.
