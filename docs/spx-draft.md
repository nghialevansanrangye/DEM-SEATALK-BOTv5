# Chỉnh bản nháp đối soát SPX

Sau đối soát, bảng Chat hiển thị danh sách đơn dư. Xóa dòng hoặc thêm mã,
bấm **Cập nhật**, xem nội dung mail rồi **Xác nhận gửi bản này**.
Sửa mã bằng cách xóa mã cũ và thêm mã mới. Nút **Mở bản nháp SPX** phục hồi
bản đang lưu; **Hoàn tác chưa lưu** bỏ những thay đổi chưa cập nhật.

- Đơn có trạng thái gốc Return SOC Returned được giữ trong file dù xóa khỏi bảng.
- Đơn trạng thái khác bị xóa/thêm tương ứng trong file và nội dung mail.
- Returned luôn được loại khỏi phần đơn dư trong mail, kể cả còn hiện trong bảng.
- Mã mới hoặc chưa rõ trạng thái được tra SPX trước khi lưu; lỗi tra cứu không đổi bản cũ.
- Các đơn thiếu và danh sách SPX bàn giao không sửa trong bảng đơn dư này.
- Không sửa Sheet nguồn, không gửi mail khi cập nhật, không chạy lại toàn bộ đối soát.

Module [handover_draft](../dem_bot/handover_draft.py) quản lý phép chiếu,
phiên bản và cập nhật pending của owner. Giao diện dùng API desktop đã xác thực.
Compare, update và confirm được tuần tự hóa trong tiến trình; xác nhận từ bảng
phải khớp revision. Cơ chế chống gửi trùng Gmail hiện có tiếp tục áp dụng.
File bị sửa bên ngoài hoặc tài khoản Gmail đổi sẽ chặn cập nhật.

Bản pending tạo trước nâng cấp cần đối soát lại một lần để có dữ liệu gốc.
Thay đổi trên Sheet sau đối soát không tự nhập vào bản nháp này.

## Tra lại SPX

Nút **Tra lại mã chưa xác minh** chỉ tra mã chưa có trạng thái; giữ nguyên lựa
chọn thêm/xóa chưa lưu trên màn hình. Trạng thái mới được lưu vào bản nháp với
revision mới, chưa thay file hoặc nội dung mail. Cần bấm **Cập nhật** trước khi
xác nhận gửi. Nút có trạng thái đang xử lý và không nhận bấm lặp.

Sau đăng nhập SPX, lượt truy vấn tự thử lại mã unknown tối đa hai lần bổ sung
(chờ 1 rồi 2 giây). Mã đã xác minh không tra lại. Lỗi xác thực/quyền sau đăng
nhập được báo ra, không tự mở vòng đăng nhập vô hạn. Mã vẫn không tìm thấy
giữ trạng thái unknown, không tự chuyển thành đơn trạng thái khác.
