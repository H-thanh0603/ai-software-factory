# Kiến trúc v0.2

## Ba ranh giới
1. **Điều phối:** SQLite trên một máy, giao dịch ghi ngắn bằng `BEGIN IMMEDIATE`, sự kiện append theo thứ tự; builder nộp SHA full, reviewer khác nhãn nhận lease, operator thứ ba ghi approval. Không khóa DB trong lúc chạy phép kiểm. Sau kiểm tra, xác nhận lại claim, lease và SHA trong giao dịch trước khi lưu bằng chứng.
2. **Kiểm chứng:** policy JSON do operator quản lý; từ chối đổi file bảo vệ trong diff base → candidate (bao gồm xóa/đổi tên). Mỗi phép kiểm dùng checkout riêng theo SHA, timeout và giới hạn output. Cần ít nhất một check có count kết quả. Hiện không lưu output thô, chỉ lưu verdict, mã lỗi, thống kê, digest. Ghim file evaluator bên ngoài bằng `trusted_files` khi có thể.
3. **Agent:** có thể thay agent mà không đổi schema. Các bản nháp lệnh chỉ để operator đối chiếu và tự chạy. Agent không cầm khóa phê duyệt. Kênh thông báo hoặc phần mềm điều phối bên ngoài không được làm nguồn trạng thái thứ hai.

## Trạng thái chính
`open → waiting_review → ready_for_approval → approved`. Kết quả âm: `changes_requested` hoặc `blocked`. Lease hết hạn thì trả lại hàng đợi; ba lần hết hạn cùng revision thì dừng. Commit khác làm revision cũ stale. Lượt review mới phải có evidence mới, không lấy lại của lease cũ.

Approval chứng minh việc đã qua quy trình ở SHA đã ghi, **không** chứng minh đã merge hoặc cây khi merge có cùng hành vi. Nếu branch đích tiến thêm, tạo revision nghiệm thu dựa trên cây tích hợp mới (và tạo task mới khi task cũ đã đóng); chạy lại các phép kiểm.

## Mô hình tin cậy
- Chỉ dùng một operator hoặc nhóm tin cậy trên cùng máy. File DB, checkout evaluator và config cần đặt ngoài checkout của agent. Không dùng SQLite qua NFS để điều phối nhiều host.
- Checkout sạch, biến môi trường giảm và timeout không thay thế sandbox/VM. Code test có thể chạy cùng quyền người vận hành. Không chạy branch không tin cậy như fork hoặc chứa script chưa xem. Không đưa secrets vào argv, spec, evidence hoặc prompt. Không chia sẻ claim token.
- Policy có SHA nội dung, không có chữ ký. Ghim evaluator không ghim toàn bộ toolchain, dữ liệu và dependencies; cần pin chúng riêng, giữ môi trường audit độc lập, và giữ quyền ghi ngoài tầm builder. Báo cáo text của reviewer không phải kết quả tự động.
- Tracker không có RBAC, quota/budget cưỡng chế, trigger GitHub/Hermes, phê duyệt qua ứng dụng, thông báo ngoài, deploy hoặc dashboard. SQLite không chứng minh hai tên là hai người/process khác nhau.
- CLI v0.2 bắt buộc policy khi tạo/duyệt; task v0.1 còn để đọc audit, không được duyệt qua CLI v0.2. Hãy tạo task mới có policy. API Python giữ tương thích cho test v0.1, không dùng làm cổng truy cập trực tiếp cho agent.

## Mở rộng có điều kiện
Đo tỉ lệ qua lần đầu và phút thao tác của người trước. Khi một workflow thật có bằng chứng giảm công, ưu tiên lần lượt: (1) broker runner tách quyền; (2) launcher có lease/giới hạn và đo chi phí; (3) GitHub PR required checks, webhook inbox/outbox; (4) worker phân tán và Postgres khi thực sự vượt giới hạn của một máy. Không dùng lượt demo để tuyên bố cải thiện tốc độ.
