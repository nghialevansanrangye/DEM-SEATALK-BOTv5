# Quét UPC và mã phụ SKU

## Bổ sung beta.21: hai bước tra QC

- Giữ nhận mã có sẵn tại máy. Mã chưa biết dùng task QC đã lưu: GET `scan_sku_id`, sau đó GET `get_qc_sku_info` nếu bước đầu chưa trả ứng viên hoặc trả mã từ chối `3040000`.
- Không gọi bước thứ hai khi bước đầu đã trả SKU, nhiều SKU, ứng viên ngoài đơn hoặc SKU bất thường. Không dùng bước sau để ghi đè một kết quả không phù hợp.
- Lỗi mạng, phiên, quyền hoặc cấu trúc dữ liệu dừng tra; không biến lỗi thành ánh xạ SKU thành công.
- Cả hai bước dùng chung kiểm tra: đúng task/ASN nếu phản hồi có các trường này; SKU đầy đủ và thuộc đơn; không mâu thuẫn giữa `sku_id` và `sku`; không cần UID; danh sách đủ và chỉ một SKU phù hợp. Kiểm tra cả ngữ cảnh ở lớp ngoài và bản ghi lồng trong `sku_info`.
- Chỉ lưu mã đã xác nhận. Không thêm gọi Judging POST, tra lại task, tra catalog hoặc duyệt đơn khác.

Số bước tra QC kiểm chứng bằng mock: cache hit **0**, bước đầu tìm được **1**, cần bước bổ sung **2**. Đây là số lời gọi nghiệp vụ, không phải số đo thời gian WMS thật.

Bản đóng gói beta.21 nằm riêng tại `dist/upc21-candidate/DEM Workspace`; chưa thay app đang chạy. Ánh xạ thật của bốn mã người dùng cung cấp vẫn cần nghiệm thu trên WMS.

Kiểm chứng beta.21: **833 test chạy, 831 đạt, 2 bỏ qua**; coverage luồng RI/QC **88%**. Mypy 16 module, Ruff và Black đều đạt. Build EXE, self-check bằng dữ liệu tạm và kiểm tra dữ liệu riêng trong gói đều đạt. Đã rà lại thay đổi và quét mẫu thực thi động/ghi log nhạy cảm, không phát hiện vấn đề mới. Không thay đổi giao diện trong beta.21; 35 kiểm tra giao diện ghi ở phần beta.20 là kết quả của lượt trước, không phải một lượt chạy mới. Nghiệm thu WMS thật: **chưa thực hiện**.

## Nền tảng beta.20

## Nguyên nhân trong code

- UI chỉ so với danh sách barcode đã tải. UPC chưa có trong danh sách bị báo sai ngay; mã có chữ/dấu gạch nối bị chuyển sang tra vận đơn.
- Phần thu thập mã thiếu một số trường rõ nghĩa như `ean`, `gtin`, `barcodes`, `upc_codes` và dấu phân cách `|`.
- Chưa có bước giải mã UPC/mã phụ theo task QC đang chọn khi dữ liệu ban đầu chưa chứa mã đó.

Ảnh chụp chưa chứng minh được từng mã thực tế thuộc SKU nào. Bản sửa không tự gán các mã trong ảnh vào sản phẩm.

## Cơ chế sau sửa

1. Mã đã biết trong đơn đang chọn được nhận ngay tại máy, vẫn chặn quét dư và mã khớp nhiều SKU.
2. Mã chưa biết được gửi qua GET `riqc/scan_sku_id` với `task_id` của đúng đơn đó. Hình thức API tham chiếu từ bản RPA người dùng đã cung cấp; chưa nghiệm thu bằng WMS thật.
3. Chỉ nhận một SKU chính xác có trong đơn. Danh sách thiếu, sai task/ASN, kết quả bất thường hoặc nhiều SKU đều không tăng số lượng.
4. Mã được WMS xác nhận được lưu cùng SKU trong nháp của đơn/kho đó. Lần quét tiếp không gọi lại API; không tra catalog hoặc các đơn khác.
5. Vận đơn/ASN đã biết và mã SPX/ASN có cấu trúc rõ đi thẳng luồng chọn/tra đơn. Mã vận chuyển khác vẫn được tra đơn sau khi không xác nhận được là mã hàng.
6. Lỗi mạng/phiên không được biến thành kết quả sai SKU. Nếu mã chữ chưa rõ là hàng hay vận đơn mà tra thất bại, bỏ chọn đơn cũ để tránh cộng nhầm lần quét sau.
7. Hàng đợi giữ đúng thứ tự khi người dùng quét thêm trong lúc đợi phản hồi. Kết quả về muộn phải khớp mã, đơn và khóa định danh lượt kiểm.

Không thêm POST QC/Judging/Receiving khi giải mã. Không sửa số lượng WMS, rổ, receipt hay dữ liệu thực trong lần kiểm thử này. Mã seller/combo không được suy đoán thành barcode từ tên trường hoặc cắt chuỗi.

## Các phần kết nối

- [ri_qc.py](../dem_bot/ri_qc.py): thu thập mã, giải mã theo task, kiểm tra kết quả và lưu alias.
- [direct_wms.py](../dem_bot/direct_wms.py): cho phép GET giải mã trên phiên QC chỉ đọc.
- [commands.py](../dem_bot/commands.py), [services.py](../dem_bot/services.py): lệnh nội bộ `qc mã <đơn> <mã>`.
- [qc-mode.js](../dem_tool/public/qc-mode.js): nhận mã, tra khi thiếu, bảo toàn thứ tự và chống cộng nhầm đơn.

## Kiểm chứng offline

| Hạng mục | Kết quả |
| --- | --- |
| Toàn bộ Python | 830 ca chạy: 828 đạt, 2 bỏ qua |
| Nhóm liên quan sau sửa cuối | 115 ca đạt |
| Giao diện trình duyệt | 35 kiểm tra đạt, bao gồm UPC số, mã chữ, quét dư, mã mơ hồ, chuyển đơn và phản hồi chậm |
| Mypy | 16 module đạt |
| Ruff | Đạt |
| Black | 8 file Python thay đổi đạt |
| Build EXE beta.20 | Đạt |
| EXE self-check | Đạt: startup, UI nội bộ, assets, commands, shutdown bằng dữ liệu tạm |
| Kiểm tra dữ liệu riêng trong gói | Đạt; cấu hình đích Sheet dùng chung vẫn được đóng gói theo thiết kế |
| Coverage 4 module liên quan | 86% ở lượt toàn bộ; riêng luồng RI/QC 88% |
| Rà soát thay đổi | Đã đọc lại luồng và kiểm tra mẫu thực thi động/ghi log nhạy cảm; không có phát hiện từ lần quét mẫu |

Coverage đo tại lượt toàn bộ, trước chỉnh sửa cuối cho phép đọc mã của đơn đã ghi một phần nhưng đang dừng; nhóm 115 ca đã chạy lại sau chỉnh sửa. Không dùng kết quả offline để khẳng định WMS nhận tất cả mã thực tế.

Bản đóng gói riêng: `dist/upc-candidate/DEM Workspace`. Không thay app đang chạy. Giữ cả thư mục ứng dụng khi dùng, bao gồm `_internal`.

Nghiệm thu WMS: **chưa thực hiện**. Cần quét lại vận đơn rồi quét mã hàng thực trên bản mới để xác nhận ánh xạ từ WMS.

## Beta.29: đơn đầu tiên mất lựa chọn khi đang lưu

Đã tái hiện trên trình duyệt offline: tra đơn đầu tiên thành công, bảng có đơn nhưng
quét SKU báo CHƯA CHỌN ĐƠN. `lookupScannedOrder` gán đơn đang quét và lưu bất đồng
bộ; lần `render` đầu tiên lại gọi `restoreScanState` với trạng thái cũ chưa có đơn
được chọn. Khi phản hồi lưu đến chậm, biến chọn đơn trở về null dù bảng vẫn có đơn.

Sửa giới hạn tại [qc-mode.js](../dem_tool/public/qc-mode.js): khởi tạo trạng thái của
draft mới trước khi chọn và lưu đơn vừa quét. Không tự chọn đơn duy nhất còn lại sau
khi tra đơn khác thất bại, không đổi đối chiếu SKU/UPC hoặc API QC/Judging/Receiving.

Kiểm thử [trình duyệt QC](../tests/qc_browser_regression.html): bộ cũ 35 kiểm tra đạt;
thêm 9 kiểm tra đơn đầu tiên, lưu chậm, quét liên tiếp sau xóa, tra đơn thất bại và mã thiếu tiền tố.
Chạy nhánh mới với `?empty=1&delaySave=100`, rồi thêm `&noScanState=1` để kiểm cả draft
chưa từng lưu kiểm hàng; nhánh cuối đạt 20 kiểm tra (gồm 11 kiểm tra transport có sẵn).
Trước sửa, nhánh mới thất bại tại lần quét SKU đầu tiên; sau sửa cả hai nhánh đạt.

Nếu đang dùng bản cũ, quét lại đúng vận đơn trong bảng để chọn lại rồi tiếp tục SKU;
không cần xóa đơn. Chưa thao tác WMS thật trong lượt kiểm chứng này.

Ảnh lỗi tiếp theo có mã nhận `4797375740_259000056706` khác SKU trong bảng
`24797375740_259000056706` (thiếu số 2 đầu). Kiểm thử nhập từng ký tự bằng trình
duyệt giữ đủ số 2 và chấp nhận mã đầy đủ; mã thiếu bị chặn, số lượng không tăng.
Chưa xác định nguồn mất ký tự bằng ảnh; cần so sánh chuỗi máy quét nhập vào Notepad.
Không thêm quy tắc tự ghép phần đầu hoặc khớp hậu tố để vượt qua sự khác biệt.

Kiểm thử Python toàn bộ: 929 ca, 927 đạt, 2 bỏ qua. Build, kiểm tra dữ liệu riêng và
self-check EXE beta.29 đạt. App người dùng đang mở được giữ nguyên; bộ cài beta.29
được tạo trực tiếp từ thư mục candidate đã kiểm chứng.

Kiểm tra bổ sung bằng Playwright keyboard.type (nhập từng ký tự): 5 đơn mới, mỗi
đơn quét 10 lần SKU `24797375740_259000056706`, tra đơn giả lập chậm 150 ms và lưu
chậm 100 ms. Cả 55 chuỗi đầu vào (5 vận đơn + 50 SKU) giữ nguyên; 5 đơn hiển thị và
lưu đúng 10/10, đơn được chọn cuối cùng đúng đơn thứ 5. Đây là kiểm tra trình duyệt
offline, chưa thay thế xác minh đầu ra của thiết bị quét thực.
