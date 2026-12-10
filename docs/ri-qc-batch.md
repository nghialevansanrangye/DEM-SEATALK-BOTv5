# QC → Judging → Receiving hàng loạt

Chức năng chạy qua lệnh SeaTalk hoặc ô lệnh của bot, dùng phiên WMS trực tiếp riêng cho VNDB/VNDL. Khởi động lại bot từ mã nguồn đã cập nhật trước khi sử dụng. Nếu đang dùng bản đóng gói cũ thì cần đóng gói lại theo hướng dẫn triển khai của dự án.

## Khai báo

### Thao tác nhanh trên cửa sổ bot

Giao diện dạng bàn quét: kho, hai rổ và ô quét vận đơn nằm trên cùng; tiếp theo là thông báo xử lý và bảng chờ ngang. Bảng có vận đơn, SKU/tên hàng, lượng WMS, lượng khai báo, Good/Dame, kiểm tra đủ/thiếu và trạng thái WMS. Chọn dòng để khai báo hoặc chỉnh sửa ở phần bên dưới. Chỉ hiển thị chức năng đã hỗ trợ; không có nút tải In-transit, SKU Block, tự nhận đủ, đồng bộ web hay Dừng.

Nút **QC** mở cửa sổ làm việc lớn riêng, có thể đóng và mở lại mà không thoát bot. Bên trái là danh sách đơn và tiến độ khai báo; bên phải là SKU, Good/Dame, mức độ và hai ghi chú. Có nút copy vận đơn/SKU, sửa hoặc xóa khai báo, xóa đơn chưa chạy. Đổi loại Good/Dame bằng cách xóa khai báo loại cũ rồi lưu loại mới. Sau khi lượt bắt đầu ghi WMS, không cho sửa/xóa dữ liệu của lượt.

Phải khai báo đủ mọi SKU trong đơn trước khi thêm vận đơn tiếp theo. Quy tắc này áp dụng cả giao diện và SeaTalk. Vì vậy hãy quét từng vận đơn, hoàn tất khai báo rồi mới quét đơn kế tiếp; không gửi nhiều vận đơn mới cùng lúc.

Bấm **QC** ở thanh trên cùng. Chọn kho, quét vận đơn rồi Enter để hiện tên SKU và số lượng. Quét SKU để chọn đúng hàng, nhập số lượng, chọn Good hoặc Dame WH/3PL và bấm **Lưu SKU**. Có thể dùng **Cả đơn Good** sau khi đã kiểm toàn bộ đơn; nút này không dùng khi đơn đã khai báo Dame. Với Dame, chọn mức và điền hai ghi chú. Khai báo chỉ lưu vào lượt; chưa ghi QC lên WMS.

Quét tiếp các vận đơn (tối đa 20), nhập hai rổ một lần và bấm **Chạy cả lượt**. Lượt được lưu tại bot và có thể mở lại. Nếu WMS báo lỗi, thông báo xuất hiện ở cuối khung; không tự gửi lại các bước ghi có kết quả chưa rõ. Khai báo trên cửa sổ bot tách riêng với lượt SeaTalk.

### Lệnh SeaTalk (vẫn dùng được)

1. Tra một hoặc nhiều vận đơn (tối đa 20 trong một lượt):

   `qc xem VNDL SPXVN01234567890B,SPXVN01234567891B`

   Có thể gửi tiếp `qc xem VNDL <vận đơn>` để thêm vào lượt. Bot trả tên SKU, mã SKU và số lượng từ WMS. Bước này chưa gửi `save_qc_batch`.

2. Khai báo lượng đã kiểm thực tế:

   `qc good SPXVN01234567890B 123_456 2`

   `qc dame SPXVN01234567890B 123_456 1 wh 100 | RÁCH VỎ BAO BÌ | WH ĐÓNG SAI SOP`

   Hoặc dùng `3pl` thay `wh`. Hai phần sau dấu `|` lần lượt là ghi chú QC và ghi chú Judging; giữ dấu tiếng Việt. Mỗi SKU có thể gồm Good, Dame WH và Dame 3PL. Gửi lại cùng vận đơn + SKU + loại sẽ **thay số lượng/ghi chú** của loại đó, không cộng thêm.

   Mức đang xác minh: `50` → mã 5 (Major 41–50%); `100` → mã 10 (Critical 91–100%). Bot không suy đoán mã các mức khác. Mỗi SKU/loại trong lượt có một mức hư hỏng và một bộ ghi chú.

3. Xem lại: `qc danh sách`. Xóa toàn bộ khai báo chưa chạy: `qc xóa`.

4. Chạy: `qc chạy RIB00123 RIB00122`.

   **Rổ thứ nhất là Good, rổ thứ hai là Dame.** Cần đủ tổng lượng Good + Dame của mọi SKU. Hai rổ phải khác nhau. Bot xử lý tuần tự và dừng tại lỗi đầu tiên.

5. Bot báo hoàn tất khi đã QC, Judging và Receiving đủ lượng. **Người dùng tự đóng rổ.** Sau khi hoàn tất, dùng `qc xóa` để bắt đầu lượt khác.

Mỗi người gửi SeaTalk có lượt riêng. Lượt trong ô lệnh desktop tách khỏi lượt SeaTalk. Chưa hỗ trợ tự xác định chất lượng vật lý, UID, ngày sản xuất/hết hạn, checklist bắt buộc, thiếu/bất thường hoặc tranh chấp; các tình huống đó dừng để xử lý trên WMS.

## Judging và chống trùng

- Đọc mapping SKU thực tế từ WMS; SKU Judging có thể khác SKU QC và Receiving.
- Lấy gợi ý Follow Up từng item. Good dùng Receive; Dame chuyển Liquidate sang Receive khi WMS cho phép. Không đổi Dame thành Good.
- Giữ ngữ nghĩa mặc định của giao diện đã được xác minh từ request: WH `need_3pl_claim=0`, 3PL `need_3pl_claim=3`. Response chi tiết 3PL ban đầu có thể là 0 trước khi giao diện khởi tạo lựa chọn; không coi 0 đó là payload cuối cùng. Giá trị khác mẫu đã xác minh bị chặn.
- Lưu ghi chú QC và Judging riêng, không tự đặt câu nhận xét.
- Lưu nhật ký trước mỗi POST ghi dữ liệu. Nếu mất phản hồi, chặn gửi lại cả lượt, kể cả khởi động lại bot; cần đối chiếu WMS và nhật ký trước khi có thể xử lý tiếp. Chưa cung cấp lệnh bỏ chặn tự động.
- Khi lỗi ở bước đọc trước POST, có thể gửi lại đúng lệnh chạy và đúng hai rổ. Các bước đã được WMS xác nhận không bị gửi lại.
- Không xóa lượt đang chạy dở; lịch sử task còn được giữ sau khi xóa lượt hoàn tất để ngăn ghi trùng.

Các kiểm thử dùng WMS giả lập; chưa chạy xác minh trên dữ liệu kho thật. Không đưa cookie hay khóa đăng nhập vào file lệnh/test.
