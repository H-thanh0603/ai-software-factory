# Cơ sở nghiên cứu và hướng phát triển

Đối chiếu nguồn gốc ngày 11/12/2026. Phần này giải thích các quyết định kỹ thuật, cách nghiệm thu và điều kiện để mở rộng AI Software Factory. Kết quả của các nhóm nghiên cứu **không phải** kết quả đo trên dự án này.

## Quyết định chính

Giá trị lâu dài của Factory là **bàn giao một thay đổi có thể kiểm chứng**, dù người viết dùng Codex, OpenCode hay một công cụ khác. Dùng Git để biết đang xét bản nào, SQLite để biết việc đang ở bước nào, và một bộ kiểm tra do người vận hành kiểm soát để biết bản đó có đúng yêu cầu không. Giữ khâu phê duyệt ở người vận hành.

Phạm vi v0.2 là một máy, một cơ sở dữ liệu local; người dùng mở các phiên công cụ theo hướng dẫn, không giả định Factory tự gọi nhà cung cấp. Bộ kiểm tra gắn với đúng SHA của ứng viên và kiểm soát đường dẫn được bảo vệ; reviewer độc lập đánh giá trước khi người vận hành ghi nhận phê duyệt. Chưa có tự merge, deploy, khởi chạy agent qua API hay số đo hiệu quả trên dự án thật. Các mốc bên dưới là kế hoạch nghiệm thu, không phải danh sách tính năng đã giao.

## Từ nghiên cứu đến quyết định kỹ thuật

| Nguồn gốc | Áp dụng vào Factory | Chưa nên làm hoặc suy diễn |
| --- | --- | --- |
| [Stripe Engineering: Minions, phần 2](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents-part-2) | Tách bước tất định (chuyển trạng thái, chạy kiểm tra, đối chiếu revision) khỏi bước cần suy luận (viết, đọc và nhận xét mã). Khi thử tự sửa, đặt giới hạn lượt; dừng và trả cho người vận hành khi hết lượt. | Không cần sao chép hạ tầng nội bộ Stripe. Kết quả vận hành của Stripe không dự báo tỷ lệ hoàn thành ở repo nhỏ. |
| [OpenAI: Harness Engineering](https://openai.com/index/harness-engineering/) và [Anthropic: Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) | Giữ đặc tả, quy tắc, bằng chứng, commit và tiến độ ở nơi phiên sau đọc lại được. README và `AGENTS.md` (nếu repo dùng) chỉ dẫn tới tài liệu có phiên bản. Giao một thay đổi đủ nhỏ cho mỗi lượt. | Không phụ thuộc chat cũ hay đưa toàn bộ tài liệu vào mọi prompt. Chưa cần bộ nhớ vector trước khi đo xem thông tin nào thật sự bị thất lạc. |
| [Anthropic: Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) và [Google Research: Grounding AI Agents in Contracts](https://research.google/pubs/grounding-ai-agents-in-contracts-an-empirical-evaluation-of-spec-driven-test-generation/) | Đặt kết quả quan sát được lên trên lời agent nói đã xong. Viết tiền điều kiện, kết quả đúng, trường hợp mơ hồ hoặc bị cấm trước khi builder làm. Chuẩn bị cả ứng viên đúng lẫn ứng viên sai có chủ ý để thử cổng kiểm tra. | Google báo cáo tăng 9,8 **điểm phần trăm** về phát hiện lỗi trong bộ thử của họ; không phải bảo đảm cho dự án này và không thay thế kiểm tra độc lập. |
| [Stripe Engineering: Integration Evals](https://stripe.dev/blog/stripe-integration-evals-methodology) | Tách tiêu chí bắt buộc khỏi góp ý chất lượng. Thiếu, bỏ qua hoặc lỗi một tiêu chí bắt buộc thì chưa đạt, kể cả khi các mục còn lại tốt. | Trong bộ đánh giá của Stripe, điểm trung bình cho tiêu chí bắt buộc là 78,1%, nhưng tỷ lệ đạt **toàn bộ** chỉ là 29,4%. Hai cách tính trả lời hai câu hỏi khác nhau; chênh lệch này không phải mức tăng do thêm công cụ. |
| [StrongDM: Digital Twin Universe](https://factory.strongdm.ai/techniques/dtu) | Dùng dữ liệu/mô phỏng cục bộ tại ranh giới với dịch vụ ngoài để phát triển rẻ, tái lập được. Phân biệt bằng chứng mô phỏng và bằng chứng kiểm trên môi trường thật được phép dùng. | Không nhân bản cả hệ thống đám mây. Một fixture qua kiểm tra không chứng minh provider thật đã chạy hay hợp đồng API còn khớp. |
| [Uber Engineering: Running a Software Factory Efficiently at Uber Scale](https://www.uber.com/us/en/blog/efficient-software-factory/) và [METR: We are Changing our Developer Productivity Experiment Design](https://metr.org/blog/2026-02-24-uplift-update/) | Ghi chi phí theo lượt và theo task được nhận. Đo phút người thao tác riêng với thời gian trôi qua. So sánh có đối chứng, chọn task trước khi biết kết quả. | Không sao chép hạ tầng quy mô Uber. METR chỉ ra thiên lệch chọn task/người tham gia và khó đo khi điều khiển agent song song; một demo không chứng minh tăng năng suất. |

## Thử xem Factory có tiết kiệm công thật không

**Câu hỏi:** Khi đã có hai phiên agent, Factory có giảm công điều phối mà vẫn giữ chất lượng không?

1. **Chọn trước 3–5 task nhỏ** để thử quy trình đo, chẳng hạn sửa lỗi làm tròn VND, thêm điều kiện lọc, và sửa hành vi tại biên phí giao hàng. Dùng repo thử nghiệm được phép, cùng commit gốc, đặc tả và bộ kiểm ngoài mã ứng viên cho cả hai cách. Bài thử nhỏ giúp phát hiện vấn đề trong cách đo; đừng dùng nó làm tuyên bố năng suất chung.
2. **So sánh hai cách trên từng task.** A: mở builder và reviewer riêng, chuyển việc bằng tay. B: vẫn cùng hai vai, công cụ/model, ngân sách và bộ kiểm, nhưng dùng Factory để bàn giao và ghi bằng chứng. Chạy trên bản sao riêng. Đảo thứ tự A/B trên các task, không chia sẻ lời giải giữa các lượt và ghi yếu tố gây nhiễu nếu có.
3. **Đo cái người dùng thực sự cần.** Ghi phút thao tác của người, thời gian từ lúc nhận tới lúc có kết quả, số vòng sửa, có vi phạm phạm vi hay không, và chi phí toàn bộ lượt kể cả lỗi, review, timeout và bỏ dở. Công thức: tổng chi phí các lượt / số task đạt. Nếu chưa biết chi phí thì ghi “chưa đo”; nếu không có task đạt thì báo `0/n` và tổng chi phí, không chia cho 0.
4. **Chấm độc lập, cùng luật.** Gắn kết quả với mã task, SHA gốc/SHA ứng viên, phiên bản bộ kiểm và nguồn bằng chứng (mô phỏng hoặc thực). Giữ bộ chấm ngoài checkout ứng viên; lưu kết luận và log đã bỏ bí mật. Chỉ mở rộng khi không thấy chất lượng giảm và phần công người tiết kiệm đủ bù cho chi phí tăng. Nếu chỉ giảm thời gian chờ mà người vẫn phải thao tác như trước, báo riêng.

Mẫu ghi một kết quả:

| Task | Cách | App/model và phiên bản | Đạt tất cả mục bắt buộc? | Phút người / phút trôi qua | Số lượt | Chi phí / độ phủ số liệu | Bằng chứng |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Mỗi task ghi hai dòng | A hoặc B | Ghi đúng lần chạy | Đạt / không đạt / bị chặn | Ghi riêng, không ước từ thời gian chạy | Cả lỗi và sửa | Thực đo / ước lượng / chưa đo | SHA, bộ kiểm, log |

## Lộ trình có điều kiện

| Mốc | Bằng chứng để qua | Quyết định sau khi qua |
| --- | --- | --- |
| **0. Luồng local** | Ứng viên đúng được reviewer chấp nhận; ứng viên sai, chạm đường dẫn bảo vệ hoặc thiếu kiểm tra bắt buộc bị giữ lại. Review cũ không còn hiệu lực khi SHA đổi. Phê duyệt được ghi, không tự merge hay deploy. | Đủ để thử trên repo được phép, chưa đủ để chạy mã chưa tin cậy. |
| **1. Thử với agent thật** | Dùng hai phiên riêng, một đặc tả và một repo thử nghiệm. Reviewer tái tạo bằng chứng cho cùng SHA. Người vận hành xem được kết quả và quyết định. Ghi rõ phiên bản, lỗi, chi phí đã biết và thao tác tay còn lại. | Nếu mở phiên thủ công là điểm nghẽn, thử đúng **một** adapter chính thức. Giữ đường thao tác tay khi công cụ đổi hoặc hết hạn mức. |
| **2. Chạy đối chứng và kiểm khi tích hợp** | So sánh A/B như trên; giữ kết quả xấu. Nếu nhánh gốc đổi, kiểm lại trên phiên bản tích hợp thực tế trước khi người vận hành merge. | Nếu Factory không giảm công, thu hẹp tính năng hoặc dừng mở rộng. Nếu có lợi, tự động hóa từng điểm nghẽn đo được. |
| **3. Mở rộng có lý do** | Có bằng chứng về nghẽn SQLite, nhiều máy thực sự cần nhận việc hoặc chi phí gọi model vượt ngưỡng. Có kế hoạch xác thực, cách ly worker, giới hạn chi phí và phục hồi. | Mới cân nhắc hàng đợi phân tán, Postgres, phân quyền hoặc định tuyến nhiều agent. |

**Ranh giới vận hành:** v0.2 dành cho máy và người vận hành đáng tin. Worktree và đường dẫn được bảo vệ giúp tổ chức mã, không cô lập mã chạy. Không đem bí mật hoặc quyền push/deploy vào bước thử; nếu phải chạy mã chưa tin cậy, dùng môi trường được cách ly thực sự, chỉ cấp quyền tối thiểu. Đổi model khi có lý do, nhưng một model khác vẫn không thay thế được bài kiểm hành vi độc lập.
