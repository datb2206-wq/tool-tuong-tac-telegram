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
   - Copy chuỗi key (bắt đầu bằng "AIza...").
2. Trên trang quản lý, bấm tab  "⚙️ Cài đặt".
3. Dán key vào ô  "Gemini API Key".
4. Kéo xuống cuối trang, bấm nút  "💾 Lưu cài đặt".

Sau đó bạn có thể:
 - Tab "Proxy": thêm proxy (mỗi tài khoản Telegram dùng 1 proxy riêng).
 - Tab "Tài khoản": đăng nhập số Telegram hoặc nhập file .session.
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
