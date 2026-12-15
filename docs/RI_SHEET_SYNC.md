# RI → Sheet: nhập bổ sung và khôi phục

Các lệnh cũ tiếp tục dùng bộ lọc cũ. Mỗi lần chạy đọc lại Sheet; receipt `done`
không còn là bằng chứng rằng dòng hiện vẫn tồn tại. Receipt `pending` vẫn chặn
ghi tiếp khi chưa biết kết quả của lần gọi Google trước.

## Lệnh

```text
sheet VNDL 7 day Done=11/12/2026
xem nhập lại sheet VNDL 7 day Done=11/12/2026
nhập lại sheet VNDL 7 day Done=11/12/2026
```

Nhập lại yêu cầu một kho và ngày Done cụ thể; các bộ lọc thêm vẫn áp dụng đồng thời.
Xem trước không ghi Sheet hoặc receipt. Lệnh nhập lại tính lại kế hoạch từ Sheet
hiện tại, chỉ bổ sung dòng đã mất khi không còn ứng viên chưa xác định cùng vận đơn/SKU.
Không tự cập nhật nội dung nguồn thay đổi hoặc ghi đè nội dung người dùng đã sửa.

## Ranh giới module

- `ri_sheet_sync.py`: lập kế hoạch thuần dữ liệu, đọc/ghi định danh trong ghi chú
  ô LM Tracking Number; giữ nội dung ghi chú người dùng, không thêm cột.
- `ri_sheet.py`: bộ lọc, ánh xạ, Google batchUpdate và receipt như luồng hiện có.
- `ri_report.py`: tải báo cáo và hiển thị kết quả gồm dòng cần đối chiếu.
- `commands.py`, `services.py`: chuyển lựa chọn nhập lại/xem trước vào luồng RI.

Mã `DEM_RI_V1` gồm khóa nguồn và fingerprint lúc liên kết. Dòng cũ chỉ nhận mã
khi nội dung khớp duy nhất. Dòng có mã đã sửa được giữ nguyên và không đưa vào
snapshot Rack mới. Nguồn đổi, mã bị sao chép, hoặc dòng cũ không xác định được
được trả riêng trong `conflicts`; các dòng độc lập tiếp tục.

Không xóa hoặc sửa ghi chú định danh khi sắp xếp; sắp xếp cả dòng. Nếu chỉ di
chuyển một phần ô, không thể bảo đảm danh tính bản ghi. Dòng mất mã có thể cần
đối chiếu lại. Không tự di chuyển bản ghi đã ghi từ tab Damage sang Missing.

QC Remark có cụm từ `MẤT XÁC` (không phân biệt hoa/thường, chuẩn hóa khoảng trắng)
đi vào nhánh Missing và dùng cấu hình IMBC hiện có. Không yêu cầu phần trăm/SOP.

Kiểm thử sử dụng dữ liệu giả; không ghi dữ liệu WMS/Sheets thật để kiểm thử.
