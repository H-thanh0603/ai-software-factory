# Điều kiện bắt buộc

- DDR4 và DDR5 sai thế hệ phải bị loại.
- SKU đúng thế hệ chỉ được trả về kết quả trong phạm vi generation_only.
- Không suy ra đúng khi thiếu RAM generation, model mơ hồ, sai SKU hoặc dữ liệu mâu thuẫn.
- Bài test độc lập chạy ngoài bản sửa; review đúng SHA.
- Nếu có giao diện, kiểm thêm rằng kết quả tích cực cũ biến mất khi nhập model mơ hồ.
