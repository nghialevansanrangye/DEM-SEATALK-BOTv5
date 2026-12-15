# Hiểu câu lệnh tự nhiên

DEM giữ bộ lệnh chuẩn làm nguồn xác thực duy nhất. Lệnh chuẩn được xử lý trước và
không đi qua AI. Các cách nói chắc nghĩa (ví dụ `đổ sheet kho L hôm qua`,
`gửi mail SPX hôm qua`) được đổi thành lệnh chuẩn theo ngày Việt Nam. Lệnh
`gửi mail` hiện có vẫn chuẩn bị phiếu WH, chưa gửi thư.

Với câu chưa khớp quy tắc, adapter AI tùy chọn chỉ nhận **câu người dùng** và
danh sách lệnh công khai. Nó không nhận cookie WMS, token Gmail, nội dung Sheet
hay file Excel. AI trả về một lệnh chuẩn; DEM kiểm tra lại lệnh, kho, ngày, mã
và bộ lọc trước khi gọi dịch vụ nghiệp vụ cũ. AI không được chọn lệnh xác nhận
gửi mail, chạy QC, rack hoặc xóa dữ liệu. Câu về Sheet/RI có bộ lọc phải dùng
cú pháp `Tên cột=giá trị` để giữ nguyên điều kiện. Lệnh cập nhật Sheet hay đối
chiếu tồn do AI đề xuất được giữ 5 phút; người ra lệnh trả lời `đúng` trong
cùng luồng SeaTalk để chạy. Yêu cầu chờ gắn với người gửi, nhóm, luồng và tài
khoản DEM; lệnh khác của người đó hủy đề xuất trước. Trong Desktop, DEM chỉ
hiển thị lệnh chuẩn để người dùng gửi lại nếu muốn chạy.

Trong SeaTalk, chỉ tin nhắn từ nguồn và tài khoản đã được xác thực mới vào hàng
đợi; kiểm tra người dùng diễn ra trước khi gọi AI. Tin nhắn không rõ nghĩa chỉ
được hỏi lại, không tạo thao tác nghiệp vụ. Lỗi AI không ảnh hưởng lệnh chuẩn.

## Bật adapter OpenAI tùy chọn

Trên máy chạy bot, đặt ba biến môi trường `DEM_COMMAND_AI_ENABLED=1`,
`DEM_COMMAND_AI_KEY=<API key>` và `DEM_COMMAND_AI_MODEL=<model được tài khoản
cấp quyền>`, sau đó khởi động lại bot. Không dán API key vào SeaTalk, file mã
nguồn hoặc bộ cài. Khi chưa đặt các biến này, DEM vẫn dùng được lệnh chuẩn và
các cách nói chắc nghĩa ở trên. API được gọi qua HTTPS với thời gian chờ tối đa
12 giây; DEM không lưu nội dung câu hỏi ở nhà cung cấp (`store=false`). Việc
triển khai thực tế còn cần API key/model phù hợp và thử nghiệm trên tài khoản
được phép; chưa thực hiện gọi API thật trong bộ kiểm tra offline.
