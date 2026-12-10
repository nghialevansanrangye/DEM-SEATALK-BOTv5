# Arriving trong QC — beta.25

## Phạm vi và thao tác

Chọn **QC · Judging · Receiving**, bấm nút **Arriving** để mở bảng phụ.
Đăng nhập bằng bộ đăng nhập hiện có; không có cookie, tài khoản hoặc trình duyệt
riêng cho Arriving. Đóng bảng để trở về QC; danh sách Arriving được giữ nguyên.

1. Chọn kho tự xác định hoặc VNDL/VNDB, nhà vận chuyển và Good/Damage của **kiện**.
2. Scan vận đơn/ASN: lưu ngay vào SQLite, chưa gọi WMS. Có thể nhập tối đa 500 mã
   từ clipboard hoặc một sheet XLSX/CSV có cột `Vận đơn` / `LM Tracking`.
3. Bấm **Chạy Arriving**. Lượt chạy lấy danh sách hiện tại, xử lý lần lượt.
   Scan thêm vẫn lưu ngay; các đơn mới chờ lượt tiếp theo.
4. **Dừng sau đơn này** không hủy POST đang gửi. **Thử lại / Đối chiếu** chỉ lấy
   đơn lỗi hoặc chưa rõ kết quả. Không tự chạy QC/Judging/Receiving.
5. Xuất Excel kèm trạng thái của mọi đơn trong bảng; bản in theo bộ lọc tìm kiếm.
   Số kiện trong Excel là 1 mỗi vận đơn, không phải số SKU.
6. Lưu trữ đơn hoàn tất ẩn khỏi bảng nhưng giữ bằng chứng gửi. Scan lại mã cũ
   khôi phục kết quả cũ, không gửi lại. Chỉ xóa đơn chờ hoặc lỗi rõ kết quả.

Danh sách tách theo tài khoản WMS. Đăng xuất không xóa dữ liệu; đăng nhập lại đúng
tài khoản để khôi phục. Không sửa Good/Damage của đơn đang chạy/đã nhận/chưa rõ kết quả.

## Ranh giới module

| Lớp | Trách nhiệm |
|---|---|
| [arriving-mode.js](../dem_tool/public/arriving-mode.js), CSS cùng tên | Giao diện và gọi API cục bộ; không giữ cookie WMS hay tự submit WMS |
| [local_ui.py](../dem_bot/local_ui.py), [desktop.py](../dem_bot/desktop.py) | Allowlist API riêng `arriving`, dùng bootstrap cookie và kiểm tra Origin sẵn có |
| [runtime.py](../dem_bot/runtime.py) | Tạo service khi cần, sở hữu vòng đời; đợi lượt đang xử lý trước khi giải phóng khóa dữ liệu |
| [arriving.py](../dem_bot/arriving.py) | Nhập đơn, chốt lượt, dừng/thử lại, chống gửi trùng |
| [arriving_repository.py](../dem_bot/arriving_repository.py) | SQLite riêng `arriving.sqlite3`; không sửa bảng QC, RI hoặc check gap |
| [arriving_wms.py](../dem_bot/arriving_wms.py) | Kiểm tra ASN, kho, tài khoản, kênh trả hàng và phản hồi WMS |
| [direct_wms.py](../dem_bot/direct_wms.py) | Hai endpoint Arriving cố định; giữ nguyên kết nối từng kho, khóa và cookie rổ hiện có |
| [arriving_files.py](../dem_bot/arriving_files.py) | Đọc file có giới hạn, xem trước mã; xuất XLSX bằng codec DEM |

Giao diện Arriving nằm trong dialog riêng, bên ngoài vùng điều khiển QC. CSS
được giới hạn cho giao diện Arriving và nút mở bảng. Module không dùng chung
draft hay hàng đợi scan với QC. Tài nguyên nằm trong
allowlist [assets.py](../dem_tool/assets.py), được kiểm tra khi đóng gói.

## Máy trạng thái và bằng chứng gửi

`pending → checking → submitting → done / error / uncertain`

- Trước `accept`, commit receipt khóa theo **account + kho + ASN**; mã vận đơn
  khác cùng ASN cũng không tạo lần gửi thứ hai.
- `retcode = 0` dạng số nguyên trên phản hồi accept mới xác nhận lần gửi thành công.
- WMS từ chối rõ bằng retcode: `error`, cho thử lại sau khi sửa điều kiện.
- Timeout, HTTP lỗi hoặc phản hồi hỏng sau khi gửi: `uncertain`, không phát lại POST.
- Đối chiếu `uncertain` chỉ đọc task QC; yêu cầu đúng ASN, kho và task có giá trị.
  Nếu chưa đủ bằng chứng, giữ nguyên `uncertain` để kiểm tra WMS, không đoán theo chữ
  `already` hoặc một mã trạng thái chưa có tài liệu.
- Khởi động lại: `checking` về `pending`; `submitting` về `uncertain`.
- Phiên/tài khoản được kiểm tra lại trong warehouse scope trước khi gửi.

Không chia sẻ worker hoặc draft với QC. Giao tiếp WMS dùng khóa scope hiện có nên
có thể chờ nếu một chức năng khác đang giữ kết nối cùng kho; không chạy POST tranh
chấp trên kết nối đang dùng. Bảng scan không chờ khóa WMS.

## Giao thức tham khảo và giới hạn

Endpoint được đọc từ bản RPA tham khảo, chưa chứng minh tương thích bằng một lượt
Arrive thật trên môi trường WMS hiện tại:

- `POST /api/apps/process/returninbound/arrival/scan_sheet_id`
- `POST /api/apps/process/returninbound/arrival/create_accept_reject_arrival`
- Đối chiếu bằng `GET /api/apps/process/returninbound/riqc/scan_sheet_id`.

Kho tự xác định chỉ ghi khi tìm được duy nhất một kết quả hợp lệ trong các kho
đã kiểm tra. Đơn có ASN rõ tiền tố kho chỉ tra kho đó. Không chọn phần tử đầu trong
danh sách nhiều ASN; không tự gán channel `50021`; không coi lỗi mạng local là thành công.
Good gửi `parcel_quality=0`; Damage gửi `1`. Nhà vận chuyển là thông tin trên bảng/
phiếu, không được dùng thay `return_channel_id` của WMS.

Nếu WMS không trả task QC sau Arrive, lần gửi mất phản hồi sẽ tiếp tục bị chặn.
Muốn mở rộng đối chiếu, cần bổ sung endpoint đọc có trạng thái nghiệp vụ đã xác
minh và test hợp đồng; không thêm nút bỏ qua receipt để gửi mù.

## Kiểm thử và bảo trì

- [test_arriving.py](../tests/test_arriving.py): nhập, trạng thái, khởi động lại,
  tài khoản, đổi kho, alias ASN, lỗi gửi, scan trong lượt, nhập/xuất file.
- [test_arriving_transport.py](../tests/test_arriving_transport.py): allowlist,
  tham số kho, cấm ghi qua phiên QC preview, giữ cookie rổ và Referer chức năng cũ.
- [test_runtime.py](../tests/test_runtime.py): route riêng, xác thực HTTP, tài nguyên
  đóng gói và database riêng.
- [arriving_browser_regression.html](../tests/arriving_browser_regression.html):
  kiểm tra giao diện offline bằng WMS giả; không gửi dữ liệu đến hệ thống thật.

Không dùng bản tham khảo hoặc các file giải mã trong gói phát hành. Thay đổi
schema Arriving trong tương lai phải có migration riêng; không xóa database
hoặc receipts khi nâng cấp.

## Kết quả xác minh beta.25 — 06/12/2026

- Ba agent thực hiện triển khai, rà soát lần một và rà soát độc lập lần hai.
  Thiếu trạng thái `aria-expanded` của nút mở bảng đã được sửa và kiểm tra lại.
- 43 kiểm thử Arriving, transport, runtime và tích hợp đạt. Kiểm tra riêng 27
  test Arriving/transport đạt; coverage bốn module Arriving là 93%.
- Mypy đạt trên 20 module cấu hình; Ruff trên file Python thay đổi đạt.
- PyInstaller, kiểm tra EXE (startup, private UI, assets, commands, shutdown)
  và kiểm tra dữ liệu riêng trong gói phát hành đều đạt.
- Đã cập nhật hồi quy trình duyệt cho modal, dữ liệu QC, scan, nhập danh sách,
  đóng/mở khi đang chạy. Chưa thực thi hồi quy trình duyệt và chưa chụp ảnh
  kiểm chứng bố cục vì yêu cầu chạy trình duyệt tạm bị từ chối quyền thực thi.
- Không chạy Arriving trên WMS thật trong lần thay đổi giao diện này.

## Kết quả xác minh beta.22 — 05/12/2026

- Toàn bộ hồi quy offline: 861 kiểm thử, 859 đạt, 2 bỏ qua.
- Coverage 4 module Arriving: 93% (339 câu lệnh, 23 chưa bao phủ).
- Mypy: 20 module trong cấu hình dự án đạt; Ruff trên các file thay đổi đạt.
- Giao diện offline: 17 kiểm tra đạt, gồm scan liên tục, scan trong lượt chạy,
  chuyển QC/Arriving, chống trùng và hộp nhập danh sách.
- PyInstaller: build thành công ở `dist/arriving22-candidate/DEM Workspace`.
- EXE self-check: startup, private UI, assets, commands, shutdown đều đạt.
- Kiểm tra riêng tư bản phát hành đạt. Địa chỉ Sheet chung của nhóm được giữ
  theo cấu hình đóng gói hiện có; không đóng gói database/phiên cá nhân.
- Chưa chạy Arriving thật trên WMS. Chưa thay thế hay khởi động lại bản đang làm việc.
