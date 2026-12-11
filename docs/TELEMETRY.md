# Sổ sự kiện Factory

`telemetry.py` ghi nhận bằng chứng **do người vận hành nhập**, không tự xác minh
webhook, người thao tác, deployment thật hay độ bao phủ. Hiện chưa nối vào
Control Room, cảnh báo hoặc đồng hồ DORA. Ba lớp `fixture`, `local`, `live`
được tách; không gắn nhãn `live` cho mô phỏng.

```sh
# DB riêng, nằm ngoài checkout công khai, trong thư mục chỉ operator truy cập.
python3 telemetry.py --db "$HOME/factory-private/events.sqlite" append --receipt start.json
python3 telemetry.py --db "$HOME/factory-private/events.sqlite" append --receipt finish.json
python3 telemetry.py --db "$HOME/factory-private/events.sqlite" report \
  --project-id 729fad30-3bbe-4812-bdf6-23892761f506 --evidence-kind fixture
```

Tạo thư mục riêng trước khi ghi. Một receipt JSON có:
`schema_version=1`, `event_id`, `project_id`, `subject_id` (UUIDv4),
`evidence_kind`, `domain` (run/incident/deploy/rollback),
`phase` (started/finished), và `occurred_at` dạng UTC
`YYYY-MM-DDTHH:MM:SSZ`. Mỗi lượt dùng cùng subject và hai event ID khác nhau.

- Run bắt đầu có `revision` đầy đủ. Kết thúc có `outcome`
  (accepted/rejected/blocked), `intervention` (none/occurred/unknown) và
  bắt buộc SHA ứng viên khi accepted.
- Incident kết thúc có `outcome` (recovered/escalated/unresolved).
- Deploy/rollback có `environment` (staging/production) và SHA đích trên cả
  hai sự kiện. Kết thúc có `outcome` (succeeded/failed/cancelled).
  Rollback thêm `deployment_id` của lượt deploy đã kết thúc cùng môi trường.
- Không lưu prompt, token, stderr, tên người, URL hoặc trường tùy ý. Đầu vào
  vẫn phải đến từ operator tin cậy; không đưa DB hoặc receipt có liên kết nội bộ lên GitHub.

Nếu chưa ghi hoặc còn lượt dở, báo cáo trả `not_recorded` hoặc `incomplete`
và không biến số liệu thiếu thành tỷ lệ 0. Tỷ lệ chỉ tính trên các lượt đã ghi,
không chứng minh toàn bộ hoạt động ngoài hệ thống.
