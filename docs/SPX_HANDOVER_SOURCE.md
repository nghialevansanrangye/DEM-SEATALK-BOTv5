# Nguồn mail bàn giao SPX

## Phạm vi và hợp đồng

Luồng đọc nguồn được tách khỏi [handover.py](../dem_bot/handover.py):

- [spx_handover_source.py](../dem_bot/spx_handover_source.py): tìm thư, kiểm tra ngày, đọc và xác nhận nguồn.
- [spx_handover_store.py](../dem_bot/spx_handover_store.py): SQLite theo tài khoản, cache mã đơn và lịch sử nguồn đã xác nhận.
- [handover.py](../dem_bot/handover.py): giữ hợp đồng `read_mail(data_dir, day) -> (codes, sources)` và luồng đối soát hiện hữu; chỉ thêm thông báo ngày nguồn mail.

Không sửa QC, RI, Check Gap, tra cứu WMS/SPX, ánh xạ Sheet hoặc [handover_mail.py](../dem_bot/handover_mail.py).
Danh mục không gửi mail. Nguồn giữ nguyên message/thread ID và From, To, Cc,
Message-ID, References, Subject để cơ chế Reply all hiện hữu hoạt động.

## Tìm và chọn nguồn

1. Kiểm tra Gmail profile khớp tài khoản gửi đang cấu hình trước khi dùng cache.
2. Tìm thư có đính kèm từ đầu ngày D−2 đến trước đầu ngày D+3 theo giờ Việt Nam;
   tìm bổ sung theo tiêu đề chứa `dd/mm/yyyy` để giữ khả năng tìm thư gửi lệch xa ngày.
   Không bắt Gmail tìm từ SPX vì dấu gạch dưới trong tiêu đề có thể làm mất kết quả.
3. Lọc tiêu đề thư gốc theo mẫu Đơn hàng trả Shopee kho Đà Nẵng — SPX Express.
   Loại Re/Fw/Fwd, SENT/DRAFT/TRASH/SPAM và tệp DOI-SOAT-SPX/BBBG.
4. Đọc `.xlsx`/`.xlsm`, tìm cột chứa mã SPXVN bằng bộ đọc hiện hữu trên các sheet.
   File định dạng khác hoặc cột mã mâu thuẫn được báo lỗi rõ.
5. Chỉ chấp nhận nguồn không mơ hồ. Nhiều SHA khác nhau, nhiều luồng hoặc nhiều thư
   gốc phù hợp đều dừng, vì tự gộp/chọn mới nhất có thể dùng sai số đơn hoặc Reply all sai thư.

| Bằng chứng ngày | Quyết định |
|---|---|
| Tên file và tiêu đề cùng ngày D | Nhận D |
| Tên file và ngày gửi cùng D; tiêu đề khác/thiếu ngày | Nhận D, thông báo tiêu đề lệch |
| File không có ngày; tiêu đề có đúng một ngày D | Nhận D theo cơ chế cũ |
| Tên file khác D nhưng tiêu đề và ngày gửi đều D | Dừng vì mâu thuẫn |
| File đúng D nhưng tiêu đề/ngày gửi không xác nhận | Dừng vì thiếu bằng chứng |
| File, ngày gửi là D−1; tiêu đề D | Loại khỏi D |

Ngày nhận diện gồm dd/mm/yyyy, dd.mm.yyyy, dd-mm-yyyy, yyyy-mm-dd và dd.mm trong
tên file. Ngày thiếu năm lấy năm gần ngày gửi nhất (xử lý giao năm); thiếu ngày gửi
thì dùng năm tiêu đề nếu tiêu đề có đúng một ngày. Gmail internalDate ưu tiên hơn
header Date, chuẩn hóa về UTC+7. Không coi thời gian không có múi giờ là bằng chứng.

## Cache và lỗi

SQLite đặt tại `data_dir/handover/source-catalog.sqlite3`, tự tạo khi đọc lần đầu.
Khóa cache: tài khoản + message ID + MIME part; revision gồm phiên bản chính sách,
tên file và định danh/nội dung MIME body. Mỗi lượt vẫn lấy danh sách và metadata từ
Gmail; chỉ dùng cache tệp vẫn được tìm thấy và revision không đổi. Thư đã xóa không
được lấy từ catalog để bù. Lỗi API, phân trang, quyền, đọc Excel hoặc SQLite dừng lượt.

Ghi cache và snapshot trong một transaction sau khi đã đọc hết và xác nhận toàn bộ
nguồn. Lịch sử chỉ thêm khi tập bằng chứng thay đổi. Không lưu file Excel gốc, cookie
hay token trong catalog; có lưu mã đơn và header nguồn nên vẫn là dữ liệu nội bộ.
Không có lịch chạy nền hay chế độ offline. Tối đa 2.000 thư ứng viên và 20 trang mỗi
truy vấn; vượt giới hạn báo chưa đọc đủ, không kết luận từ dữ liệu một phần.

## Kiểm chứng và giới hạn

[Bộ kiểm thử nguồn](../tests/test_spx_handover_source.py) dùng Gmail giả lập và Excel
thật tạo trong bộ nhớ, gồm tình huống 657 mã có tiêu đề lệch một ngày. Không gọi gửi
mail hoặc sửa Sheet. Khi đổi chính sách chọn nguồn/đọc mã, tăng `POLICY_VERSION`
để không dùng lại mã cache theo quy tắc cũ.

Chưa hỗ trợ tự chọn bản đính chính, tự gộp nhiều chuyến hay tiêu đề ngoài mẫu địa
điểm/hãng hiện tại. Cần quy tắc nghiệp vụ riêng và kiểm thử trước khi mở rộng. Không
cam kết mọi lỗi Gmail/file đầu vào đều tự khôi phục; lỗi phải có nguyên nhân cụ thể.

## Kiểm chứng beta.28 ngày 07/12/2026

- 929 kiểm thử toàn dự án: 927 đạt, 2 bỏ qua theo cấu hình; không có kiểm thử thất bại.
- 38 kiểm thử riêng nguồn SPX; coverage nguồn 92%, catalog 100%, nhóm handover được đo 90%.
- Ruff đạt; mypy đạt 20 module cấu hình hiện hữu và 2 module SPX mới.
- Build PyInstaller, kiểm tra dữ liệu riêng tư trong bản phát hành và self-check EXE đều đạt.
- So sánh SHA256 với mốc đầu việc: trong code/UI có sẵn chỉ `handover.py` và số phiên bản
  trong `application.py` thay đổi; các module QC, RI, Check Gap và gửi mail không đổi.
- Ba agent được phân công nhưng dừng do giới hạn/lỗi quyền môi trường; agent chính
  hoàn tất triển khai và rà soát. Không tính đây là ba lượt review độc lập hoàn chỉnh.
- Chưa nghiệm thu module mới trên Gmail/WMS thật. Kiểm thử Gmail dùng giả lập và Excel
  tạo trong bộ nhớ; không gửi mail hoặc ghi Sheet thật trong lượt xác minh này.
