# Bộ nghiệm thu định lượng

Có hai trạng thái khác nhau: **kỹ thuật offline đạt** và **nghiệm thu sử dụng thực tế đạt**. CI xanh ở trạng thái đầu không thể thay thế trạng thái sau.

| Hạng mục | Kiểm được ngay | Chỉ chốt khi có bằng chứng thật |
|---|---|---|
| Độ chính xác | Ca đúng phải qua; lỗi phí ship, RAM mơ hồ, dữ liệu không có, test rỗng và SHA cũ phải bị chặn. | Đo tỷ lệ task được chấp nhận lần đầu và sau sửa, với bộ kiểm độc lập trên đúng phiên bản. Mọi tiêu chí bắt buộc đều phải đạt. |
| Tốc độ | p50/p95 theo mẫu, chỉ cho đường xác minh cục bộ Git/SQLite/evaluator; không gồm thời gian model. | Ghi riêng phút người thao tác và tổng thời gian kể cả đợi. So với đúng quy trình thủ công đang dùng. |
| Chi phí | Tính tổng mọi lượt và chia cho số task đạt. Giá thiếu là `null`; không suy ra USD từ giờ chạy hoặc coi quota là chi phí bằng 0. | Ghi chi phí quy thuộc được của cả builder, reviewer, lượt thất bại và làm lại. Không tuyên bố tiết kiệm nếu thiếu dữ liệu. Factory chưa cưỡng chế trần USD của nhà cung cấp. |
| Memory | Lưu bài học có SHA ứng viên và hash bằng chứng, tra đúng dự án/phiên bản; thử đọc sau khi tắt tiến trình và xóa. | Người vận hành duyệt từng bài học và có thể dùng lại khi chuẩn bị spec. Không tự nhét ghi chú vào prompt, không cam kết model sẽ nhớ đúng. |

## Chạy các phép kiểm từ một checkout Git sạch

```sh
d="$(mktemp -d)"
python3 -B quality_lab.py --iterations 7 > "$d/lab.json"
python3 -B memory_probe.py > "$d/memory.json"
python3 -B quality_gate.py --lab "$d/lab.json" --memory "$d/memory.json" \
  --source "$(git rev-parse HEAD)"
python3 -B measure.py examples/paired-cost-fixture.json
```

Thử thêm `--require-live` cho `quality_gate.py`: không có hai báo cáo thật thì nó **trả mã khác 0 và không cho qua**. GitHub Actions xuất JSON đo được trên SHA đã checkout. Số đo tốc độ thay đổi theo máy, tải và bản Git. Không dùng kết quả này để dự đoán năng suất production.

## Khi có máy chạy provider thật

1. Chạy `python3 live_smoke.py --confirm-live` ở repo thử, xem đúng 2 lượt và 9/9 ca, giữ JSON. Thủ công đối soát tài khoản, môi trường, SHA và bằng chứng; chỉ xử lý dữ liệu mẫu/được phép.
2. Chọn trước tối thiểu 5 task khác nhau, từ cùng commit, cùng model và bộ kiểm. Chạy bàn giao thủ công và bàn giao bằng Factory trong checkout độc lập. Đảo thứ tự trên một phần task để giảm hiệu ứng quen bài. Không thay đổi bộ kiểm sau khi xem điểm.
3. Ghi theo schema của `examples/paired-cost-fixture.json`, điền `factory_source_revision` bằng SHA Factory sạch dùng cho cả nhóm, và dùng nhãn `live` chỉ khi thật sự chạy. Bản mẫu chỉ minh họa: tổng $3.75/3 task đạt = $1.25 mỗi task, không phải $0.75. Chi phí $0.75 kia đã bỏ lượt thất bại.
4. Chạy `measure.py --require-live` với receipts thật (tệp đối số trước hoặc sau cờ). Cấp thêm `--smoke smoke.json --paired paired.json --require-live` cho `quality_gate.py` và review bằng chứng. Ghi nhận theo đúng host/model; việc shell này báo hợp lệ không xác thực ai tạo receipt.

Mốc ban đầu **cho pilot**, không phải cam kết: không giảm số task đạt, thời gian người thao tác tối đa 80% baseline, thời gian chờ tổng tối đa 110%, chi phí mỗi task đạt không vượt baseline. Ngưỡng thay được trước khi đo. Nếu đạt nhưng chi phí chưa biết, báo chưa nghiệm thu, không thay unknown bằng zero.

## Memory có kiểm soát

Dùng `python3 factory_memory.py --help`. DB nằm ngoài checkout, chỉ operator ghi; không cất token, transcript hoặc dữ liệu khách. Chọn project và version rõ. Thêm bài học với `add`, chứng cứ và `--confirm`; tra theo `query --version ...`; xóa bằng `forget ... --confirm`. Hết hạn sẽ không được trả về. Chứng cứ cần do người ghi kiểm lại; hash không chứng minh nguồn và việc xóa không xóa các bản sao lưu.
