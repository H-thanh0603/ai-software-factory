# Pilot đối chứng: người điều phối và Factory

Chỉ bắt đầu khi `live_smoke.py --confirm-live` trên **checkout sạch** có builder,
reviewer đúng SHA và bộ kiểm chạy đủ 9/9. Có thể chuẩn bị trước, không đánh dấu
`live` khi chưa có model thật. Đây không phải benchmark production hay cam kết tiết kiệm.

## Khóa trước khi chạy

Dùng một repository thử thuộc quyền quản lý của anh, tài khoản được phép và
một phiên bản model cố định. Với từng task, đóng băng commit nền, spec, bộ kiểm
ngoài checkout và SHA-256 tương ứng. Cả hai nhánh phải nhận cùng nội dung,
quyền, ngân sách và model cho từng vai trò. Quy trình thủ công vẫn có builder
và reviewer độc lập; khác biệt đang đo là ai điều phối, không phải có/không review.

Các task nhỏ đề xuất dưới đây là **dữ liệu giả**. Nếu đổi task, khóa tập mới
trước khi thấy kết quả. Không có khách hàng, giao dịch, khóa hay deploy thật.

| Task | Cổng chấp nhận | Chạy trước |
|---|---|---|
| Phí giao hàng | Dưới ngưỡng mẫu 699.000 VND tính 30.000 VND; tại/vượt ngưỡng tính 0; giữ nguyên subtotal. | Thủ công |
| Thế hệ RAM | Hai SKU mẫu D4/D5 cho kết quả khác nhau; thiếu SKU không kết luận tương thích. | Factory |
| Báo giá | Ghi giá thực có trong catalog mẫu; món thiếu giá phải đánh dấu chưa có, không cộng thành 0. | Thủ công |
| Tồn kho | Từ chối đơn mẫu nếu SKU có số lượng 0; không làm giảm tồn hoặc thay đổi SKU khác. | Factory |
| Phân trang | Khi đổi trang vẫn giữ bộ lọc, sắp xếp ổn định; không lặp/mất hàng ở biên. | Thủ công |

Đây là 5 task khác nhau, không phải 5 lần lặp một case. Dùng checkout và lịch
sử model tách riêng, không cho lượt thứ hai đọc code, kết quả hoặc review
của lượt đầu. Không đổi oracle sau khi xem kết quả.

## Ghi nhận

- Ghi tổng thời gian từ lúc giao đến khi đạt hoặc dừng, và thời gian người thao tác;
  ghi cả lúc xin quyết định, sửa thủ công, làm lại, thất bại và tất cả lượt review.
- Giữ chặn do hết quota hoặc lỗi host. Ghi `null` khi không quy được USD;
  không suy ra 0 từ gói thuê bao hoặc quota. Không chép prompt, token hay stderr
  nhạy cảm vào repo công khai.
- Dừng đợt khi không còn ngân sách đã được duyệt hoặc không có môi trường
  được phép. Không tự đổi sang tài khoản/provider trả phí.
- Dùng schema trong `examples/paired-cost-fixture.json` để ghi số đo,
  chạy `measure.py --require-live` rồi `quality_gate.py --require-live`.
  Dùng `--max-wall-ratio 0.50 --max-cost-ratio 0.70` nếu đánh giá mục tiêu
  giảm 50% thời gian tổng và 30% USD/task chấp nhận (xác lập trước đợt chạy).
- Năm cặp là pilot để tìm điểm nghẽn, không đủ để chứng minh độ tin cậy rộng.
  Báo cả số task đạt và mẫu số; đừng dùng trung bình chỉ trên các lượt thành công.

Nếu vẫn bị `provider_diagnostic.builder = host_storage_read_only`, chạy lệnh
smoke trong terminal được phép trên máy đã đăng nhập Codex với vùng lưu trữ
ghi được. Không tắt sandbox, không truyền token. Chỉ dùng JSON đã lọc để
đối chiếu; lần đó chưa cho ra candidate thì chưa có dữ liệu cho A/B.
