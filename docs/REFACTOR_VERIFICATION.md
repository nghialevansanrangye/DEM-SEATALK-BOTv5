# Kiểm chứng bản tái tổ chức kiến trúc

Ngày: 04/12/2026. Phạm vi: mã nguồn và bản đóng gói kiểm tra riêng; không triển khai đè app đang dùng, không thao tác tồn kho thật hoặc gửi tin thật.

## Kết quả

| Kiểm tra | Kết quả |
| --- | --- |
| Python unittest với coverage | 775 ca, không lỗi, 2 ca bỏ qua theo điều kiện môi trường |
| Kiểm thử bổ sung trình kiểm tra gói phát hành | 5 ca đạt, gồm từ chối thư mục thiếu/rỗng |
| QC JavaScript | 11 kiểm tra transport lưu scan + 8 kiểm tra giao diện đạt |
| Mypy | 16 module đạt; không phải toàn bộ dự án được kiểm tra kiểu |
| Ruff | Đạt; bỏ qua build/dist/data/backups/exports |
| Black | Đạt; định dạng mã nguồn, kiểm thử và script thống nhất |
| Compileall | Đạt cho dem_bot và dem_tool |
| PyInstaller | Đóng gói thành công ở thư mục refactor-candidate riêng |
| Self-check EXE | Khởi động, UI có xác thực, toàn bộ tài nguyên manifest, lệnh nội bộ và shutdown đạt |
| Kiểm tra privacy gói phát hành | Đạt các quy tắc phát hiện file dữ liệu riêng và mẫu có dữ liệu đơn |

Coverage Python đo cả `dem_bot` và `dem_tool`: **78%** (10.613 statement, 2.368 chưa chạy). Đây không phải tỷ lệ đúng của hệ thống, không đo JavaScript hoặc WMS thật, và không so trực tiếp với tỷ lệ cũ chỉ tính `dem_bot`. Một số module mới: report_jobs 100%, ri_putaway_store 97%, ri_sheet_records 93%, qc_repository 90%. Repository của DEM còn 46%, cần bổ sung kiểm thử hành vi khi phát triển các chức năng tiếp theo.

## Các lỗi đã kiểm chứng

- QC giữ số lượng kiểm/rổ khi mở lại; tránh ghi đè đơn scan thêm trong lúc worker chạy.
- Phản hồi lưu scan bị mất: thử xác nhận lại đúng snapshot trước khi gửi scan tiếp; xung đột thật yêu cầu tải trạng thái mới.
- Phản hồi nháp cũ về chậm không thay nháp mới. Xóa rồi thêm lại đơn không nhận số lượng kiểm cũ.
- Scan đơn tra lỗi không làm SKU tiếp theo cộng nhầm đơn trước. Lưu sửa hoặc Đủ xác nhận đủ số lượng.
- Dữ liệu RI cùng bản ghi ở file export mới không tự thêm trùng vào Sheet; workbook/kho là phần của định danh.
- Dùng lại rổ: nguồn thuộc task trước không được tính cho task mới. Nguồn mới phải khớp lượng WMS đang chờ.
- Rack thành công một phần rồi cập nhật Sheet: chỉ khôi phục phân bổ đã hoàn tất khi có nguồn/task/location/số lượng và receipt phù hợp; không gửi lại phần đã thành công.
- Export RI quá cửa sổ tìm kiếm được lưu lịch sử và lấy snapshot đầy đủ mới trước khi tạo lại. Task ID sai, trùng hoặc kết quả chưa rõ không được coi là file đúng.

## Giới hạn nghiệm thu

1. Chưa kiểm thử đăng nhập hoặc thao tác WMS/Google Sheets thật của bản này. Offline không chứng minh phiên hai kho còn hiệu lực hoặc dữ liệu WMS đã đồng bộ.
2. Khi API tạo export không trả task ID, theo dõi ứng viên không thể chứng minh tuyệt đối quyền sở hữu một task khác không phân biệt được. Nhiều ứng viên phải dừng chọn file.
3. Lịch sử Rack cũ không có source assignment không thể được suy ra chỉ từ SKU/số lượng. Trường hợp thiếu bằng chứng vẫn cần đối chiếu.
4. Mypy mới bao phủ 16 module; file điều phối lớn vẫn còn. Ranh giới repository/client/context giúp tách tiếp theo từng use case mà giữ API cũ.
5. Gói phát hành vẫn có các cấu hình đích Sheet dùng chung đã chủ ý cấu hình. Kiểm tra privacy theo quy tắc không thay thế kiểm toán bảo mật toàn diện.

## Chạy lại

- Python: `python -m coverage run --source=dem_bot,dem_tool -m unittest discover -s tests` với `PYTHONPATH=tests`; sau đó `python -m coverage report`.
- Kiểu/lint/format: `python -m mypy`, `python -m ruff check .`, `python -m black --check .`.
- QC trình duyệt: mở [qc_browser_regression.html](../tests/qc_browser_regression.html); trang chỉ dùng bộ điều khiển giả.
- Build: `python -m PyInstaller --noconfirm --distpath dist/refactor-candidate --workpath build/refactor-candidate DEMWorkspace.spec`.
- Chạy EXE với `--self-check <đường-dẫn-json>`; đọc trường `ok`, không chỉ dựa vào exit code.
- Kiểm tra gói: `python scripts/check_release_privacy.py "dist/refactor-candidate/DEM Workspace"`.

Xem [kiến trúc và quy tắc nâng cấp](ARCHITECTURE.md).
