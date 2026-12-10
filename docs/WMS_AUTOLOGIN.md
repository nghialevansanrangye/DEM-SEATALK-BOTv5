# Tự đăng nhập WMS khi check qua SeaTalk

## Thiết lập

1. Mở DEM, bấm Đăng nhập WMS và kết nối tài khoản một lần để tạo hồ sơ riêng.
2. Vào Cài đặt → Tổng quan → Tự đăng nhập lại WMS.
3. Nhập User ID và mật khẩu WMS, bấm Lưu tự đăng nhập.
4. Giữ máy và DEM đang chạy để nhận lệnh từ SeaTalk.

Thông tin được lưu bằng Windows Credential Manager, gắn với thư mục dữ liệu
và ID tài khoản WMS đã xác minh. Không ghi mật khẩu vào JSON, SQLite, log,
localStorage hay gói phát hành. Đăng xuất WMS hoặc bấm Xóa thông tin đã lưu
sẽ xóa thông tin tự đăng nhập. Mật khẩu không được trả lại qua API giao diện.

## Luồng xử lý

- Ưu tiên phiên API và hồ sơ Chrome đã lưu.
- Nếu cần, một worker phục hồi dùng Chrome ẩn. Chỉ điền thông tin trên origin
  `https://wms.business.accounts.shopee.com`, đường dẫn `/authenticate/login`.
- Form User ID/Password và nút submit đã được quan sát trên trang WMS thực tế.
  Worker chỉ submit mật khẩu một lần trong mỗi lượt, kể cả khi mất phản hồi.
- Phiên mới phải khớp ID tài khoản cũ và được WMS xác minh riêng từng kho.
- Các lệnh check chờ worker phục hồi rồi tiếp tục. Khi việc đọc Onhand bị từ chối
  do hết phiên, check khởi động lại một lần từ đầu với dữ liệu nhất quán.
- Không tự gửi lại QC/Judging/Receiving hay thao tác ghi chưa rõ kết quả.
- Phục hồi đợi tác vụ đang giữ kết nối kết thúc, giữ các bản nháp và receipt.
  Lượt thất bại chờ 15 phút trước lần tự thử tiếp theo. Đóng app, đăng xuất
  hoặc xóa thông tin tự đăng nhập hủy kết quả phục hồi đến muộn.

## Cấu trúc

- [wms_autologin.py](../dem_bot/wms_autologin.py): Credential Manager, ràng buộc tài khoản, script form.
- [wms_login.py](../dem_bot/wms_login.py): cửa sổ do DEM quản lý, tự điền, kiểm tra lại phiên.
- [desktop.py](../dem_bot/desktop.py): cấu hình, điều phối và chờ phục hồi.
- [wms_sessions.py](../dem_bot/wms_sessions.py): kết nối lệnh đang chờ với bộ phục hồi của đúng owner.
- [autologin-settings.js](../dem_tool/public/autologin-settings.js): phần cài đặt trên giao diện hiện có.

## Phạm vi kiểm chứng

Đã quan sát form WMS thật mà không nhập thông tin đăng nhập. Kiểm thử chức năng
dùng Credential Manager giả lập, phiên giả lập và form ngoại tuyến. Chưa kiểm
chứng đăng nhập thành công bằng tài khoản thật của người dùng; cần người dùng
lưu thông tin trong giao diện DEM để thử toàn luồng.
