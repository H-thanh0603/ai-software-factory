# AI Software Factory v0.3

**Mục đích:** tái sử dụng coding agent anh đã có, nhưng không để lời “xong rồi” thay cho kiểm thử. Factory quản lý bàn giao và ghi bằng chứng cho đúng commit; người vận hành quyết định có merge hay không.

`Đặc tả + tiêu chí → builder → commit → hàng đợi → reviewer độc lập → kiểm tra tại đúng SHA → người duyệt`

## Chạy ngay

Cần **Linux/POSIX, Python 3.10+ và Git**. Không cần pip, Docker, key hay tài khoản để chạy demo.

```sh
python3 preflight.py
python3 -m unittest discover -s tests -v
python3 demo.py
```

Demo tạo repo tạm: chặn sửa file bảo vệ, từ chối tự review và lời báo pass thiếu kết quả, chạy bộ kiểm cho bản sai và bản sửa, từ chối kết quả cũ, rồi ghi phê duyệt **giả lập, không merge**. Không sửa repo đang có.

## Vòng lặp v0.3

- Intake Issue do operator chỉ định. Có so khớp tài khoản/repo và lưu snapshot; issue không có quyền chạy lệnh.
- Một lệnh có opt-in chạy **Codex builder → Codex reviewer phiên riêng → test độc lập**. Kiểm theo SHA và giới hạn file, số lượt, thời gian; chưa cưỡng chế giới hạn USD.
- Khi đủ bằng chứng, một lệnh riêng đẩy đúng nhánh rồi mở **Draft PR**; không merge. Workflow CI trên GitHub chỉ đọc. Staging checker xác nhận đúng deployment/fixture và health, không tự deploy.
- Chạy offline không cần tài khoản. Với Codex/GitHub thật, đăng nhập bằng công cụ chính thức trên máy của anh; xem [playbook v0.3](docs/V03_PLAYBOOK.md) và [nghiên cứu mới](docs/V03_RESEARCH.md) và [kiểm tra gói phát hành](docs/RELEASE_CHECK.md). OpenCode và AGY vẫn là bản nháp lệnh, chưa bật live trong runner.

## Bản này có gì?

- Nhận công việc từ một đặc tả và tiêu chí bất biến trong SQLite; sử dụng lease để hai reviewer không nhận cùng lượt và để khôi phục khi reviewer ngắt.
- Gắn mỗi lượt với commit SHA, nội dung tiêu chí, policy và claim cụ thể. Commit mới thay thế thì kết quả cũ không còn hiệu lực.
- Kiểm tra file bảo vệ trước khi vào hàng đợi. Chạy từng phép kiểm trên Git worktree sạch, detached và đúng SHA. Bằng chứng bắt buộc phải cho thấy có phép thử thực sự, không chỉ exit 0.
- Sinh bản nháp lệnh local cho Codex, OpenCode và Antigravity. **Bản nháp không gọi agent.** Với Codex, `pipeline.py --run-codex` là đường chạy thật riêng và cần operator chấp thuận.
- Phê duyệt chỉ là bản ghi local. Không tự merge, push, deploy, cấp quyền hay giữ API key.

[Hướng dẫn thí điểm](docs/WORKFLOW.md) · [Kiến trúc và giới hạn](docs/ARCHITECTURE.md) · [Lệnh agent](docs/ADAPTERS.md) · [Nghiên cứu](docs/RESEARCH.md) · [Chọn công cụ](docs/ADOPT_ADAPT_DEFER.md)

## Ranh giới

Không chạy factory trên code không tin cậy hoặc trong môi trường có bí mật. Worktree tách file, **không** phải sandbox của hệ điều hành. Operator phải giữ DB, policy, fixtures và evaluator bên ngoài repo do builder sửa; không cho builder quyền ghi vào đó. Danh tính CLI là nhãn tin cậy nội bộ, không phải đăng nhập hay RBAC. Đọc [kiến trúc](docs/ARCHITECTURE.md) trước khi đem vào repo thật. Không bật webhook chạy agent, không chạy provider nếu chưa opt in, không tự deploy.

## Nghiệm thu định lượng

Xem [Quality Lab](docs/QUALITY.md) để đo tốc độ cục bộ, thử độ đúng và memory, đối soát chi phí theo task đạt. CI offline không thay thế lượt Codex thật và đối chứng live.

## Bổ sung từ checklist nghiệm thu

- **Lập kế hoạch và chọn tài nguyên:** [mẫu luồng DAG](examples/WORKFLOW_MAINTENANCE.md)
  ghim danh mục và kiểm hash từng tài liệu cho phép. Sinh kế hoạch, không gọi agent,
  không tự chọn provider hay chạy tác vụ song song.
- **Quan sát:** [sổ sự kiện](docs/TELEMETRY.md) tách fixture/local/live, báo thiếu
  bằng chứng và không giữ log thô. Đây là sổ nhập bởi operator, chưa có cảnh báo
  hoặc Control Room nối sự kiện thật.
- **Diễn tập rollback:** `python3 -B ram_release_lab.py` kiểm bản mới và khôi phục
  đúng bản trước qua 11 ca RAM mẫu. Không phải rollout tới website hoặc production.
- **Nghiệm thu thật:** [quy trình đối chứng 5 task](docs/PAIRED_PILOT.md).
  Chỉ tính số đo live sau khi builder/reviewer/9 ca qua trên host được phép.

### Chạy kế hoạch mẫu

Run from the Factory checkout on Linux/POSIX with Python 3.10+:

```sh
python3 -B workflow_plan.py --request examples/workflow-request.json \
  --catalog examples/reuse-catalog.json \
  --catalog-sha256 24d176183cf673841b6b484c9aa119e37edda39e9095fab96ec6fccd3778ebdf \
  --resource-root .
```

This produces 8 planned nodes, including a combined exact-revision check and
human decision. Source paths/spec digests in the request are fixture metadata,
not proof the candidates exist. The catalog hash above is a sample pin; with
a different catalog, inspect and approve its contents before pinning it. Reuse
remains a recommendation, not an instruction to fetch, install or execute.


## Kiểm chứng với người vận hành

- [Pilot đối chứng chạy được](pilot/README.md): 5 task tổng hợp × 2 cách
  bàn giao, ghim mã nguồn Factory, model, Git base và oracle. Mỗi lượt live
  cần opt-in, nhánh thủ công cần một người thực sự đo thời gian thao tác.
- `dag_executor.py` gọi callback đã được người vận hành cấu hình trong Python,
  dừng ở mốc quyết định của con người. Test fixture không chứng minh tự động
  chạy nhiều Codex hay dùng với code không tin cậy.
- [Control Room](control-room/README.md) nhận JSON bằng chứng bằng thao tác
  chọn file local. Không upload, không đồng bộ tự động, không xác thực nguồn file.
- [Số token và thời gian Codex](docs/CODEX_USAGE.md) không thay cho hóa đơn USD.
