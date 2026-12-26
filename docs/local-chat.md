# Chat DEM và SeaTalk

Chat trong DEM dùng trực tiếp bộ xử lý lệnh chung; không cần App ID, App Secret hay nơi nhận SeaTalk.

- Mở DEM và dùng chat tại máy. Lệnh đối chiếu một kho hoặc `check gap` trả kết quả tại chat, không tạo công việc gửi SeaTalk.
- Xuất RI/dán Sheet chỉ cần kết nối WMS và cấu hình Google Sheet tương ứng.
- Gmail và AI yêu cầu cấu hình riêng khi sử dụng các chức năng đó.
- SeaTalk là kết nối tùy chọn. Khi bật nhận lệnh SeaTalk, các lệnh từ kênh này vẫn giữ ngữ cảnh người gửi, nhóm và luồng phản hồi hiện có.

Không cần chuyển chế độ thủ công: nguồn lệnh quyết định nơi trả kết quả. Cấu hình SeaTalk sẵn có không chuyển các lệnh chat tại máy sang SeaTalk.

Khi chia sẻ source, không kèm thư mục dữ liệu vận hành, hồ sơ trình duyệt, cookie, token, API key hoặc cấu hình tài khoản cá nhân. Người nhận thiết lập các kết nối riêng trên máy của họ.

Các kiểm thử dùng WMS/Sheet giả lập; không gửi dữ liệu thật tới SeaTalk.
