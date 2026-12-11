# Pilot ghép cặp: Codex thủ công và Factory

Đây là **bộ thử quy trình bàn giao**, không phải chứng minh Factory tiết kiệm chi phí trong production. Chỉ chạy trên Linux/POSIX, từ gốc repository, với Python 3.10+, Git và Codex CLI đã đăng nhập theo cơ chế chính thức. Không điền API key. Máy phải có quyền ghi thư mục tạm và hỗ trợ sandbox Codex. Không có push, deploy, GitHub calls hoặc tích hợp mạng ngoài việc gọi model qua CLI chính thức.

## Cách chạy

```sh
campaign="$HOME/asf-paired-01"             # phải chưa tồn tại và ngoài mọi repo đang làm việc
python3 -m pilot.paired --state "$campaign" init --model MODEL_SLUG_CO_TRONG_CODEX
python3 -m pilot.paired --state "$campaign" run --confirm-live
python3 -m pilot.paired --state "$campaign" record --human-active-seconds SO_GIAY_THUC_DO
# Lặp lại run và record cho từng arm (10 arm, không có lệnh tự chạy cả đợt).
python3 -m pilot.paired --state "$campaign" export > pilot-receipts.json
python3 measure.py pilot-receipts.json --require-live
```

- `init` không gọi model. Chỉ xác nhận một arm mỗi lần; tối đa hai lượt/công việc (builder và reviewer), 70 giây mỗi lượt, khóa không chạy song song trong cùng campaign. Lượt thật có thể dùng quota, thời hạn cục bộ không phải giới hạn thanh toán. Không tự retry; campaign bị ngắt giữa các bước phải đối soát thủ công, không xóa dấu bắt đầu để chạy lại rồi làm mất các lần thử.
- Dùng đồng hồ riêng để đo giây **thao tác thực của cùng một người**, không tính thời gian chờ model; script tự đo wall time từ trước dispatch/ghi dấu tới kết quả kiểm. Không ước lượng phép đo chưa có. Lưu thời gian thao tác cho cả lượt không đạt.
- Chỉ thêm `--build-usd` hoặc `--review-usd` vào lệnh `record` nếu biết số USD riêng cho lượt đó. Không có giá thì bỏ cờ (null); chỉ nhập 0 nếu quan sát được 0. Nếu CLI cung cấp token, thống kê có chọn lọc được giữ riêng trong `provider-diagnostics.json`; **token không phải USD**. Trường `elapsed_ms` trong tệp này là số mili giây do provider ghi nhận cho toàn bộ một lần gọi Codex CLI, gồm cả thời gian ngoài suy luận. Giá trị thiếu hoặc không hợp lệ được lưu là `null`. Trường này không đo thời gian làm việc của con người hay chi phí và không xuất hiện trong bản export chính thức. Không gửi ảnh hóa đơn, tài khoản, prompt riêng hoặc trạng thái terminal vào receipt.
- Manual: operator mở đúng candidate và nhập toàn bộ SHA để giao reviewer trong 45 giây (có thể nhìn diff ở terminal khác bằng `git -C "$campaign/MA_TAC_VU/manual/repo" show SHA`). Nếu nhập sai/hết giờ, arm không đạt và vẫn giữ thời gian/chi phí đã thử. Factory tự chuyển SHA qua queue. Hai arm dùng cùng adapter, sandbox, model, prompt hợp đồng, Git base, oracle và giới hạn thời gian.
- Thứ tự cố định luân phiên thủ công → Factory rồi Factory → thủ công để giảm ảnh hưởng thứ tự, nhưng không loại bỏ việc người vận hành nhớ bài. Giữ cùng người, phần cứng và điều kiện; đừng xem đáp án và đừng sửa test giữa hai arm. Hai checkout riêng không chứa repo, .env hay Git remote của anh.
- Oracle ghim SHA-256 và dùng đúng candidate SHA theo runner của Factory. Chỉ chấp nhận hàm Python thuần một biểu thức với cấu trúc công bố trước. Oracle diễn giải cây cú pháp, không import hay chạy mã model tạo ra. Năm bài: ngưỡng phí vận chuyển, hạn bảo hành, tồn kho cần nhập, chiết khấu hai bậc, tiền cọc làm tròn; mỗi bài 9 ca. Lượt nghiệm thu kém một ca không được coi đạt dù reviewer nói pass.
- `export` chỉ thành công sau đủ 10 arm có quan sát, giữ cả thất bại và xuất định dạng `measure.py`. Log mặc định nằm ngoài repo; lưu riêng và không commit. Chưa có số liệu live từ việc kiểm thử bộ công cụ này. Khi kết thúc, không dùng một đợt toy tasks làm kết luận chung: lặp lại trên mấy thay đổi thật nhỏ cùng người/model/ngân sách, thêm kiểm tra độc lập do người sở hữu giữ, và báo đầy đủ sai số, can thiệp lẫn bỏ cuộc.


Kết quả xuất ghim SHA của chính Factory; đổi mã giữa đợt thì dừng, không gộp hồ sơ
hai phiên bản. Báo cáo tách cặp cả hai đạt, chỉ Factory đạt, chỉ thủ công đạt,
và cả hai không đạt. Một task mất tiêu chí bắt buộc dù tổng số task đạt bằng
nhau vẫn là lỗi chặn nghiệm thu.


Phạm vi cú pháp: phép so sánh nhận toán hạng nguyên với một hoặc hai toán tử
(`0 <= n <= 24` hợp lệ). Các toán hạng đều được kiểm, kể cả sau điều kiện sai.
Oracle vẫn diễn giải AST, không thực thi mã ứng viên. Không cấp lại điểm cho
biên nhận cũ khi spec hoặc hash oracle thay đổi; chạy lại cả hai nhánh.
