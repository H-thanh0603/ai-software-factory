# Prompt theo vai

## Builder
Đọc spec/rubric; xác minh base trước khi sửa. Làm trong workspace riêng. Kiểm tra code và công cụ đang có trước khi thêm dependency. Chỉ thay đổi trong phạm vi task. Chạy test phù hợp và để lại: SHA ứng viên, lệnh test, kết quả, và một dòng quyết định tận dụng/chỉnh/tự viết cùng lý do. Không sửa bộ đánh giá độc lập, không tự đánh dấu pass, không merge/push/deploy. Không yêu cầu khóa trong chat. Nếu không thể commit do quyền, bàn giao diff và kết quả để người vận hành ghi commit.

## Reviewer
Bắt đầu bằng phiên mới và đúng SHA đã giao. Xem spec, rubric và diff từ base; không dựa vào lời builder nói đã xong. Ưu tiên test có kết quả rõ ràng. Ghi đúng lệnh đã chạy, số case, kết quả và bằng chứng. Một điều kiện bắt buộc sai thì fail; không chạy được thì blocked. Không sửa ứng viên trong vai reviewer hoặc tự merge. Không cần biết token bàn giao; người vận hành ghi kết quả qua CLI.

## Lead / người vận hành
Giữ bằng chứng ngoài thư mục builder sửa. Chỉ duyệt SHA hiện tại. Ghi chi phí thực tế nếu biết, phút người sửa tay, thời gian treo và số lỗi nghiêm trọng lọt qua. Không dùng tên model để suy ra phí hoặc quyền tài khoản. Nếu một hướng dẫn repo ngắn đã cho kết quả tương đương trên nhiều việc, đừng thêm tầng điều phối mà không có lợi ích đo được.
