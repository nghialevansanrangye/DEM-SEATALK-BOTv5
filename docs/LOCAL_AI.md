# AI tại máy

Kết nối Ollama được tách trong `dem_bot/local_ai.py`. Bật bằng
`MO_BOT_AI_LOCAL.bat`; cách mở DEM cũ không đổi. Ollama phải chạy tại
127.0.0.1:11434 và model đã được tải trước. Không cần API key.

Model mặc định: `qwen3:4b`, tải bằng `ollama pull qwen3:4b` (khoảng 2.5 GB).
Có thể đổi trong Cài đặt hoặc qua biến `DEM_COMMAND_AI_MODEL` khi chưa lưu cấu hình.
Đã thử trên máy 16 GB RAM, Intel Graphics: hội thoại chào → hỏi kho/ngày → đề xuất
Sheet đúng ngày/kho; lần nạp đầu khoảng 36 giây, hai câu tiếp theo 6–8 giây.
Đây là phép đo mẫu, không cam kết tốc độ/chất lượng cho mọi câu. Model 1.5B thử trước
đó không đạt yêu cầu hiểu câu nghiệp vụ nên không được chọn làm mặc định.

Lệnh chuẩn và alias chạy trước, không gọi AI. Câu chưa hiểu đi qua adapter hiện
có và cùng bộ xác thực kho/ngày/thao tác. Không thay đổi QC, RI, Sheet hay gửi mail.
Không tự fallback cloud. Proxy môi trường bị bỏ qua, chuyển hướng HTTP bị chặn,
model remote bị từ chối trước khi gửi câu người dùng. Thời gian chờ mỗi request
tối đa 45 giây; phản hồi giới hạn 64 KiB. Không ghi câu hỏi vào log.

## Hội thoại nhiều lượt

Trong Cài đặt → Tổng quan → AI hội thoại tại máy, nhập model, kiểm tra kết nối,
bật AI và lưu. Cấu hình có hiệu lực ngay trên phiên bản mã nguồn mới, không cần
API key. `ai-settings.json` trong thư mục dữ liệu được ưu tiên hơn biến môi trường.

`dem_bot/conversation.py` giữ tối đa 10 tin nhắn, 100 ngữ cảnh; hết hạn sau 30 phút
không hoạt động. Đóng DEM xóa bộ nhớ. Không ghi lịch sử AI ra file. Desktop tách
theo tài khoản WMS và cấu hình Gmail; SeaTalk tách theo tài khoản DEM, người gửi,
nhóm và luồng. Câu tiếp nối chỉ được nhận trong luồng đang hoạt động hoặc khi nhắc bot.

AI hỏi thêm khi thiếu thông tin, hoặc đề xuất một lệnh. Xem lại lệnh và trả lời
`đúng` trong 5 phút để thực hiện; xác nhận chỉ dùng một lần. Câu mới hủy đề xuất cũ.
`hủy`, `dừng`, `bỏ qua` hoặc **Xóa hội thoại** xóa ngữ cảnh và đề xuất đang chờ.
AI không được đề xuất xác nhận gửi mail, chạy QC, rack hoặc xóa dữ liệu. Lệnh chuẩn
và các nút nghiệp vụ giữ nguyên quyền, luồng xử lý cũ.

Model chỉ nhận hội thoại và danh mục lệnh. Không đọc token/cookie, file Excel hay
Sheet. Kết quả nghiệp vụ trong ngữ cảnh chỉ ghi thành công/chưa hoàn tất, nên không
dùng AI làm nguồn số liệu kho. AI vẫn có thể hiểu sai; luôn kiểm tra lệnh đề xuất.

Máy khác cần cài Ollama và tải model một lần; model không nằm trong bộ cài DEM.
Khi đã tải model, suy luận local không cần Internet; WMS/Gmail/Sheet vẫn cần mạng.
Thử model thật nhưng không thực thi nghiệp vụ: `python scripts/check_local_ai.py <model>`.

Module cấu hình riêng: `dem_bot/ai_settings.py`; adapter giao diện:
`dem_tool/public/ai-settings.js`; adapter nghiệp vụ: `runtime.py` và `seatalk_inbox.py`.

Nguồn API: https://docs.ollama.com/api/chat

### Hội thoại và xác nhận

### Gemini cho câu hỏi công khai (Desktop)

Trong Cài đặt → Tổng quan có thẻ Gemini riêng: nhập API key và tên model được
cấp trong Google AI Studio, bật rồi lưu. Key được lưu bằng Windows Credential
Manager, không ghi vào JSON hay trả về trình duyệt. Nút kiểm tra gửi câu thử
công khai qua cấu hình đã lưu; lưu trước khi kiểm tra. DEM không tự chọn model
trả phí hoặc bảo đảm quota miễn phí; kiểm tra dự án Google trước khi dùng.

Trong Chat, đánh dấu gửi riêng câu tiếp theo tới Gemini. Chỉ câu đó được gửi
tới Google; không có lịch sử, file, token hay danh mục công việc DEM. Lựa chọn
tự tắt sau một lần gửi. Câu trả lời chỉ hiển thị như văn bản, không được thực
thi thành lệnh. Chuyển sang hỏi Gemini hủy đề xuất local đang chờ. Không tự
chuyển sang cloud khi local lỗi. SeaTalk vẫn dùng local trong phiên bản này.

Bộ chặn mã đơn, SKU, kho, email và từ khóa nhạy cảm chỉ là lớp hỗ trợ; không
thể nhận diện mọi bí mật. Người dùng phải chỉ chọn chế độ này cho nội dung
công khai. API: https://ai.google.dev/api/generate-content

Danh mục hội thoại lấy từ CommandRegistry: gồm Sheet/RI, Check Gap, location,
QC (xem, tra mã, khai báo, chạy, dừng, xóa), rack, mail WH/SPX, tìm/chọn luồng
mail và khởi động lại. Đây là các chức năng đã có lệnh xử lý, không bao gồm
mọi nút thiết lập trên giao diện. Quyền và giới hạn từng kênh vẫn giữ nguyên.
Module conversation_policy kiểm tra mã người dùng cung cấp; conversation_view
hiển thị tham số trước xác nhận. Hai thao tác gửi mail chỉ được mở từ kết quả
chuẩn bị WH/đối soát SPX tương ứng; AI không tự sinh xác nhận gửi.

Người dùng có thể nói “gửi mail WH” để chuẩn bị phiếu bằng chức năng hiện có.
Sau khi chuẩn bị thành công, trả lời “ok”, “đồng ý”, “làm đi” hoặc “gửi đi”
trong cùng hội thoại để xác nhận. Xác nhận dùng một lần, hết hạn sau 5 phút;
thay đổi bản mail làm xác nhận mất hiệu lực. Không có bản chờ thì không gửi.
Các quyền gửi và kiểm tra bản mail của dịch vụ hiện có vẫn được áp dụng.

Yêu cầu Sheet bằng lời tự nhiên được trình bày thành việc sẽ làm, kho, khoảng
ngày và điều kiện trước khi xác nhận. “Đổi sang kho B” cập nhật bản đề xuất;
“thôi”, “chưa gửi”, “hủy” bỏ yêu cầu chờ. Khi chưa hiểu, bot giữ lời người dùng
trong ngữ cảnh và hỏi lại, không yêu cầu chép cú pháp. Chưa hỗ trợ tự sửa mọi
trường người nhận/nội dung mail bằng hội thoại; cần dùng thiết lập mail hiện có.
