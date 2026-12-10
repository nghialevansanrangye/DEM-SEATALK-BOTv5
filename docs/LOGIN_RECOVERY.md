# Phục hồi đăng nhập DEM — beta.19

Ngày kiểm chứng: 05/12/2026.

## Hành vi mới

- DEM giữ hồ sơ Chrome riêng trong thư mục dữ liệu người dùng. Đóng app không xóa hồ sơ; không truy cập hồ sơ Chrome cá nhân.
- Lần đầu đăng nhập bằng bản mới tạo hồ sơ này. Phiên cURL cũ vẫn dùng được, nhưng chưa có hồ sơ trình duyệt thì không thể tự phục hồi bằng Chrome.
- Kiểm tra định kỳ đọc danh tính/quyền kho. Lỗi mạng, 403, phản hồi chưa xác định và cooldown không được chuyển thành hết phiên.
- HTTP 401 hoặc retcode hết phiên đã biết báo cho bộ điều phối kiểm tra. Không tự gửi lại POST nghiệp vụ.
- Khi cần, một worker mở Chrome ẩn, dùng hồ sơ đã đăng nhập để lấy phiên, xác minh cùng tài khoản và kho. WMS yêu cầu OTP/đăng nhập thực thì người dùng bấm Đăng nhập WMS để mở cửa sổ có giao diện.
- Phục hồi chờ các scope WMS hiện tại hoàn tất; chỉ thay kết nối kho yêu cầu. Cookie kho còn lại, nháp QC, số lượng kiểm, rổ và receipt nghiệp vụ không bị xóa.
- Hủy/đăng xuất loại bỏ kết quả đến muộn. Dấu thu hồi hồ sơ được ghi bền trước khi dọn dữ liệu; phiên API cũ không thể quay lại khi khởi động lại. Kết nối thủ công mới đã xác minh vẫn được lưu riêng, không tự hồi sinh hồ sơ đã thu hồi.

## Phân chia trách nhiệm

| Module | Trách nhiệm |
| --- | --- |
| [wms_profile](../dem_bot/wms_profile.py) | Kiểm tra đường dẫn, khóa thread/process, nhận diện profile bận, thu hồi và dọn hồ sơ riêng |
| [wms_login](../dem_bot/wms_login.py) | Browser visible/headless, CDP, giới hạn thời gian, cookie WMS có metadata, account/kho và probe cuối |
| [direct_wms](../dem_bot/direct_wms.py) | Health có trạng thái rõ, HTTP cookie jar từng kho, tín hiệu cần phục hồi và thay riêng candidate đã xác minh |
| [desktop](../dem_bot/desktop.py) | Một lượt phục hồi, chờ tác vụ đang dùng WMS, generation chống kết quả muộn, thông báo trong DEM |
| [remembered_wms](../dem_bot/remembered_wms.py) | Snapshot API mã hóa Windows DPAPI; hồ sơ Chrome do Chrome quản lý riêng |

Không đưa cơ chế Central Hub, chép cookie kho, đánh đồng 403/hết phiên, tắt Chrome theo tên hoặc khai báo phiên hợp lệ chỉ vì có cookie từ phần mềm tham khảo vào DEM.

## Kết quả kiểm chứng

- Lượt toàn dự án: **824 test chạy, 822 đạt, 2 bỏ qua**, không failure/error.
- Sau sửa đổi cuối về thu hồi/kết nối thủ công: **149 test liên quan đạt**; gồm đăng nhập, profile, transport, controller, health, logout và recovery.
- Mypy: **16 module đạt**. Ruff và Black đạt ở lượt kiểm tra cuối; không tuyên bố toàn bộ dự án được kiểm tra kiểu.
- PyInstaller tạo gói riêng tại `dist/login-candidate/DEM Workspace`.
- EXE self-check: `ok=true`; startup, UI nội bộ có xác thực, tài nguyên, lệnh nội bộ và shutdown đạt. Dùng dữ liệu tạm.
- Kiểm tra gói phát hành: đạt các quy tắc phát hiện dữ liệu riêng, bao gồm profile Chrome và hồ sơ đã thu hồi.
- Không chạy WMS/Sheets/SeaTalk thật; không thay bản app đang dùng và không chỉnh sửa dữ liệu kho.

Các kiểm thử mới bao gồm: health 403/network/cooldown không logout; hai kho độc lập; đang xử lý thì không thay phiên; chỉ một worker phục hồi; hủy trước/sau probe và trước commit; profile bị thu hồi giữa bước kiểm tra và mở browser; khóa profile bận; endpoint CDP cũ hoặc sai; tài khoản khác bị từ chối; cURL mới sau logout vẫn khôi phục được qua API; không đưa profile vào gói phát hành.

## Giới hạn

- Đây là bằng chứng offline, chưa nghiệm thu WMS thật hoặc khả năng duy trì phiên suốt ca. WMS quyết định thời hạn và có thể yêu cầu OTP.
- Phục hồi phải đợi scope nghiệp vụ hoàn tất; nếu tác vụ đang chờ phản hồi WMS, chưa thể thay cookie ngay.
- Sau phục hồi, thao tác ghi chưa rõ kết quả vẫn phải đi qua cơ chế receipt/đối chiếu hiện có; không tự bấm Run hoặc lặp lại toàn bộ đơn.
- Bản đang chạy không tự được nâng cấp. Chạy bản mới sau khi tác vụ hiện tại kết thúc; lần đăng nhập đầu bằng bản mới tạo hồ sơ riêng.

Xem [kiến trúc chung](ARCHITECTURE.md) và [hướng dẫn kết nối](../README.md).
