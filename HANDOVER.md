# Bàn giao — yt-dlp Web UI

**Cập nhật:** 2026-12-22 (Asia/Saigon). Nhánh làm việc `dev`; mốc trước phiên: `486bf6571`. Launcher `run-web-ui.bat` chạy và cập nhật từ `origin/dev`; `master` là nhánh upstream riêng.

## Đang làm dở

- Người dùng xác nhận Web UI đã tải được video công khai, nhưng chưa tải được video dành cho thành viên dù tài khoản có quyền xem. Chưa có URL cụ thể hoặc nguyên văn lỗi trong Web UI, nên chưa xác định được bước lỗi cuối cùng.
- Chẩn đoán chỉ đọc trên máy này thấy `Default/Network/Cookies` tồn tại nhưng mở file trả `PermissionError` khi Cốc Cốc đang chạy. Có cả profile `Default` và `Profile 1`; chưa xác nhận profile nào đăng nhập tài khoản thành viên. Không đọc hay lưu giá trị cookie.
- Đã thêm tùy chọn `YT_DLP_COOKIES_FILE`: Web UI dùng bản sao tạm của file Netscape `cookies.txt` do người dùng tự xuất, giữ nguyên file gốc. Có hướng dẫn trong `web-ui/README.md`. Chưa thử với cookie thật hoặc video thành viên; không mô tả luồng này là đã hoạt động thực tế.
- 6 unit test Web UI với dữ liệu giả đã đạt trên Windows; `git diff --check` đạt. Test đầu tiên trong sandbox lỗi quyền thư mục tạm; chạy ngoài sandbox đã đạt.

## Việc kế tiếp

1. Lấy URL video thành viên và nguyên văn lỗi ở bước đọc thông tin hoặc GET MP4/MP3; không yêu cầu người dùng gửi cookie.
2. Xác nhận profile có thể phát video trong Cốc Cốc và thử file `cookies.txt` xuất từ đúng profile qua `YT_DLP_COOKIES_FILE`; kiểm tra metadata trước, rồi MP4 và MP3. Xác nhận revision tại `/api/health`.
3. Nếu cookie được nhận nhưng vẫn lỗi, xem log yt-dlp về JS runtime, PO Token hoặc hạn chế format; đối chiếu tài liệu yt-dlp hiện hành trước khi sửa tiếp.

## Đang chờ chủ dự án quyết

- Người dùng cần chọn/cung cấp URL và thông báo lỗi để kiểm chứng video thành viên; việc xuất `cookies.txt` là bước chủ động trên máy của họ. Không gửi file cookie hoặc `Local State` qua chat.

## Lưu ý và bẫy

- Không sửa, xóa hay tải lên profile Cốc Cốc thật. File cookie chứa thông tin đăng nhập; chỉ giữ tại máy và ngoài repo. `.gitignore` đã loại `*cookies.txt`.
- `run-web-ui.bat` từ chối working tree bẩn. Sau khi commit và push `dev`, dùng launcher để kéo và chạy đúng revision. Không gộp `dev` vào `master` trong đợt kiểm tra này vì roadmap giữ app tách trên `dev`.
- Không có bằng chứng rằng quyền thành viên tự động được chuyển vào yt-dlp: cần đúng profile, cookie còn hiệu lực và có thể còn yêu cầu JS runtime/PO Token.

## File cần đọc trước

- `web-ui/app/main.py` — `coccoc_cookie_options`, `_sqlite_snapshot`, các route metadata/download.
- `web-ui/tests/test_coccoc_snapshot.py` — test snapshot và file cookie xuất.
- `web-ui/README.md` — cách chạy và cấu hình cookie.
- `web-ui/HANDOFF-COCCOC-COOKIE.md` — lịch sử lỗi SQLite và các thử nghiệm trước.
