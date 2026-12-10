# DEM Workspace 1.0.0-beta.31

## Bản beta.31

- Kết nối Sheet riêng tư kiểm tra quyền bằng một ô mỗi tab, tránh tải toàn bộ bảng lớn khi thiết lập.
- Gmail lưu token, người nhận và luồng báo cáo riêng theo từng tài khoản.
- Trong Cài đặt → Email có chọn luồng Gmail theo tháng; luồng đã lưu được đọc trực tiếp để giảm tìm kiếm.
- Nếu luồng hoặc To/CC đổi trước lúc gửi, DEM giữ Excel và yêu cầu xác nhận lại bản xem trước.
- Giữ các chức năng DEM BF, QC/Judging/Receiving, Arriving, RI, Check Gap và SeaTalk trong cùng bản cài.
- Bộ cài chỉ dành cho nội bộ: có cấu hình Sheet/người nhận nhóm dùng chung, không có token, cookie, mật khẩu, hồ sơ trình duyệt hoặc lịch sử của người phát hành.
- Người nhận cài EXE rồi đăng nhập tài khoản riêng trong Cài đặt. Quyền Sheet/WMS vẫn do hệ thống cấp; cài DEM không tự cấp quyền. SeaTalk cần cấu hình riêng nếu dùng.
- Chưa ký số bộ cài. Kiểm chứng Gmail/WMS thật trên máy người nhận là bước nghiệm thu riêng; kiểm thử phát hành không gửi mail thật.

## Bản giao người dùng

- Mở `DEM Workspace Setup.exe` để cài. Biểu tượng nằm trên Desktop và Start Menu.
- Bản này có Python đi kèm; người dùng không cần cài Python hoặc chạy BAT.
- Cần Google Chrome trên Windows để hiển thị ứng dụng và đăng nhập WMS.
- Chọn DEM BF, QC hoặc Chat Bot trong cùng cửa sổ.
- Mỗi người đăng nhập WMS bằng tài khoản riêng. Không đóng gói cookie hay mật khẩu.
- Dữ liệu bản cài nằm ở `%LOCALAPPDATA%\DEM Workspace\data`.
- Dữ liệu của bản mã nguồn cũ không tự động di chuyển. Cấu hình Sheet/SeaTalk/email cần được thiết lập riêng trước khi vận hành các chức năng này.
- Đóng ứng dụng sẽ dừng SeaTalk và tác vụ; không chạy ẩn dưới khay hệ thống.
- Gỡ ứng dụng trong Windows Settings giữ lại dữ liệu để tránh mất lịch sử.

## Phạm vi kiểm chứng

Beta.31 (09/12/2026): 984 kiểm thử được chạy, 982 đạt và 2 bỏ qua; mã thoát bộ kiểm thử là 0. Ruff toàn bộ mã/test đạt. Mypy 20 module chính và 4 module Gmail/thiết lập đạt. Coverage đo riêng ba module Gmail của lượt này là 83% (không phải coverage toàn dự án). Giao diện chọn luồng đạt kiểm thử trình duyệt offline về bấm lặp, hiển thị nội dung mail như văn bản, lựa chọn, lỗi API và phản hồi về muộn sau đóng hộp thoại. EXE beta.31 đạt self-check với dữ liệu tạm: khởi động, giao diện riêng tư, toàn bộ assets, bộ lệnh và tắt dịch vụ. Kiểm tra gói phát hành chặn token, hồ sơ cá nhân, database và mẫu chứa mã vận đơn đạt. Không chạy gửi thư thật hay ghi WMS/Sheet trong các bước này. Chưa nghiệm thu bộ cài trên máy đồng nghiệp hoặc kết nối thật bằng tài khoản của họ.

Bản build dùng `dist/mail31-candidate/DEM Workspace` và work directory riêng `build/mail31-pyinstaller`; NSIS nhận `RELEASE_DIR` trỏ tới chính bản candidate đã self-check. Bộ cài cũ được sao lưu trước khi thay thế. Không cài đè hay đóng ứng dụng đang chạy trên máy phát hành.

Beta.3: mẫu BBBG đã bỏ dữ liệu vận đơn và metadata tác giả, giữ các phần ZIP, công thức và định dạng gốc. Kiểm thử đầy đủ: 549 trường hợp, 547 qua, 2 bỏ qua. Bản build có kiểm tra chặn file dữ liệu, token, database, log và mẫu có vận đơn SPX. Đây là kiểm tra các mẫu đã biết, không bảo đảm phát hiện mọi loại bí mật. Nguồn Google Sheet chung được giữ làm mặc định theo yêu cầu của chủ ứng dụng; người nhận có thể trích xuất mã Sheet nhưng vẫn cần quyền Google để truy cập Sheet riêng tư. Không đóng gói dữ liệu hoặc quyền đăng nhập của chủ ứng dụng. Cấu hình nguồn riêng và bản sao lưu chỉ nằm trong data, không phát hành.

Beta.2: Cài đặt dùng CSS riêng tương thích chính sách CSP, có ba mục Tổng quan / Google Sheet / Email báo cáo, khung cuộn và chân hộp thoại cố định. Đã kiểm tra bố cục trên trình duyệt ở 1366×768 và 560×740; không tràn ngang. Bộ kiểm thử đầy đủ: 545 trường hợp, 543 qua, 2 bỏ qua. Bộ cài dùng tiếng Việt, có tùy chọn mở ứng dụng sau khi cài.

Bản beta đã kiểm thử hồi quy mã nguồn và kiểm tra offline chính tệp EXE: khởi động, trang riêng tư, tài nguyên giao diện, bộ lệnh, dừng dịch vụ. Chưa xác nhận đăng nhập thật và toàn bộ Good/Dame/combo/Receiving trên bản đóng gói. Chưa ký số bộ cài. Không phát hành như bản production đã nghiệm thu.

## Tạo lại bản phát hành

Beta.6: bỏ giới hạn 20 đơn trong draft; scan liên tục vẫn xếp hàng tuần tự. Giao diện gọi `qc xem good` để tra và khai báo Good mặc định trong một yêu cầu, không gọi khai báo riêng cho từng SKU. Lệnh `qc xem` cũ vẫn chỉ xem. Poll tiến độ chỉ cập nhật trạng thái/class dòng, không dựng lại ảnh và không ghi lại localStorage mỗi 700ms. Menu copy và tìm kiếm dùng được khi chạy. Dòng 46px, ảnh 34px, cột gọn hơn. Ghi WMS vẫn tuần tự và giữ các bước xác nhận/receipt chống ghi trùng; chưa đo tốc độ WMS thực tế. 37 kiểm thử QC đạt, gồm lượt 25 đơn không ghi WMS lúc tra.

Beta.5: QC thu thập UPC từ upc_barcode3 (chuỗi hoặc danh sách) và upc_code_list của cả thông tin SKU lẫn dòng đơn. Tách dấu phẩy/chấm phẩy/xuống dòng, giữ số 0 đầu mã. Khi khôi phục bảng có một đơn, chọn đơn trước khi đối chiếu UPC. Giữ chặn quét dư, UPC mơ hồ và UPC ngoài đơn. 36 kiểm thử QC/UPC đạt. Chưa xác nhận với mã UPC thực tế người dùng; draft cũ không tự có thêm barcode từ WMS.

Beta.4 tích hợp OAuth Desktop dùng chung và cấu hình báo cáo nhóm (Sheet, gid, cột kho, tiêu đề, người nhận, người nhận loại trừ, nhãn WH). Không kèm sender, token hoặc dữ liệu người dùng. Gmail lấy địa chỉ đã xác nhận từ Google, chỉ chấp nhận @shopee.com cho thiết lập báo cáo chung; project OAuth vẫn phải giữ Internal. Mẫu Excel dùng bản sạch trong ứng dụng. Cấu hình SeaTalk và quyền WMS vẫn riêng từng máy. Cấu hình báo cáo chung chứa địa chỉ người nhận nội bộ, nên chỉ bàn giao nội bộ; chưa đưa bộ cài lên GitHub công khai.

Sửa đăng nhập Google: bản đóng gói thiếu `abi3t-compat/python3t.dll` mà cryptography cần, gây ImportError trước khi mở trình duyệt. Spec nay kèm DLL ABI của Python. Kiểm tra offline EXE khởi tạo OAuth bằng cấu hình giả, không dùng tài khoản thật; đã đạt sau sửa. Tám kiểm thử cài đặt đạt. Lỗi thiết lập hiển thị bước và loại lỗi, không đưa nội dung ngoại lệ/token ra giao diện. Đăng nhập Google và cấp quyền thật vẫn cần kiểm tra trên máy người dùng.

1. Cài requirements và PyInstaller trong môi trường build.
2. Chạy `python scripts/build_desktop.py`.
3. Chạy EXE với `--self-check <đường dẫn JSON>` và kiểm tra `ok: true`.
4. Dùng NSIS chạy `makensis scripts/desktop-installer.nsi`.

Không thêm thư mục data, browser profile, file .env hoặc cấu hình tài khoản vào bản phát hành. Trong Cài đặt có kết nối Google Sheet, cấp quyền cập nhật RI, cấu hình Gmail và người nhận báo cáo. Chọn file OAuth Desktop JSON của tổ chức để kết nối Sheet trước khi thiết lập Gmail. Việc cấp quyền không gửi email hay dữ liệu thử. Màn hình cấu hình SeaTalk và cập nhật tự động chưa được tích hợp trong bản beta này.
