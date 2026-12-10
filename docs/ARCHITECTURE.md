# Kiến trúc DEM Workspace

Tài liệu này mô tả mã nguồn hiện tại. Việc build hoặc kiểm thử offline thành công không chứng minh phiên WMS thật còn hiệu lực.

## Các lớp và trách nhiệm

```mermaid
flowchart TD
  UI[Workspace / QC / Chat] --> HTTP[HTTP nội bộ có xác thực]
  SeaTalk[SeaTalk: nguồn lệnh đã cấu hình] --> Inbox[Inbox và hàng đợi bền vững]
  HTTP --> Services[Dịch vụ ứng dụng]
  Inbox --> Services
  Services --> QC[QC → Judging → Receiving]
  Services --> RI[RI → Sheet → Rack]
  Services --> GAP[Check gap theo kho và tháng]
  Services --> Mail[Chuẩn bị / xác nhận gửi báo cáo]
  QC --> Store[SQLite và nhật ký thao tác]
  RI --> Store
  GAP --> Store
  Mail --> Store
  QC --> WMS[Phiên và HTTP WMS dùng chung]
  RI --> WMS
  GAP --> WMS
  RI --> Sheets[Google Sheets]
  GAP --> Sheets
```

| Thành phần | Điểm mở rộng |
| --- | --- |
| [runtime](../dem_bot/runtime.py), [desktop](../dem_bot/desktop.py) | Vòng đời app, cửa sổ, bộ điều phối phiên. |
| [local_ui](../dem_bot/local_ui.py) | Bootstrap một lần, cookie riêng, kiểm tra Host/Origin và danh sách API desktop. |
| [context](../dem_tool/context.py) | Truyền controller, đường dẫn dữ liệu, tài nguyên và giới hạn vào từng HTTP server. Không thay `sys.path`, không gán lại database toàn cục. |
| [server](../dem_tool/server.py) | Adapter HTTP: đọc yêu cầu, gọi nghiệp vụ, trả kết quả. |
| [repository](../dem_tool/repository.py) | Nháp DEM, Cell List, ảnh; mỗi context có database và khóa riêng. |
| [commands](../dem_bot/commands.py), [services](../dem_bot/services.py) | Phân tích lệnh có giới hạn và chọn use case. Không thực thi mã/URL do nội dung chat sinh ra. |
| [ri_qc](../dem_bot/ri_qc.py), [qc_repository](../dem_bot/qc_repository.py) | QC pipeline và lưu nháp/scan/receipt/reservation. |
| [qc-state](../dem_tool/public/qc-state.js), [qc-mode](../dem_tool/public/qc-mode.js) | Hàng đợi lưu trạng thái kiểm và giao diện scan. |
| [report_jobs](../dem_bot/report_jobs.py) | Nhật ký tạo export, phân biệt kết quả chưa rõ với bị từ chối và theo dõi task ứng viên. |
| [ri_report](../dem_bot/ri_report.py), [onhand_report](../dem_bot/onhand_report.py) | Policy riêng: RI module 11/task 201; Onhand module 3/task 86. Không dùng file của luồng kia. |
| [ri_sheet_records](../dem_bot/ri_sheet_records.py), [ri_import_store](../dem_bot/ri_import_store.py) | Định danh bản ghi RI, đối chiếu nội dung và lưu receipt theo workbook/kho. |
| [ri_sheet](../dem_bot/ri_sheet.py), [ri_putaway](../dem_bot/ri_putaway.py) | Ánh xạ Sheet và đối chiếu bản ghi/rổ trước khi Rack. |
| [ri_putaway_store](../dem_bot/ri_putaway_store.py) | Gắn định danh bản ghi RI với task Rack WMS trong cùng transaction ghi nhận lần gửi; ngăn dùng lại dữ liệu của lượt rổ trước. |
| [wms](../dem_bot/wms.py), [wms_search](../dem_bot/wms_search.py) | Một triển khai HTTP/đọc tồn dùng chung. Các module tương ứng trong DEM chỉ chuyển tiếp và cung cấp session provider. |
| [wms_sessions](../dem_bot/wms_sessions.py), [direct_wms](../dem_bot/direct_wms.py) | Owner, cookie và kết nối độc lập theo kho; khóa phạm vi thao tác. |
| [wms_login](../dem_bot/wms_login.py), [wms_identity](../dem_bot/wms_identity.py) | Đăng nhập trên trang chính thức và kiểm tra quyền kho/tài khoản do máy chủ trả về. |
| [wms_profile](../dem_bot/wms_profile.py) | Hồ sơ Chrome riêng, khóa liên tiến trình, thu hồi hồ sơ khi đăng xuất; không dùng hồ sơ Chrome cá nhân. |
| [mail_workbook](../dem_bot/mail_workbook.py), [mail_report](../dem_bot/mail_report.py) | Biến đổi workbook thuần tách khỏi điều phối OAuth/Gmail và trạng thái gửi. |
| [assets](../dem_tool/assets.py) | Cùng một danh sách tài nguyên cho HTTP, PyInstaller và smoke test; gồm schema JSON. |

## Các hợp đồng phải giữ

- Check gap và RI là hai chức năng độc lập. Chỉ dùng chung hạ tầng phiên, export, lỗi và lưu trạng thái.
- Check gap đọc dữ liệu đúng tháng/location, loại tab cấu hình và Missing theo cùng chính sách ở nguồn private/public. Không kết luận khớp nếu thiếu dữ liệu một zone/tab.
- Mất xác VNDL dùng location IMBC theo tháng; không suy ra từ ô Cell List.
- Scan vận đơn chọn chính đơn đó; scan SKU đối chiếu SKU của đơn đang chọn. Good mặc định; Lưu hoặc Đủ xác nhận số lượng sau khi kiểm ngoại quan.
- Cho phép scan đơn chờ trong khi lượt trước chạy. QC/Judging có thứ tự riêng; Receiving dùng rổ chung và đi lần lượt. Không tăng số worker ghi WMS khi chưa chứng minh trạng thái task/cookie tách biệt.
- Receiving lỗi có thể thử lại cho tới khi thành công hoặc người dùng dừng. Chỉ gửi lại bước chắc chắn chưa thành công; kết quả chưa rõ phải đối chiếu receipt/WMS.
- Không xóa receipt của bước đã gửi chỉ để hết báo lỗi. Đổi rổ chỉ áp dụng phần chưa gửi; giữ tiến độ đã hoàn tất.
- Không chuyển lỗi xác thực, tải file hoặc Sheets thành danh sách rỗng rồi báo thành công.

## Dữ liệu và khôi phục

Bản source dùng thư mục `data/`; bản đóng gói dùng `%LOCALAPPDATA%/DEM Workspace/data`. Database, tên bảng và khóa owner/actor hiện tại được giữ. Các trường mới trong JSON nháp tương thích với nháp cũ.

QC lưu số lượng kiểm, rổ và đơn đang chọn trong SQLite; localStorage chỉ phục vụ nhập trạng thái cũ còn mở được. Cổng loopback vẫn ngẫu nhiên. `revision` bảo vệ nháp; `scan_state.revision` bảo vệ xác nhận kiểm; token từng lần thêm đơn tránh nhận số lượng của đơn đã xóa rồi thêm lại. Worker chỉ cập nhật các đơn của lượt mình, giữ đơn mới đang được scan. Giao diện đợi lưu xác nhận kiểm trước khi Run hoặc sửa nháp phụ thuộc vào trạng thái đó.

Nếu phản hồi lưu scan bị mất, giao diện giữ nguyên snapshot chưa được xác nhận, gửi lại snapshot đó rồi mới gửi các scan mới hơn. Backend chỉ chấp nhận retry revision cũ khi nội dung khớp chính xác snapshot vừa lưu; thay đổi khác từ cửa sổ cũ phải tải lại. Dừng/khởi động lại không xóa receipt, bước đã xong hoặc số lượng kiểm. Cờ đang chạy chỉ được gỡ khi caller giữ khóa lượt và không còn worker sở hữu lượt; việc khôi phục cũng được lưu vào SQLite.

RI nhận diện Return ASN + SKU + quality + box + batch + UID và kho. Fingerprint của nội dung Sheet không chứa location đích để người dùng vẫn sửa đích Rack. File mới chứa cùng bản ghi được đối chiếu với Sheet và nhật ký trước khi thêm. Bản ghi khác nhau nhưng không phân biệt được trên Sheet phải báo rõ để xử lý.

Rack tra lại đúng fingerprint và workbook, không coi số dòng là định danh. Snapshot cũ thiếu các trường xác minh yêu cầu cập nhật Sheet lại; không tự đoán rổ hoặc đích. Dữ liệu cũ không bị xóa. Khi tiếp tục dùng rổ cũ, phải lấy báo cáo mới và kiểm tra cả nội dung rổ WMS trước khi gửi.

Trong `ri-putaway.sqlite3`, bảng `source_assignments` giữ khóa `(workbook, site, source_key)` cùng task WMS, SKU và fingerprint. Trước POST đầu tiên, claim các bản ghi và receipt `uncertain` được ghi trong cùng transaction. Bản ghi đã thuộc task khác bị loại khỏi kế hoạch của task mới; tổng Qty còn lại phải khớp lượng đang chờ trong rổ. Task cũ được tiếp tục theo receipt, không gửi lại location đã được xác nhận. Claim không tự giải phóng khi timeout hoặc khởi động lại vì WMS có thể đã nhận yêu cầu. Lịch sử trước khi có claim chỉ chứa SKU/Qty không đủ để suy ra chắc chắn bản ghi nguồn nào đã Rack; cần đối chiếu khi gặp trường hợp đó.

Export lưu trạng thái trước POST. Lỗi từ chối rõ ràng cho phép tạo lại; timeout/phản hồi không rõ tiếp tục đối chiếu tác vụ. Khi API không trả task ID, quan sát ứng viên ổn định giảm nguy cơ chọn nhầm nhưng không chứng minh tuyệt đối quyền sở hữu nếu một tác vụ khác không phân biệt được xuất hiện cùng lúc. Có nhiều ứng viên thì dừng chọn file.

Lượt RI đang chờ vượt cửa sổ tìm kiếm 30 ngày của Report Center được lưu trữ với trạng thái hết hạn; app đọc đầy đủ danh sách task hiện có rồi mới tạo export đọc dữ liệu mới. Việc này chỉ áp dụng cho nhật ký export, không xóa receipt ghi Sheet, claim Rack hoặc receipt gửi WMS. Task ID không hợp lệ do phản hồi tạo export trả về được giữ trạng thái riêng và chặn chọn file suy đoán trong lượt đó. Onhand có chính sách độ mới riêng: đổi tháng hoặc chờ quá một giờ thì lấy snapshot mới. File Onhand chỉ được đọc trong bộ nhớ; file RI đã ghi Sheet thành công được dọn, còn lần nhập lỗi giữ file để phục hồi.

Nếu cập nhật Sheet giữa chừng, các dòng đã Rack có thể biến mất khỏi snapshot mới. Nhật ký lưu cả location/số lượng theo source trước lần gửi đầu. Chỉ phục hồi phần đã hoàn tất khi nguồn thuộc đúng task và receipt xác nhận cùng lượng; phần còn lại vẫn phải khớp lượng WMS đang chờ. Không suy ra lịch sử cho receipt cũ thiếu bằng chứng này.

## Đăng nhập và phạm vi kho

Mỗi người đăng nhập WMS bằng Chrome do app mở; app đọc quyền và chuyển kho bằng giao diện chính thức. Sau khi giữ phiên từng kho và xác minh lại, cửa sổ login đóng nhưng hồ sơ Chrome được giữ trong dữ liệu người dùng. Tác vụ dùng HTTP trực tiếp. Khi cần phục hồi, Chrome chạy headless có thời hạn; không cần để trình duyệt chạy nền suốt ca. Phiên vẫn có thể hết hạn theo WMS.

Kiểm tra định kỳ dùng thông tin danh tính và quyền kho; kết quả phân biệt healthy/auth_required/unavailable/deferred. HTTP 403, lỗi mạng và cooldown không tự gỡ kết nối. Chỉ HTTP 401 hoặc mã hết phiên đã biết mới yêu cầu phục hồi. Child của kho lỗi vẫn được giữ để kiểm tra lại; kho khác không bị xóa. Khôi phục không phát lại POST nghiệp vụ.

Phục hồi ngầm yêu cầu tài khoản đã biết, một lượt chạy duy nhất, khóa hồ sơ liên tiến trình và không có scope nghiệp vụ đang hoạt động. Candidate phải được probe trước khi thay riêng kết nối kho. Hủy/đăng xuất dùng generation và kiểm tra lại trước commit; logout ghi dấu thu hồi bền trước khi dọn hồ sơ, để trình duyệt đóng chậm không làm phiên cũ quay lại sau restart. Hồ sơ này giữ dữ liệu theo cơ chế của Chrome; riêng snapshot API vẫn được DEM mã hóa DPAPI. Không coi việc có cookie hoặc URL không còn chữ login là chứng minh phiên hợp lệ.

Tài khoản hợp lệ, quyền kho và bằng chứng dữ liệu trả về thuộc kho là các thông tin khác nhau. Nếu API inventory bị cấm nhưng Report Center được phép, app không tuyên bố đã xác minh warehouse context qua inventory. Kết quả kiểm tra không lấy cookie chọn kho làm bằng chứng máy chủ. Refresh thất bại không thay phiên tốt đang dùng; không thay phiên giữa thao tác.

Các module DEM nhận controller bằng scope từng request; hook cấu hình cũ chỉ giữ để tương thích. Không dùng hook toàn cục cho runtime mới. Secret/cookie không ghi vào giao diện, log, tài liệu hay gói phát hành.

## Quy tắc nâng cấp

1. Đặt nghiệp vụ mới trong dịch vụ riêng, dùng repository/client chung; không thêm SQL hoặc thao tác WMS vào JavaScript.
2. Truyền dependency rõ ràng. Giữ lớp chuyển tiếp khi đổi module để các điểm gọi cũ vẫn hoạt động.
3. Thêm kiểm thử hành vi: sai kho, gián đoạn sau gửi, mở lại, dữ liệu đổi, scan trong lúc chạy; không chỉ kiểm tra hàm được gọi.
4. Chỉ loại bỏ API/module tương thích sau khi tìm hết nơi sử dụng và kiểm tra dữ liệu cần chuyển.
5. Khi thay schema, dùng migration cộng thêm trường/bảng; không reset database của người dùng.
6. Khi đổi tài nguyên giao diện, cập nhật manifest và test build sạch.

## Kiểm tra trước phát hành

- Chạy [scripts/check.py](../scripts/check.py) hoặc `python -m unittest discover -s tests` với `PYTHONPATH=tests`.
- `python -m mypy`; `python -m ruff check .`; `python -m black --check .`.
- Coverage phải gồm cả `dem_bot,dem_tool`; tỷ lệ Python không đại diện cho JavaScript hay WMS thật.
- Kiểm tra trình duyệt với dữ liệu giả; không cần tài khoản thật.
- Các fixture [qc_state_regression.js](../tests/qc_state_regression.js), [qc_browser_fixture.js](../tests/qc_browser_fixture.js) và [qc_scan_regression.js](../tests/qc_scan_regression.js) kiểm tra hàng đợi lưu scan và giao diện QC bằng transport giả. Chúng không đo tốc độ hoặc chứng minh QC/Receiving thật đã được WMS chấp nhận.
- Build vào thư mục riêng, chạy `--self-check` trên bản đóng gói với dữ liệu tạm; kiểm tra privacy trước khi phát hành.
- Không thay app đang chạy khi còn đơn chưa lưu. Đối chiếu WMS thật và triển khai là bước nghiệm thu riêng, cần ghi rõ đã chạy hay chưa.

Danh sách trên là các bước kiểm tra cần thực hiện, không phải tuyên bố tất cả đã đạt. Báo cáo mỗi lượt bàn giao cần ghi rõ lệnh đã chạy, kết quả, bước bị chặn và phạm vi chưa nghiệm thu bằng tài khoản thật.
