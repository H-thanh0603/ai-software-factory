# Factory Control Room

Giao diện Control Room tĩnh: đọc biên nhận do người vận hành chọn và mô phỏng AI Software Factory bằng HTML, CSS, JavaScript và SVG. Hai góc nhìn mô phỏng (2D và 3D isometric) dùng chung một mô hình trạng thái.

## Chạy ở máy local

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Mở `http://127.0.0.1:8000`. Chọn một trong bốn kịch bản, chạy hoặc tua từng bước, rồi bấm vào trạm hoặc sự kiện để xem điều kiện và dữ liệu mẫu. Kịch bản đạt kết thúc ở trạng thái **chờ người duyệt**; lỗi trước sẽ đánh dấu các trạm sau **không chạy**.

## Nạp bằng chứng từ máy

Mục **Nạp bằng chứng** nhận tệp JSON schema 1: một biên nhận sự kiện đã lược thông tin (cùng định dạng `telemetry.py append --receipt`) hoặc một báo cáo smoke rút gọn từ `live_smoke.py` mỗi tệp. Chọn tối đa 40 tệp (8 KiB/tệp), bấm **Nạp tệp đã chọn**, rồi lọc Mẫu, Local hoặc Live. Tệp trùng không tăng số lượng; tệp sai bị từ chối cả lượt nạp và không thay đổi danh sách trước đó.

Nguồn Live là nhãn do tệp khai báo, không xác minh chữ ký, không chứng minh toàn bộ nhật ký, và không cho biết hoạt động đang diễn ra. Phiên xem không tải tệp lên, ghi vào SQLite, tạo báo cáo hay lưu qua lần tải lại. Không cần cung cấp khóa, đường dẫn repo, tên người, hay log thô. Bấm **Xóa khỏi phiên** để dọn dữ liệu trong tab. Chỉ dùng trên máy tin cậy; không đưa tệp live có thông tin riêng lên repo công khai.

## Kiểm tra

```sh
node --check dist/model.js
node --check dist/app.js
node --test tests/*.test.js
```

Test bảo vệ các trạng thái kết thúc, tua lại, số lượt agent, và quy tắc chặn khi sai SHA, không có test hoặc workspace chỉ đọc.

Không tự kết nối log, không gọi model, không thực hiện lệnh GitHub, không merge hoặc deploy. 3D là hình chiếu isometric của sáu trạm, không cần WebGL hay thư viện bên ngoài.
