# QC Turbo và chạy tiếp

- Mặc định tối đa 5 đơn đồng thời; có thể chọn 1 hoặc 3.
- Worker dùng kết nối riêng, được tạo trên luồng giữ khóa kho trước khi chạy.
- Các worker lấy đơn từ hàng đợi chung. Worker xong nhận đơn tiếp theo, không chờ các đơn đã chia sẵn.
- Sau đơn lỗi hoặc đơn mất hơn 30 giây, tạm nghỉ nhận đơn mới 2 giây. Đây là giảm nhịp, không thay đổi số worker và không đảm bảo WMS không giới hạn yêu cầu.
- Receiving có một lượt đầu và tối đa 3 lượt thử lại. Chỉ thử theo kiểm tra kết quả/biên nhận hiện có; không gửi lại thao tác chưa rõ kết quả một cách mù quáng.
- Sau khi dừng, nút Run đổi thành “Chạy tiếp đơn chưa xong”. Giữ các bước QC/Judging/Receiving đã hoàn thành.
- Hiển thị mã đơn đang chọn để quét SKU. Trạng thái từng dòng chỉ hiện bước hoàn tất và lỗi cần xử lý.
- Âm báo chưa tích hợp: tài nguyên Sound chưa lưu được về máy.

Kiểm thử dùng WMS giả lập; chưa xác minh tốc độ và giới hạn tải trên WMS thật. Không thay đổi nghiệp vụ mail, Sheet, rack hoặc đối soát.
