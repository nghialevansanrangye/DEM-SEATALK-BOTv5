# Rà soát tích hợp WMS — beta.13

Ngày: 2026-11-30. Phạm vi: phiên WMS dùng chung cho QC, DEM BF,
bot đối chiếu, báo cáo RI và rack; chạy hồi quy toàn bộ dự án.

## Lỗi xác nhận bằng mã nguồn và kiểm thử

1. `DirectWms.connect()` dọn cookie/session trước khi phiên mới được xác nhận.
   Nếu đăng nhập hoặc probe thất bại, các chức năng đang dùng phiên cũ mất
   kết nối. Nay giữ nguyên trạng thái cũ tới khi probe mới thành công; thất
   bại phục hồi đúng các jar, kho, tài khoản và trạng thái sẵn sàng.
2. Một transport mới cùng owner từng gọi disconnect trước probe, có thể
   gỡ đăng ký transport cũ. Nay chỉ thay đăng ký khi phiên mới đã xác nhận.
3. Controller từng đóng cả transport cũ và ứng viên khi kết nối mới lỗi.
   Nay chỉ đóng ứng viên lỗi, giữ transport cũ còn sẵn sàng.
4. Bot đối chiếu xử lý 403 như hết phiên, khác với desktop maintenance.
   Nay dùng chung `authentication_expired()`; chỉ 401 kích hoạt cơ chế
   làm mới sẵn có. Không suy diễn 403 hay mã retcode chưa biết là hết phiên.
5. Thông báo `WmsSessionError` mới không đi qua bộ lọc lỗi cũ của bot vì
   bộ lọc chỉ nhận đúng kiểu ValueError. Nay cho phép thông báo nội bộ có
   tên kho và retcode số theo mẫu chặt chẽ, không xuất phản hồi hoặc token.
6. Adapter tồn kho DEM chỉ import được theo đường chạy script. Bổ sung
   import tương đối khi chạy như package để kiểm thử tích hợp đúng adapter.

Không đổi payload QC/Judging/Receiving, quy tắc phân loại Good/Dame,
đích Sheet, nội dung email, nơi nhận SeaTalk, hoặc quy tắc rack.

## Bằng chứng kiểm thử

- Toàn bộ unittest: 585 bài, 583 đạt và 2 bỏ qua.
- Ruff trên dem_bot, dem_tool, tests, scripts: đạt.
- Node syntax check: 20 tệp JavaScript đạt.
- Bản EXE beta.13: self-check khởi động, private UI, assets, commands và
  shutdown đạt; kiểm tra riêng tư bản đóng gói đạt.
- Kiểm thử mới dùng bộ điều phối và registry thật, chỉ mô phỏng HTTP:
  QC → tồn kho bot → báo cáo RI → rack → tồn kho DEM, đổi qua lại hai kho.
- Kiểm thử hai thread: tác vụ kho VNDB chờ scope QC VNDL kết thúc;
  không thay jar/kho giữa thao tác QC.
- Kiểm thử refresh thất bại ở bước login và probe: vẫn giữ cookie hai kho,
  rổ, tài khoản, registry; các lệnh QC/rack tiếp theo vẫn dùng được.
- Kiểm thử ứng viên kết nối mới bị từ chối: không đóng phiên cũ.
- Các kiểm thử hồi quy SeaTalk/Gmail/Sheet dùng mô phỏng, không gửi tin,
  email hoặc ghi dữ liệu vận hành để thử.

Các import cuối tệp gây lỗi khi chạy trực tiếp được chuyển lên phần import;
import không sử dụng được dọn. Import sau bootstrap đường dẫn trong script
được chú thích rõ. Đây không phải thay đổi nghiệp vụ.

## Giới hạn kiểm chứng trực tiếp

Ảnh người dùng cung cấp cho thấy HTTP 403 khi đọc tồn kho hai kho.
Kiểm tra chỉ đọc bằng phiên DPAPI đang lưu tại thời điểm rà soát nhận
retcode -224010 cho cả VNDL và VNDB. Chưa có bằng chứng xác định ý nghĩa
chính xác của mã này hoặc nguyên nhân 403 trong ảnh. Không bỏ kiểm tra
phân quyền và không tự gửi lại thao tác ghi để vượt lỗi.

Cần kiểm tra bằng phiên đăng nhập mới: đọc một trang tồn kho mỗi kho,
đổi qua lại, rồi kiểm tra từng chức năng theo quyền thực tế. Bộ kiểm thử
mô phỏng không thay thế bước nghiệm thu với WMS thật.

Yêu cầu hiển thị vị trí SKU chỉ ở PICKING AREA vẫn đang chờ thực hiện;
đợt này ưu tiên debug tích hợp theo chỉ đạo mới nhất của người dùng.
