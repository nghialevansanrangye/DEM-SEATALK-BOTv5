# Máy quét Raw Input — beta.30

## Cách sử dụng

Trong QC, Arriving hoặc DEM BF, bấm **Máy quét USB** bên cạnh ô quét.
Quét cùng một tem hai lần, kiểm tra mã hiển thị đúng với tem rồi bấm
**Xác nhận máy quét**. Hai lượt ghép thử không thêm đơn và không cộng số lượng.
Sau đó chọn ô quét cần dùng. Một lần ghép dùng chung cho cả ba chức năng
trong cửa sổ DEM hiện tại. Bấm **Tắt máy quét** để nhập tay/dán mã như trước.
Ghép lại sau khi đóng/mở app hoặc tải lại trang; không lưu đường dẫn thiết bị ra đĩa.

Yêu cầu: Windows, máy quét chế độ USB HID keyboard, cấu hình bàn phím US,
kết thúc mã bằng Enter. Hỗ trợ A–Z, 0–9, dấu gạch dưới và dấu gạch ngang,
tối đa 80 ký tự. Không hỗ trợ máy quét gửi mã qua cổng COM hoặc tổ hợp Alt-code.
Máy gửi Tab cần cấu hình lại hậu tố Enter. Chế độ thủ công vẫn dùng như trước.

## Phạm vi và cấu trúc

- [raw_scanner.py](../dem_bot/raw_scanner.py): giải mã phím phần cứng, ghép thiết bị,
  phiên nhận ngắn hạn, hàng đợi có số thứ tự và xác nhận nhận mã.
- [raw_scanner_win32.py](../dem_bot/raw_scanner_win32.py): cửa sổ message-only và
  RegisterRawInputDevices/WM_INPUT. Chỉ giải mã khi cửa sổ DEM được xác nhận đang
  ở phía trước và giao diện vừa xác nhận ô quét được focus. Không hook bàn phím,
  không đổi bộ gõ toàn hệ thống, không ghi log phím.
- [raw-scanner.js](../dem_tool/public/raw-scanner.js): khóa nhập thường tại ba ô quét
  khi Raw Input bật; nhận mã và dùng lại form QC/Arriving hoặc makeScan của DEM BF.
  Ô tìm kiếm, ghi chú, đăng nhập không bị khóa. Không thêm API WMS mới.

Giao diện Chrome là tiến trình riêng, do đó receiver dùng RIDEV_INPUTSINK và kiểm
tra cửa sổ phía trước trước khi giải mã. Không dùng RIDEV_NOLEGACY toàn tiến trình.
Ô nhập readonly cùng bộ chặn sự kiện tại ô quét ngăn đường nhập thường xử lý thêm
một lần; dữ liệu Raw Input chỉ đi vào luồng đã có bằng cách gọi rõ ràng.

Phiên nhận hết hạn sau một giây không được gia hạn; đổi ô/đổi focus bỏ dữ liệu chờ
của ô cũ. API chỉ nằm trong loopback đã xác thực của desktop. Một cửa sổ giữ phiên;
cửa sổ mới có thể ghép lại sau năm giây cửa sổ cũ không còn gửi yêu cầu.
Không nhận lại một event ID, nhưng hai lượt quét cùng SKU có ID khác nhau vẫn được
xử lý hai lần. DEM BF xử lý tuần tự, gia hạn phiên nhận độc lập với thời gian tra SKU.

Nếu mất kết nối hoặc hàng đợi đầy, dừng quét và kiểm tra kết quả trước khi quét lại.
Không tự chuyển sang nhận chuỗi đã qua bộ gõ. Đổi ô khi đang quét có thể bỏ lượt đó;
phải chờ chọn đúng ô rồi quét lại nguyên tem. Không tự ghép ký tự thiếu hoặc bỏ dấu.

## Kiểm chứng

Kiểm thử decoder, ghép thiết bị, giới hạn hàng đợi, mã nguyên vẹn, thời gian hết hạn,
nhận đúng ô, chống phát lại và tách thiết bị nằm trong
[test_raw_scanner.py](../tests/test_raw_scanner.py). Có smoke test đăng ký/hủy receiver
Win32 thật với danh sách cửa sổ cho phép rỗng, không thu nhận bàn phím người dùng.

[raw_scanner_browser.html](../tests/raw_scanner_browser.html) dùng dữ liệu API giả
và giả lập focus desktop để kiểm tra UI, bảo toàn ghi chú tiếng Việt, IME beforeinput,
Enter thông thường, hai lượt quét giống nhau, phản hồi trùng, đổi ô và BF tra chậm.
QC và Arriving có các bộ hồi quy riêng chạy thêm module mới ở trạng thái tắt.

Nghiệm thu máy quét + UniKey thật: **chưa thực hiện**. Smoke test Win32 và mô phỏng
trình duyệt không thay thế kiểm thử thiết bị. Cần thử mã chữ có Telex/VNI, mã số,
SKU có `_`, quét liên tục, chuyển QC/Arriving/BF, rồi gõ Remark tiếng Việt.

Tài liệu nền: [Microsoft Raw Input](https://learn.microsoft.com/en-us/windows/win32/inputdev/using-raw-input).

## Kết quả bản beta.30

- Toàn bộ Python: 952 ca chạy, 950 đạt, 2 bỏ qua. Sau bổ sung kiểm tra khôi phục
  trình duyệt và kiểm tra đầu vào, nhóm Raw Input 25/25 đạt.
- Coverage hai module mới: tổng 85%, phần giải mã/phiên nhận 95%, Win32 72%.
  Nhánh đọc packet từ thiết bị thật chưa được kiểm chứng bằng thiết bị.
- Trình duyệt: 21 kiểm tra Raw Input giả lập; QC 35 kiểm tra cũ và 20 kiểm tra
  đơn đầu tiên/lưu chậm; Arriving 31 kiểm tra cũ — tất cả đạt.
- Black, Ruff, Mypy cho phần mới đạt. Build và kiểm tra dữ liệu riêng trong gói đạt.
- Self-check EXE đạt: khởi động, UI riêng, tài nguyên, lệnh, đóng ứng dụng.
- App đang mở không bị thay thế hoặc đóng. Bộ cài mới cần được cài trước khi sử dụng.
