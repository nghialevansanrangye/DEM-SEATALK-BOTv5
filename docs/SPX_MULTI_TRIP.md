# Đối soát nhiều chuyến SPX trong ngày

Lệnh hiện có: `đối soát spx 12/12/2026`.

`spx_handover_source.py` tiếp tục tìm thư, xác minh ngày/tài khoản, tải và cache
file; bổ sung nhận thư Re có file bàn giao. Thư gửi, nháp, spam, thùng rác và
file báo cáo DEM vẫn bị loại. Forward không tự nhận làm nguồn.

`spx_handover_trips.py` đọc mã LH từ phần nội dung hiện tại (plain text hoặc
HTML, bỏ phần trích dẫn thông thường), nhóm file theo LH và gộp mã vận đơn.
Mỗi mã chỉ tính một lần; nguồn email/file/LH và danh sách mã được lưu trong
SourceCatalog hiện có theo tài khoản và ngày, không thêm cơ sở dữ liệu mới.

- Khác LH: gộp vào một lần đối soát và một báo cáo theo mẫu hiện có.
- Cùng LH, cùng danh sách mã: xem là gửi lại, không nhân đôi.
- Cùng LH, danh sách thay đổi: dừng và báo bản sửa/bổ sung chưa rõ; không tự chọn mới nhất.
- Nhiều file khác nội dung thiếu LH: chưa gộp khi không xác định được chuyến.
- File hỏng/chưa hỗ trợ/không chứa SPXVN: không công bố kết quả đầy đủ.
- Chạy lại tìm nguồn hiện tại; cache cũ không thay thế kết quả tìm Gmail.

Luồng gửi mail giữ nguyên: cùng một thread có thể dùng xác nhận gửi hiện có;
nhiều thread vẫn tạo báo cáo chung nhưng không tự chọn luồng/Reply all hoặc
thêm người nhận. Không có bước gửi mail tự động trong chức năng gom chuyến.

Giới hạn: không tự suy luận ý nghĩa “file thay thế” từ lời văn; LH chỉ có trong
ảnh hoặc file mà không có trong nội dung thư cần được xác định bổ sung.
