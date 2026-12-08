==============================================================
   TeleCRM Copilot v1.0.0  -  HƯỚNG DẪN SỬ DỤNG NHANH
==============================================================

Phần mềm chạy trên Windows 10/11 (64-bit). Không cần cài Python
hay bất kỳ phần mềm nào khác.


--------------------------------------------------------------
BƯỚC 1. GIẢI NÉN
--------------------------------------------------------------
1. Nhấp chuột phải vào file  tele-crm-copilot-v1.0.0-windows-x86_64.zip
   -> chọn "Extract All..." (Giải nén tất cả) -> bấm "Extract".
2. Nên giải nén vào một thư mục cố định, ví dụ:  D:\TeleCRM
   (KHÔNG chạy trực tiếp bên trong file .zip, KHÔNG để trong
   thư mục Downloads rồi xoá nhầm).

Lưu ý: toàn bộ dữ liệu của bạn (tài khoản, cài đặt, lịch sử) sẽ
được lưu trong các thư mục  data\ , sessions\ , backups\  tự tạo
ngay cạnh file .exe. Khi chuyển máy, hãy copy CẢ thư mục này.


--------------------------------------------------------------
BƯỚC 2. MỞ PHẦN MỀM
--------------------------------------------------------------
1. Nhấp đúp vào file  TeleCRM-Copilot.exe
2. Nếu Windows hiện cảnh báo màu xanh "Windows protected your PC":
   bấm "More info" (Thông tin thêm) -> bấm "Run anyway" (Vẫn chạy).
   Nếu Windows Firewall hỏi quyền mạng: bấm "Allow access" (Cho phép).
3. Một cửa sổ màu đen sẽ mở ra - đây là phần mềm đang chạy.
   Sau khoảng 2 giây, trình duyệt sẽ TỰ MỞ trang quản lý:
        http://127.0.0.1:8000
   Nếu trình duyệt không tự mở, hãy tự mở Chrome/Edge và gõ
   địa chỉ trên vào thanh địa chỉ.

   QUAN TRỌNG: KHÔNG đóng cửa sổ màu đen khi đang dùng.
   Đóng cửa sổ màu đen = TẮT phần mềm.


--------------------------------------------------------------
BƯỚC 3. NHẬP LICENSE KEY (chỉ làm 1 lần)
--------------------------------------------------------------
1. Lần đầu mở, màn hình sẽ hiện khung "Kích hoạt TeleCRM Copilot".
2. Dán License Key được cung cấp vào ô nhập, dạng:
        TCRM-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX
   (viết hoa/thường, có hay không có dấu gạch đều được)
3. Bấm "Kích hoạt". Khi báo "Kích hoạt thành công", trang sẽ tự
   tải lại và bạn vào được giao diện chính.
4. Từ lần sau mở phần mềm sẽ KHÔNG phải nhập lại key.

Nếu báo lỗi:
 - "License Key không hợp lệ": kiểm tra lại đã copy đủ key chưa.
 - "đã hết hạn": liên hệ nhà cung cấp để gia hạn.
 - "được cấp cho máy khác": bấm nút "Copy" bên cạnh "Mã máy" trên
   màn hình kích hoạt và gửi mã đó cho nhà cung cấp để cấp key mới.


--------------------------------------------------------------
BƯỚC 4. ĐIỀN API KEY (Gemini) TRONG TAB "CÀI ĐẶT"
--------------------------------------------------------------
Phần mềm dùng AI Google Gemini để đọc tin nhắn và soạn câu trả lời.

1. Lấy API Key miễn phí:
   - Truy cập  https://aistudio.google.com/apikey
   - Đăng nhập bằng tài khoản Google -> bấm "Create API key"
   - Copy toàn bộ chuỗi key vừa tạo (một chuỗi dài, ví dụ "AIza..." hoặc "AQ...").
2. Trên trang quản lý, bấm tab  "⚙️ Cài đặt".
3. Dán key vào ô  "Gemini API Key".
4. Kéo xuống cuối trang, bấm nút  "💾 Lưu cài đặt".

--------------------------------------------------------------
BƯỚC 5. ĐIỀN TELEGRAM API ID / API HASH (chỉ làm 1 lần)
--------------------------------------------------------------
Đây là mã ứng dụng Telegram cấp miễn phí, BẮT BUỘC có trước khi
đăng nhập tài khoản Telegram vào phần mềm.

1. Mở trình duyệt, vào  https://my.telegram.org
2. Nhập số điện thoại Telegram CÓ MÃ QUỐC GIA (VD: +84912345678)
   -> bấm "Next".
3. Mã xác nhận được gửi VÀO ỨNG DỤNG TELEGRAM (không phải SMS).
   Mở Telegram, copy mã và dán vào trang web -> "Sign In".
4. Bấm "API development tools".
5. Điền form (nếu chưa có ứng dụng):
     App title  : tên bất kỳ, VD  MyCRM
     Short name : chữ thường, 5-32 ký tự, VD  mycrm2026
     Platform   : Desktop
   Các ô khác bỏ trống -> bấm "Create application".
   (Nếu báo "ERROR": đổi Short name khác, tắt VPN rồi thử lại.)
6. Copy 2 dòng:
     App api_id   (một dãy số, VD 12345678)
     App api_hash (chuỗi 32 ký tự)
7. Trong phần mềm: tab "⚙️ Cài đặt" -> điền "Telegram API ID (mặc
   định)" và "Telegram API Hash (mặc định)" -> "💾 Lưu cài đặt".

Chỉ cần lấy 1 lần từ 1 số bất kỳ, dùng chung cho mọi tài khoản.
KHÔNG chia sẻ api_hash cho người khác.


Sau đó bạn có thể:
 - Tab "Proxy": thêm proxy (mỗi tài khoản Telegram dùng 1 proxy riêng).
 - Tab "Tài khoản": bấm "Đăng nhập SĐT" (nhập số dạng 0912345678
   hoặc +84912345678) -> nhập mã OTP gửi về Telegram, hoặc nhập
   file .session.
 - Tab "Nhóm": thêm nhóm cần hỗ trợ.
 - Bật công tắc "Worker phân tích" ở góc trên bên phải để bắt đầu.


--------------------------------------------------------------
CÂU HỎI THƯỜNG GẶP
--------------------------------------------------------------
* Mở lại file .exe khi phần mềm đang chạy?
  -> Phần mềm chỉ mở lại trình duyệt, không chạy thêm bản thứ hai.

* Muốn sao lưu dữ liệu?
  -> Tab "Cài đặt" -> mục "Sao lưu & phục hồi" -> "Sao lưu ngay".
     Phần mềm cũng tự sao lưu mỗi ngày vào thư mục backups\.

* Muốn chuyển sang máy khác?
  -> Tắt phần mềm, copy nguyên thư mục (gồm file .exe + data\ +
     sessions\ + backups\) sang máy mới. Nếu key khoá theo máy,
     cần xin key mới cho máy đó.

* Cổng 8000 bị phần mềm khác chiếm?
  -> Liên hệ nhà cung cấp để được hướng dẫn đổi cổng.

Mọi vấn đề khác vui lòng liên hệ nhà cung cấp phần mềm.
