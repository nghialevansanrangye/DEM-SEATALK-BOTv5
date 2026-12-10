# DEM SeaTalk Bot

Ứng dụng desktop độc lập để đọc Google Sheets, đối chiếu WMS và gửi **báo cáo riêng cho từng kho VNDB và VNDL khi nhận lệnh `check gap` trên SeaTalk**. Bot không tự chạy theo giờ và không phụ thuộc việc lưu sổ trong DEM.

Workspace còn có luồng QC → Judging → Receiving và RI → Sheet → Rack. Check gap và RI là hai chức năng riêng: check gap so sánh file Onhand với Sheet; cập nhật RI thêm các bản ghi RI hợp lệ vào Sheet. Xem [kiến trúc và quy tắc nâng cấp](docs/ARCHITECTURE.md) trước khi thay các module dùng chung.

## Mail bàn giao SPX (beta.28)

Giữ lệnh `đối soát spx 06/12/2026`. DEM tìm thư gốc quanh ngày yêu cầu và đối chiếu
ngày trong tên file, tiêu đề, ngày gửi theo giờ Việt Nam. Nếu tiêu đề ghi 07/12
nhưng file `WH ngày 06.12.xlsx` và ngày gửi đều là 06/12, file được dùng cho 06/12
kèm thông báo về tiêu đề lệch ngày. Không dùng file đó cho ngày 07/12.

Danh mục nguồn riêng theo tài khoản giúp tránh tải và đọc lại tệp đã kiểm tra.
Mỗi lượt vẫn đồng bộ Gmail; lỗi đồng bộ không được thay bằng dữ liệu cache cũ.
Thư trả lời, thư chuyển tiếp và file đối soát do DEM tạo không được chọn làm nguồn.
Nhiều nguồn khác nhau cùng phù hợp sẽ báo rõ để xác định, không tự gộp hoặc chọn đại.
Lệnh xác nhận gửi mail và danh sách Reply all giữ nguyên. Xem
[quy tắc module SPX](docs/SPX_HANDOVER_SOURCE.md) để bảo trì và mở rộng.

## Cập nhật Sheet từ RI

### Lệnh chuẩn từ beta.27

```text
sheet VNDL 05/12/2026
sheet VNDB 7 day
sheet ALL 30 day
sheet VNDL 90 day
sheet VNDL 05/12/2026 Done=05/12/2026 Return=SPX
sheet VNDL 7 day Box=RIB00122,RIB00124 Received=06/12/2026
```

Lệnh `sheet` yêu cầu kho (`VNDL`, `VNDB`, `ALL`) và ngày `dd/mm/yyyy` hoặc
khoảng `7 day`, `30 day`, `90 day`; `3 tháng` vẫn tương đương 90 ngày.
Không phân biệt hoa/thường. Ngày đứng sau kho chọn đúng một ngày xuất WMS,
từ 00:00:00 đến 23:59:59 theo giờ Việt Nam. `Done=` và `Received=` chỉ lọc
cột trong file, không đổi khoảng xuất đã chọn.

Không nhập điều kiện: giữ Damage + có Box ID + Location RS của kho hoặc trống.
Có ít nhất một điều kiện: giữ Damage + **chỉ những điều kiện đã nhập**, không
tự thêm Box hoặc Location. Nhiều điều kiện kết hợp VÀ; danh sách Box cách nhau
bằng dấu phẩy kết hợp HOẶC. Vì vậy `Done=05/12/2026` vẫn lấy được dòng đã Rack
nếu Done Time đúng ngày. Done Time trống hoặc `-` không khớp ngày, được bỏ qua;
ngày có dữ liệu nhưng sai định dạng vẫn chặn ghi để tránh bỏ sót âm thầm.

Tên lọc ngắn: `Box` → Box ID, `Received` → Received Time, `Done` → Done Time,
`Location` → Location, `Return` → Return 3PL, `SKU` → SKU, `Qty` → Received Qty.
`Qty=4` lọc từng dòng bằng 4, không cộng tổng đơn. `Return=SPX`, `Return=GHN`
hoặc `Return=SPX,GHN`; tên hãng đầy đủ trong dấu nháy cũng được nhận.

Các lệnh cũ dưới đây còn dùng được. Thay đổi cần lưu ý: `done=...` nay chỉ lọc
Done Time; muốn xuất riêng một ngày phải ghi ngày đứng sau kho.

### Bộ lọc tùy chọn và lệnh tương thích

Dùng `cập nhật sheet [VNDB hoặc VNDL] tên=giá_trị ...`. **Sku Quality luôn cố định là Damage**, không cần ghi trong lệnh. Các điều kiện còn lại chỉ áp dụng khi được ghi, thứ tự tùy ý; các điều kiện kết hợp bằng **VÀ**. Không ghi kho thì chạy cả hai kho.

| Điều kiện | Cách ghi |
|---|---|
| SKU Quality | Luôn là Damage; `quality=Damage` vẫn được chấp nhận |
| Box ID có dữ liệu / trống | `box=có` / `box=trống` |
| Một hoặc nhiều rổ | `box=RIB00122` / `box=RIB00122,RIB00124,RIB00126,RIB00128` |
| Location RS / trống / một trong hai | `loc=RS` / `loc=trống` / `loc=RS,trống` |
| Location cụ thể | `loc=VNDB-DBC-01-01-11-01` |
| Done Time, bỏ phần giờ | `done=19/11/2026` (ngày tùy chọn, dd/mm/yyyy) |
| Return 3PL | `3pl=SPX` / `3pl=GHN` / `3pl=SPX,GHN` |
| Received Time, bỏ phần giờ | `Received Time=06/12/2026`, `received_time=06/12/2026` hoặc `received=06/12/2026` |
| Cột khác có trong RI | `Status=Done`, `SKU=00123`, `Received Qty=2`, `Operator="tên trong file RI"` |

Từ beta.26, bộ lọc tùy chọn nhận tên cột thực tế của RI. Có thể viết tên cột có
dấu cách hoặc dùng dấu gạch dưới; giá trị có dấu cách phải đặt trong dấu nháy.
Tên cột và giá trị văn bản so khớp toàn bộ, không phân biệt hoa/thường hoặc dấu
tiếng Việt; không tìm theo chuỗi con. Cột thiếu hoặc trùng tên sẽ chặn ghi Sheet,
không tự bỏ điều kiện. Các cột khác nhận `trống`/`blank` để chọn ô trống hoặc `-`,
`có`/`filled` để chọn ô có dữ liệu. Các bí danh cũ giữ quy tắc cũ, Damage luôn áp dụng.

Ví dụ: `cập nhật sheet VNDL box=RIB00122,RIB00124 Received Time=06/12/2026 3pl=SPX`.
Điều kiện ngày cho cột mới có tên kết thúc bằng Time hoặc Date dùng dd/mm/yyyy,
đọc được ngày Excel, ISO và ngày nguồn mm/dd/yyyy. Khi lọc Received Time, không
đọc Done Time; chỉ áp dụng cả hai nếu lệnh ghi cả hai điều kiện. Dấu `-` trong cột
ngày không khớp một ngày cụ thể, áp dụng cả `Done=`.
`Done=`, `Received=` và các cột khác chỉ lọc nội dung báo cáo, không đổi tham số xuất WMS;
phạm vi xuất vẫn mặc định 30 ngày hoặc khoảng 7/30/90 ngày được chọn trong lệnh.

Ví dụ `cập nhật sheet done=19/11/2026 3pl=SPX` lọc Damage, ngày và hãng, không ép Box ID hoặc Location. `cập nhật sheet box=RIB00122,RIB00124 done=19/11/2026 3pl=GHN` chọn các dòng Damage thuộc một trong hai rổ, đúng ngày và hãng. Bỏ điều kiện khỏi lệnh để không lọc cột đó, riêng Damage luôn áp dụng. Các mã rổ khớp chính xác, không phân biệt hoa/thường; dấu phẩy có nghĩa là chọn một trong các rổ. Không có khoảng trắng quanh dấu `=` hay dấu phẩy. Bot báo lại các điều kiện đã áp dụng trong kết quả.

Đích ghi là tab Damage After của kho; dòng có QC Remark đúng mẫu `MẤT XÁC 0% : WH ĐÓNG ĐÚNG SOP` được chuyển sang Missing After. Có thể kết hợp ngày xuất và `tên=giá_trị`, ví dụ `cập nhật sheet VNDL 05/12/2026 Done=05/12/2026`. Không trộn hãng viết đứng riêng với bộ lọc `tên=giá_trị`.

Thêm `SPX` hoặc `GHN` sau ngày để lọc thêm cột **Return 3PL**, ví dụ `cập nhật sheet 19/11/2026 SPX` hoặc `cập nhật sheet VNDB 19/11/2026 GHN`. SPX chọn **SPX Express**; GHN chọn cả **Giao Hàng Nhanh** và **GHN - Hàng Cồng Kềnh**. Mẫu ngắn có ngày yêu cầu WMS xuất khoảng ngày đó, rồi giữ điều kiện Damage, Box ID có dữ liệu và Location RS hoặc trống. Không ghi hãng thì không lọc Return 3PL.

Ngày trong lệnh dùng **dd/mm/yyyy**, còn Done Time dạng dấu gạch chéo trong RI dùng **mm/dd/yyyy**. `Done=19/11/2026` chỉ chọn Done Time `11/19/2026` ở mọi giờ trong file, không chọn ngày xuất. Bot không tự đảo ngày/tháng theo giá trị. Ngày đứng riêng trong mẫu ngắn chỉ chọn khoảng xuất WMS, không thêm một lần lọc cột Done Time sau tải.

- `cập nhật sheet`: giữ cách lọc cũ — Sku Quality = Damage, Location là RS của kho hoặc trống, Box ID có dữ liệu.
- `cập nhật sheet dd/mm/yyyy`: yêu cầu WMS xuất ngày do bạn nhập, ví dụ `cập nhật sheet 20/11/2026`, rồi áp dụng bộ lọc mặc định Damage, Box ID có dữ liệu và Location RS hoặc trống.
- Mặc định cập nhật cả hai kho. Để chọn một kho: `cập nhật sheet VNDB 20/11/2026` hoặc `cập nhật sheet VNDL 20/11/2026`.

Các chế độ giữ ánh xạ cột và công thức, chỉ thêm bản ghi chưa có sau khi đối chiếu Sheet. Không ghi ngày thì khoảng xuất mặc định là 30 ngày; ngày cụ thể được gửi thành khoảng xuất riêng cho WMS. Với `done=...`, Done Time trống không được chọn; thiếu cột hoặc ngày không đọc được sẽ báo lỗi trước khi ghi.

## Cài và cấu hình trên Windows

### Kết nối WMS bằng phiên Chrome

Mở DEM Workspace > tài khoản > **Đăng nhập WMS**. Đăng nhập tài khoản của bạn trên trang WMS trong cửa sổ Chrome mà app mở. Không cần sao chép cURL hoặc cài tiện ích. Mỗi người đăng nhập tài khoản riêng trên máy của mình; app không thu mật khẩu hoặc nhập lại mã đăng nhập của WMS.

App đọc danh sách kho được cấp quyền, chọn lần lượt VNDL và VNDB bằng chức năng chuyển kho của WMS, rồi giữ phiên riêng từng kho. Sau khi chuyển, app kiểm tra lại cả hai phiên trước khi hoàn tất. Nếu tài khoản chỉ có quyền một kho, app chỉ kết nối kho đó. Cửa sổ đăng nhập tự đóng sau khi xong; không cần để Chrome mở để chạy tác vụ.

QC, DEM, bot, RI và rack dùng bộ điều phối hiện có, với cookie kho và rổ tách riêng VNDL/VNDB. Đổi kho trong app chọn kết nối tương ứng. Khi đang có tác vụ, app chờ tác vụ đó hoàn tất trước khi thay phiên. Hủy hoặc lỗi đăng nhập không thay phiên đang dùng bằng phiên chưa xác nhận.

Phiên API WMS được mã hóa bằng Windows DPAPI trên máy để khôi phục khi mở lại app. DEM giữ hồ sơ Chrome riêng trong thư mục dữ liệu, không dùng hồ sơ Chrome cá nhân. Khi WMS từ chối xác thực, app thử lấy phiên mới bằng Chrome ẩn từ hồ sơ đó, xác minh đúng tài khoản/kho rồi thay kết nối tại lúc không có tác vụ WMS đang chạy. Chỉ một lượt phục hồi được chạy cùng lúc; lỗi mạng, HTTP 403 hoặc thời gian chờ thử lại không được coi là hết phiên. Không tự gửi lại thao tác ghi kho khi chưa rõ kết quả.

Nếu không phục hồi được, bấm **Đăng nhập WMS** để thao tác đăng nhập/OTP trên trang chính thức. **Đăng xuất / Hủy đăng nhập** hủy lượt lấy phiên đang mở, thu hồi khả năng dùng lại hồ sơ và xóa phiên API đã lưu khi không có tác vụ đang dùng WMS. Khi báo đang bận, chờ tác vụ kết thúc rồi đăng xuất lại. **Đổi tài khoản** đăng xuất rồi mở đăng nhập mới. Đóng app bình thường vẫn giữ hồ sơ để dùng lần sau. Phần **Kết nối thủ công (hỗ trợ)** dành cho xử lý sự cố. WMS vẫn có thể thu hồi phiên; phục hồi ngầm không bảo đảm đăng nhập tồn tại mãi.

Giữ nguyên cấu hình Sheet, Gmail và SeaTalk hiện có. Bản mã nguồn mở bằng [MO_BOT.bat](MO_BOT.bat); bản đóng gói mở bằng DEM Workspace.exe. Yêu cầu ghi WMS có kết quả chưa rõ không tự động được gửi lại.

## Bật nhận lệnh SeaTalk

Phần gửi tin và phần nhận sự kiện cần cấu hình riêng. Có App ID/Secret để gửi báo cáo chưa có nghĩa bot đã nhận được câu lệnh.

1. Trong **SeaTalk Developer Center**, mở ứng dụng bot → **Gọi lại sự kiện / Event Callback** → chọn **WebSocket** nếu tài khoản của bạn có lựa chọn này.
2. Bật sự kiện nhận tin nhắn riêng (`message_from_bot_subscriber`) hoặc nhận tin nhắc đến bot trong nhóm (`new_mentioned_message_received_from_group_chat`) theo nơi nhận đã cấu hình. Nếu muốn gõ `check gap` trong nhóm mà không nhắc bot, bật thêm sự kiện nhận tin nhóm `new_message_received_from_group_chat`. Hoàn tất cấp quyền/phạm vi và xuất bản cấu hình ứng dụng nếu SeaTalk yêu cầu.
3. Chạy `CAU_HINH_NHAN_LENH_SEATALK.bat` và **nhấn Enter** để dùng URL mặc định `wss://ws-openapi.haiserve.com/ws/bot` từ SeaTalk SDK 0.0.3 đã cung cấp. Chỉ nhập URL khác nếu SeaTalk Developer Center chỉ định môi trường khác. Không cần nhập lại hoặc gửi App Secret/token trong chat; bot dùng lại khóa đã lưu trong Windows Credential Manager.
4. Mở `MO_BOT.bat` và kiểm tra trạng thái **nhận lệnh SeaTalk đã kết nối**. Bot chạy bằng `pythonw`, không mở cửa sổ CMD riêng. Nếu SeaTalk có nút xác minh lại sự kiện, thực hiện khi bot đang kết nối. Cấu hình URL chỉ được kiểm tra cú pháp khi lưu; nó chưa chứng minh kết nối thực đã thành công.
5. Đợi cửa sổ bot báo đã kết nối WMS qua API. Không cần mở WMS trong Chrome.
6. Gửi các lệnh trong **Chức năng bot** qua tin nhắn riêng hoặc nhóm đã cấu hình. Ví dụ: `check gap`, `đối chiếu VNDB`, `đối chiếu VNDL`, `check loc VNDB-DWH-01-01-11-01`, `trạng thái`, `trợ giúp`. Trong nhóm, có thể nhắc bot trước câu lệnh, ví dụ **`@bot check gap`**. Bot gửi phản hồi về nơi nhận SeaTalk đã cấu hình; `check gap` bắt đầu đối chiếu hai kho và gửi báo cáo riêng theo thứ tự **VNDL** rồi **VNDB**.

Máy, app bot, mạng và phiên WMS cần đang hoạt động lúc nhận lệnh. Nếu chỉ thấy Callback URL và không có WebSocket trong SeaTalk, chưa thể dùng luồng WebSocket này; không dán Callback URL vào ô URL WebSocket. Cần xác nhận cơ chế nhận sự kiện được SeaTalk cấp cho ứng dụng trước khi bật nhận lệnh.

Bot chỉ nhận các lệnh được hỗ trợ từ nơi nhận đã cấu hình. Một sự kiện được SeaTalk chuyển lại không được tạo thêm lượt kiểm tra. Các câu không khớp lệnh hỗ trợ và tin của bot không tự kích hoạt kiểm kê. Dữ liệu App Secret giữ trong Windows Credential Manager; quyền đọc Sheet nằm trong `data/`; thông tin đăng nhập API WMS lưu trong Windows Credential Manager.

## Cập nhật RI vào Google Sheets

Gửi **`cập nhật sheet`** để xử lý lần lượt VNDL rồi VNDB, hoặc **`cập nhật sheet VNDL`** / **`cập nhật sheet VNDB`**. Các lệnh cũ `xuất file`, `xuất dame`, `xuất dem`, `xuất ri` vẫn là tên gọi tương thích của cùng chức năng. Bot tạo báo cáo RI_ORDER_REPORT, mặc định cho 30 ngày gần nhất, tải file gốc về `data/ri-reports/`, lọc và đối chiếu bản ghi rồi thêm vào đúng tab. File RI được xóa sau khi ghi Sheet thành công; file của lần nhập lỗi được giữ để phục hồi. Kết quả chỉ thông báo tổng WMS Qty và số SKU riêng từng kho; không gửi tệp RI đính kèm SeaTalk.

Bộ lọc mặc định giữ các dòng đồng thời thỏa **SKU Quality = Damage**, **Location trống hoặc bằng `<kho>-RS-01-01-1-01`**, và **Box ID không trống**. Hai lựa chọn Location độc lập: có lựa chọn nào thì lấy lựa chọn đó. Bot không cộng gộp các bản ghi RI khác nhau. Định danh bản ghi gồm kho, Return ASN, SKU, quality, box, batch và UID; cùng định danh lặp trong một file bị chặn để tránh ghi nhầm. Bản ghi đã có trong Sheet và nhật ký được dùng lại, kể cả khi file xuất mới có nội dung hoặc tên khác. Hai bản ghi không phân biệt được bằng các cột trên Sheet cũng bị chặn để đối chiếu.

Bộ ánh xạ cột nằm trong [ri_sheet_mapping.py](dem_bot/ri_sheet_mapping.py). WMS Qty và Actual Qty lấy Received Qty; Retail Model lấy Purchase Type; Value left (%) bằng 100% trừ Damage Percentage, định dạng `0%`. Issue và Remark lấy QC Remark; Type lấy phần trước số phần trăm đầu tiên. Các cột không có nguồn tương ứng được để trống. Quarter/Quater lấy quý và năm hiện tại theo giờ Việt Nam. Các giá trị cố định gồm After Outbound, Confirmed DEM, Damaged và Thanh lý.

Location_id được tìm trong Cell List của đúng kho theo tháng hiện tại, Return 3PL (SPX → DBC; GHN → DRT) và mức Damage Percentage (`>=70%` hoặc `<70%`). Purchase Type không tham gia chọn location. Không tìm thấy thì để trống; nhiều location khác nhau cùng khớp thì ngừng ghi để tránh chọn nhầm.

Chạy `python scripts/setup_ri_sheet.py` một lần để cấp quyền ghi Google Sheets riêng cho luồng RI. Quyền đọc phục vụ đối chiếu vẫn tách biệt. Bot kiểm tra đúng ID/tên tab, giữ cột công thức và ghi dữ liệu bằng một batch API. Nhật ký `written-<kho>-<hash>.json` lưu theo workbook/kho, gồm định danh và nội dung bản ghi đã ghi. Bot dùng các nhật ký cùng dữ liệu Sheet để ngăn thêm lại bản ghi giữa những file xuất khác nhau. Nếu kết quả ghi chưa rõ, hoặc bản ghi cũ đã đổi số lượng/nội dung, bot dừng để đối chiếu.

Lượt xuất được lưu trước khi gửi POST tại `data/ri-reports/pending-<kho>.json`. Nếu hết thời gian chờ hoặc bot đóng, lệnh tiếp theo tiếp tục theo dõi lượt còn nằm trong cửa sổ tìm kiếm Report Center. Khi lượt quá cũ khiến khoảng tìm kiếm vượt 30 ngày, bot lưu trữ nhật ký export cũ, đọc đầy đủ danh sách task hiện có rồi tạo export mới; receipt ghi Sheet và Rack vẫn giữ nguyên. Khi có nhiều tác vụ mới cùng khớp, bot dừng chọn file và lưu trữ lượt mơ hồ để lệnh sau tạo lượt mới. Task ID trả về không hợp lệ cũng chặn việc chọn file suy đoán. Cần phiên WMS hợp lệ và quyền ghi Sheet để hoàn tất.

Trước khi Rack, bot kiểm tra lại workbook, nội dung dòng Sheet, task rổ và Qty đang chờ trong WMS. Một bản ghi nguồn đã được gắn với task Rack trước đó không được dùng cho task mới khi tái sử dụng cùng mã rổ. Claim bản ghi và receipt lần gửi được lưu cùng transaction trước POST; kết quả chưa rõ không tự được giải phóng hoặc gửi lại. Snapshot cũ thiếu định danh phải cập nhật Sheet lại. Lịch sử cũ chỉ lưu SKU/Qty chưa đủ chứng minh bản ghi nào đã Rack, nên trường hợp đó cần đối chiếu.

## Tạo phiếu Excel và gửi Gmail

1. Chạy `CAU_HINH_GUI_MAIL.bat`. Nhập link Google Sheets có `gid`, đường dẫn file mẫu `.xlsx`, một hoặc nhiều địa chỉ Gmail gửi (cách nhau bằng dấu phẩy) và ít nhất một người nhận ban đầu. Mỗi tài khoản gửi cần đăng nhập Gmail và cấp quyền riêng. Với mẫu đã cung cấp, cột **F** là VNDB, cột **J** là VNDL; quyền Google Sheets bot đã cấu hình cần được cấp quyền xem trang tính này.
2. Trình duyệt yêu cầu cấp quyền gửi thư, xác minh email người gửi, đọc metadata và cập nhật label Gmail (`gmail.modify`). Quyền cập nhật Gmail cho phép Bot tự gắn label **WH** vào luồng báo cáo mới. Bot chỉ đọc header cần thiết (Subject, Message-ID, From, To, Cc, References) để tìm luồng và Reply all; không đọc body/nội dung thư. Các scope Gmail có thể yêu cầu xác minh OAuth theo chính sách Google. Không nhập mật khẩu hoặc token vào bot, SeaTalk hay cuộc trò chuyện; quyền OAuth từng tài khoản được lưu riêng trong `data/`. Nếu Google Cloud chưa bật Gmail API hoặc quản trị viên chặn quyền, cần nhờ quản trị viên cho phép Gmail API/OAuth.
3. Bot tìm trong label **WH** các luồng có tiêu đề ghi đúng tháng/năm của phiếu, ví dụ **tháng 11.2026**, **tháng 11/2026** hoặc **tháng 11-2026**, rồi chọn email mới nhất trong các luồng đó để **Reply all**. Bot giữ tiêu đề luồng đang có. Nếu chưa có luồng tháng tương ứng, Bot gửi email đầu tiên đến danh sách người nhận đã lưu trong Cài đặt, dùng tiêu đề **Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng mm.yyyy**, rồi tự gắn label WH. Vì vậy khi sang tháng mới, Bot bắt đầu luồng mới nếu WH chưa có luồng của tháng đó, thay vì trả lời luồng tháng cũ.
4. Trong Bot hoặc SeaTalk, gửi **`tạo phiếu gửi mail`**. Bot đọc tổng số đơn từ ô **Q15**, lấy VNDB từ **F16** và VNDL từ **J16** trở xuống theo thứ tự hàng, điền vào một bản sao của file mẫu và cập nhật số thứ tự/tổng trên phiếu. File đính kèm được đặt tên theo mẫu `BBBG -WH ngày dd-mm-yyyy.xlsx` (Windows không cho phép dấu `/` trong tên file). Ngày ở trường `Ngày (Date)` được cập nhật theo ngày hiện tại nhưng giữ nguyên định dạng ngày đã thiết lập trong file mẫu. Nội dung thư ghi ngày hiện tại theo `dd/mm/yyyy`, tổng lấy từ Q15 và danh sách chi tiết đính kèm. Bot bỏ khoảng trắng/ngắt dòng và ký tự định dạng ẩn thường gặp trong mã tracking; nếu ô có ký tự điều khiển không hỗ trợ, bot báo đúng địa chỉ ô để dễ sửa. File mẫu gốc không bị sửa.
5. Kiểm tra thông tin xem trước rồi gửi **`xác nhận gửi mail`** để Bot tìm luồng tháng tương ứng, gửi email kèm phiếu hoặc Reply all. Khi Reply all, Bot dùng người gửi/người nhận trong email được chọn và gộp thêm danh sách người nhận đã cấu hình; Cc được giữ ở Cc. Xác nhận hết hạn sau 30 phút; nếu có lỗi gửi, Bot không tự gửi lại để tránh gửi thư trùng. Tính năng này chạy khi bạn gửi lệnh xác nhận, không tự đặt lịch gửi.

Có thể gửi lại **`tạo phiếu gửi mail`** ngay khi phiếu cũ chưa gửi. Bot đọc lại Google Sheets, tạo bản Excel mới và thay phiếu đang chờ; lần `xác nhận gửi mail` tiếp theo chỉ gửi bản mới nhất, theo danh sách người nhận tại lần tạo mới. Thời hạn xác nhận 30 phút tính lại từ lần tạo mới. Sau khi gửi thành công, Bot tự dọn toàn bộ bản Excel phát sinh trong `data/email-reports`, kể cả bản cũ và bản lỗi; giữ nguyên file mẫu gốc. Phiếu khác còn đang chờ xác nhận hợp lệ hoặc đang gửi được giữ tạm để hoàn tất lượt đó. Nếu file đang mở hoặc không có quyền xóa, thư vẫn được ghi nhận đã gửi và Bot báo chưa dọn hết file. Nếu Bot đang gửi thì chờ có kết quả trước khi tạo lại. Trong SeaTalk, người tạo lại phiếu là người được xác nhận phiếu mới.

**Cập nhật bản sửa:** tắt Bot, giải nén đè các tệp mã nguồn vào thư mục Bot đang dùng và giữ nguyên thư mục `data/`; không xóa cơ sở dữ liệu. Chạy `CAU_HINH_GUI_MAIL.bat` một lần, nhập lại đầy đủ danh sách Gmail gửi đang dùng và chấp thuận quyền cập nhật Gmail để Bot gắn label WH. Bot tự yêu cầu cấp lại quyền cho tài khoản còn thiếu scope mới; không cần nhập lại Google Sheets hoặc file mẫu. Sau đó mở Bot, gửi `tạo phiếu gửi mail`, kiểm tra thông tin rồi gửi `xác nhận gửi mail`.

Bot lưu trạng thái gửi và lượt luân phiên tài khoản trong SQLite; chọn một tài khoản gửi cho cả tháng rồi luân phiên sang tài khoản kế tiếp ở tháng sau. Mỗi lượt xác nhận đều tìm lại luồng có đúng tháng/năm trong WH, không chỉ dùng thread ID đã lưu. Để thêm, bỏ hoặc đổi thứ tự tài khoản, chạy lại `CAU_HINH_GUI_MAIL.bat` và nhập danh sách đầy đủ tài khoản mong muốn; quyền đủ scope của tài khoản đã cấu hình được giữ nguyên. Bot tạo Message-ID trước khi gửi và ghi nhận kết quả từ phản hồi gửi Gmail; không cần đọc lại metadata của thư vừa gửi. Nếu Gmail đã nhận thư nhưng bước gắn label WH bị lỗi, Bot báo rõ thư đã gửi, giữ trạng thái đã gửi và lưu ID luồng để dùng tiếp; không gửi lại thư đó chỉ để gắn label. Lần gửi tiếp theo vẫn có thể nối luồng đã lưu khi luồng chưa hiện trong WH. Nếu lần gửi cũ có kết quả chưa rõ, phiếu của ngày sau vẫn được phép gửi; phiếu cùng ngày và lượt đang gửi tiếp tục bị chặn để tránh trùng thư. Hãy kiểm tra Gmail trước khi xử lý lại một lượt có kết quả chưa rõ.

Có thể mở **Cài đặt** trong giao diện DEM Bot để thêm, sửa hoặc xóa người nhận không giới hạn số lượng, rồi bấm **Lưu danh sách**. Danh sách này áp dụng cho các phiếu tạo sau khi lưu; phiếu đang chờ xác nhận vẫn giữ nguyên người nhận đã xem trước. Có thể lưu danh sách rỗng để tạm ngừng tạo phiếu cho đến khi thêm người nhận. Trong nhóm SeaTalk, chỉ người ở nhóm đã cấu hình mới có thể gọi lệnh; người tạo phiếu phải là người xác nhận gửi trong SeaTalk. Bot gửi phản hồi về nơi nhận SeaTalk đã cấu hình.

## Kết quả đối chiếu

Mỗi lượt hai kho gửi một thông báo SeaTalk cho từng kho. Tiêu đề và nội dung mỗi tin chỉ ghi kết quả của kho tương ứng; phần đầu tổng hợp số SKU **Khớp / File thiếu / WMS thiếu / Lệch Qty**. Chi tiết tối đa 5 chênh lệch theo mẫu:

```text
21184288115_194591001923 - VNDL-DBC-01-01-11-01
Sheet 0 / WMS 1 - Chỉ có trên WMS
```

CSV trong app chứa toàn bộ dòng chênh lệch với bốn cột **SKU, Location, Qty file, Qty WMS**. Tin nhắn giữ tổng Qty theo SKU, chỉ rõ các location lệch và bên thiếu; tổng khớp nhưng lệch giữa các location vẫn được báo. CSV lưu đầy đủ các location lệch. Khi chưa xác nhận được việc gửi tin, bot không tự gửi lại để tránh trùng báo cáo.

Bot gộp các tab kiểm kê liên quan đến kho trong Google Sheets đã cấu hình; bỏ tab Cell List/cấu hình và Missing theo cùng chính sách đọc private/public. Tự dò `Sku`, `Location_id`, `WMS Qty` hoặc `On-hand Qty`, rồi cộng số lượng theo SKU + location.

Bot xuất file Onhand riêng cho lượt check gap, đọc đầy đủ file rồi chọn năm zone DBC, DMT, DRT, DWH, EBD và tháng hiện tại theo giờ Việt Nam. Tháng là đoạn ngay trước đoạn cuối của location, ví dụ `VNDB-DWH-01-01-11-01` thuộc tháng 11. Cách này phát hiện cả SKU/location có trên WMS nhưng chưa dán vào Sheet. Không đọc đủ file hoặc một tab cần thiết lỗi thì ngừng kết luận cho kho đó, ghi rõ lỗi trong báo cáo và tiếp tục kho còn lại. File Onhand được xử lý trong bộ nhớ; app giữ CSV kết quả đối chiếu, không lưu file Onhand tải về.

## Lưu và khôi phục QC

Scan vận đơn chọn đúng đơn để đối chiếu SKU. Good là mặc định; bấm **Lưu** trong bảng sửa hoặc **Đủ** xác nhận số lượng đã kiểm. Số lượng kiểm, đơn đang chọn và rổ Good/Dame được lưu vào SQLite; xóa rồi thêm lại cùng vận đơn bắt đầu xác nhận kiểm mới.

Có thể scan đơn chờ trong khi lượt trước chạy. Worker giữ tiến độ của lượt mình và không ghi đè các đơn vừa thêm. Giao diện lưu trạng thái scan theo thứ tự; nếu mất phản hồi sau khi server đã lưu, lần thử tiếp theo xác nhận lại đúng trạng thái cũ trước khi lưu scan mới hơn. Hai cửa sổ sửa cùng trạng thái không tự ghi đè nhau; cửa sổ cũ được yêu cầu tải lại.

Mở lại app giữ nháp và receipt đã lưu. Sau gián đoạn, app gỡ cờ đang chạy chỉ khi không còn worker sở hữu lượt; bước đã hoàn tất và số lượng đã kiểm được giữ. Receiving chỉ thử lại phần xác định chưa thành công; kết quả gửi chưa rõ cần đối chiếu WMS. Đổi rổ không xóa receipt cũ. Nếu giao diện báo chưa lưu, phần đang hiển thị chưa chắc đã bền vững và cần xử lý lỗi lưu trước khi đóng app.

## Sử dụng và phát triển

Mở [MO_BOT.bat](MO_BOT.bat), dùng khung chat hoặc SeaTalk như trước. Biểu tượng khay hệ thống cho phép hiện, ẩn hoặc thoát bot; Workspace mở riêng từ giao diện chat. Gửi `cập nhật bot` hoặc `khởi động lại bot` để nạp mã đã có trên máy; lệnh này không tải bản cập nhật từ GitHub. Giữ nguyên thư mục `data/` khi cập nhật.

Luồng giao diện nằm tại [desktop.py](dem_bot/desktop.py), kết nối HTTP tại [direct_wms.py](dem_bot/direct_wms.py). [WorkspaceContext](dem_tool/context.py) truyền controller, đường dẫn dữ liệu và repository vào từng HTTP server; không thay database toàn cục hoặc chèn đường dẫn import khi mở Workspace. Module HTTP/WMS chung được dùng qua lớp chuyển tiếp tương thích để các chức năng hiện có gọi cùng một triển khai. Xem [kiến trúc](docs/ARCHITECTURE.md) để chọn đúng nơi mở rộng.

Các thao tác kho giữ khóa trong phạm vi kết nối cần thiết; mỗi kho có cookie jar riêng. Khi đổi phiên, bot đọc thông tin tài khoản/quyền kho do WMS trả về, kiểm tra Report Center và thử đọc tồn. Inventory bị HTTP 403 riêng lẻ không làm mất kết nối nếu quyền tài khoản/kho hợp lệ và Report Center dùng được; khi đó app không tuyên bố đã xác minh kho bằng dữ liệu inventory. Dữ liệu inventory rỗng cũng không phải bằng chứng đã xác minh warehouse context. Phiên thay thế lỗi không ghi đè phiên tốt đang dùng. Không dùng API `set_user_setting`.

## Kiểm thử và đóng gói

```powershell
.venv\Scripts\python.exe scripts\check.py
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m black --check .
.venv\Scripts\python.exe -m ruff check .
```

Kiểm thử dùng dữ liệu giả, không gửi tin hay truy cập WMS thực. Các thử nghiệm HTTP loopback cần cho phép tiến trình mở cổng cục bộ. [Kiểm thử trạng thái QC](tests/qc_state_regression.js) và [kiểm thử giao diện scan](tests/qc_scan_regression.js) chạy với [fixture trình duyệt](tests/qc_browser_fixture.js), không cần tài khoản WMS. Coverage Python cần gồm cả `dem_bot,dem_tool`; tỷ lệ này không đo JavaScript hoặc khả năng WMS thật chấp nhận thao tác.

Build ứng viên vào thư mục riêng và chạy `--self-check` với dữ liệu tạm trước khi thay bản đang dùng. Các lệnh trên là quy trình kiểm tra, không khẳng định bản hiện tại đã qua tất cả bước. Báo cáo bàn giao phải ghi riêng kết quả test/build offline, bước chưa chạy và nghiệm thu login, QC/Receiving, RI/Rack, Sheets trên hệ thống thật. Không lấy build thành công làm bằng chứng phiên hai kho hoặc thao tác ghi WMS đã hoạt động.

Trong Git checkout đã stage mã nguồn, chạy `python scripts/package_release.py`. ZIP trong `dist/` chỉ chứa mã nguồn được phép, loại `data`, profile và khóa/token. ZIP chưa phải EXE; máy đích vẫn cần Python và bước cài đặt.
