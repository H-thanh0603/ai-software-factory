# Kiểm tra gói phát hành và lượt Codex thật

## Staging của công cụ dòng lệnh

PR chạy job `factory-v03-required-verification` trên bản ghép của PR với nhánh đích. Job kiểm thử xong rồi đóng gói **đúng commit đã kiểm** một lần bằng Git. Artifact chỉ chứa file Git theo dõi, không chứa khóa, cache hoặc cấu hình từ máy người vận hành.

Job `factory-v03-staging-package-smoke` chạy trên máy GitHub khác, **không checkout repo**. Nó tải artifact theo ID từ job trước, tự tính SHA-256 của file tải về, kiểm commit ghi trong tar, rồi giải nén và chạy CLI từ gói đã tải. Dữ liệu mẫu kiểm tra bản sai bị chặn, bản đúng được qua, kết quả cũ không dùng lại được và không merge. Muốn xem kết quả, mở Checks → staging package smoke và tìm `STAGING_PACKAGE_OK`.

Staging còn phải có `STAGING_RECOVERY_OK checks=7`: khôi phục một bản sao SQLite vào tệp khác sau khi reviewer đã có bằng chứng xanh rồi dừng; cấp phiên review mới cho **cùng commit**; chặn cả token cũ và bằng chứng xanh cũ; chạy kiểm lại; chỉ ghi duyệt, không merge, và không thay đổi trạng thái gốc. Phép thử giữ nguyên Git objects và chính sách đã ghim. Nó không chứng minh khôi phục khi mất Git objects, hỏng ổ đĩa hoặc môi trường production.

Đây là staging cho **gói CLI** trên môi trường tạm, không phải môi trường staging của website, không ký gói, không chạy model và không deploy production. Kiểm website staging vẫn dùng `staging_check.py` với URL/ID thật do người vận hành chọn.

## Chạy thử hai phiên Codex thật trên Linux

Từ đầu nhánh PR mới nhất, trong terminal có quyền ghi vào thư mục tạm và Codex CLI đã đăng nhập chính chủ:

```sh
python3 live_smoke.py
python3 live_smoke.py --confirm-live
```

Lệnh đầu chỉ xem kế hoạch. Lệnh có xác nhận tạo repo tạm, chạy một builder và một reviewer, tối đa 70 giây mỗi lượt, rồi kiểm chín ca từ bộ chấm do người vận hành giữ. Không dùng repo công việc của anh, không push, không merge, không deploy, không gửi dữ liệu thật. Chỉ chia sẻ kết quả JSON nếu cần chẩn đoán, không gửi token. Hạn mức provider thật vẫn phụ thuộc tài khoản; giới hạn thời gian không đồng nghĩa chặn phí USD.

Trước khi duyệt, cần chứng minh hai điều độc lập: **gói đã kiểm ở job staging** và **lượt Codex thật tạo được commit, reviewer xem đúng SHA, chín ca thực thi đều đạt**. Kết quả offline hay chữ xanh ở job khác không thay cho lượt Codex thật.
