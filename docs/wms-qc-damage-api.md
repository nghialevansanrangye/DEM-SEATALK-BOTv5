# QC Dame: đối chiếu WMS ngày 2026-11-30

Đọc trực tiếp trang WMS đang đăng nhập: QC, Judging, Receiving. Không gửi thao tác ghi lên đơn thật. Các endpoint bên dưới được xác nhận từ mã frontend WMS, không phải bằng chạy thử POST trên dữ liệu kho.

## Mức hư hỏng

Nguồn: `enums.systemEnums.RmsReturnQcDamageDegree` của trang QC.

| damage_degree | Hiển thị | Giá trị lệnh app (giữ tương thích) |
|---|---|---|
| 1 | Minor (1%-10%) | 10 |
| 2 | Minor (11%-20%) | 20 |
| 3 | Moderate (21%-30%) | 30 |
| 4 | Moderate (31%-40%) | 40 |
| 5 | Major (41%-50%) | 50 |
| 6 | Major (51%-60%) | 60 |
| 7 | Severe (61%-70%) | 70 |
| 8 | Severe (71%-80%) | 80 |
| 9 | Critical (81%-90%) | 90 |
| 10 | Critical (91%-100%) | 100 |

QC Result: `Physical Damage - WH Error` = 5; `Physical Damage - 3PL Error` = 6. Không nhầm mã nguồn lỗi này với mã mức độ.

Dropdown app hiển thị số thứ tự, tên và khoảng phần trăm; mặc định 10. Khi mở lại khai báo, giữ mức đã lưu. Command vẫn nhận 10/20/.../100 và đổi sang mã 1..10 khi tạo khai báo; dữ liệu cũ mức 50 và 100 không cần di trú.

## Các API liên quan luồng hiện tại

Tiền tố: `/api/apps/process/returninbound/`.

QC (`riqc/`): `scan_sheet_id`, `search_asn`, `get_qc_work_list`, `get_qc_sku_info`, `save_qc_batch`, `pre_complete_qc_task`, `complete_qc_task`.

Judging (`judge/`): `scan_sheet_id`, `get_working_list`, `search_sku_checked_list`, `get_suggest_follow_up`, `next_item_judge`, `check_is_all_judged`, `confirm_judge`.

Receiving (`receiving/`): `scan_device_id`, `scan_sheet_id`, `select_receiving_asn`, `get_to_receive_item_list`, `save_received_item`, `get_working_list`, `confirm_received`.

Chỉ mở rộng các mức Dame; không thay đổi thứ tự ghi, kiểm tra kết quả, chống chạy lại, quy tắc combo, kho hoặc rổ. Xác nhận endpoint tồn tại không đồng nghĩa mọi payload đã được thử thành công trên đơn thật.

## Beta.16: tiếp tục tự động trong một lượt Run

Lỗi mất phản hồi đọc được thử tiếp tối đa hai lần, chờ 0,5 và 1 giây; nút Dừng ngắt được thời gian chờ. Mỗi lần tiếp tục dùng lịch sử đã lưu để không ghi lại QC/Judging thành công. Lỗi nghiệp vụ và kết quả ghi chưa rõ không được tự gửi lại.

Trước khi Receiving, lưu số lượng của đúng ASN/SKU trong rổ đích từ `receiving/get_working_list` (tham số `device_id`, `pageno`, `count`; cột `receive_qty`), đối chiếu trực tiếp mã trang WMS. Khi mất phản hồi lưu, chỉ xác nhận thành công nếu số lượng trong rổ tăng đúng lượng vừa gửi và item không còn số lượng chờ nhận. Lưu kết quả đối chiếu để tiếp tục sau khởi động lại. Sai rổ, lượng lệch hoặc thiếu bằng chứng thì giữ trạng thái chưa rõ, không gửi nhận trùng.

Không tự đóng rổ, không thay đổi khai báo Good/Dame, không tự nhận UID hoặc thông tin kiểm thực tế chưa được cung cấp. Timeout ở các bước ghi QC/hoàn tất QC/Judging chưa có bằng chứng đầy đủ vẫn cần đối chiếu; không tuyên bố tự phục hồi được mọi lỗi WMS.
