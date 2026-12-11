# Factory Control Room

Giao diện mô phỏng AI Software Factory bằng HTML, CSS, JavaScript và SVG. Hai góc nhìn (2D và 3D isometric) dùng cùng một mô hình trạng thái và nhật ký.

## Chạy ở máy local

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Mở `http://127.0.0.1:8000`. Chọn một trong bốn kịch bản, chạy hoặc tua từng bước, rồi bấm vào trạm hoặc sự kiện để xem điều kiện và dữ liệu mẫu. Kịch bản đạt kết thúc ở trạng thái **chờ người duyệt**; lỗi trước sẽ đánh dấu các trạm sau **không chạy**.

## Kiểm tra

```sh
node --check dist/model.js
node --check dist/app.js
node tests/model.test.js
```

Test bảo vệ các trạng thái kết thúc, tua lại, số lượt agent, và quy tắc chặn khi sai SHA, không có test hoặc workspace chỉ đọc.

Không đọc log thật, không gọi model, không thực hiện lệnh GitHub, không merge hoặc deploy. 3D là hình chiếu isometric của sáu trạm, không cần WebGL hay thư viện bên ngoài.
