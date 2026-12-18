==================================================================
        TeleCRM Copilot v1.0.0 - HƯỚNG DẪN SỬ DỤNG CHI TIẾT
==================================================================

TeleCRM Copilot giúp bạn chăm sóc khách hàng trong các nhóm Telegram
bằng AI: phần mềm đọc tin nhắn trong nhóm, AI (Google Gemini) soạn
câu trả lời, bạn duyệt rồi bấm gửi bằng tài khoản Telegram của mình.

Yêu cầu: máy tính Windows 10/11 (64-bit), có Internet.
Không cần cài Python hay phần mềm nào khác.


MỤC LỤC
------------------------------------------------------------------
  Bước 1.  Giải nén
  Bước 2.  Mở phần mềm
  Bước 3.  Nhập License Key (chỉ 1 lần)
  Bước 4.  Lấy và điền Gemini API Key (AI)
  Bước 5.  Lấy và điền Telegram API ID / API Hash
  Bước 6.  Thêm proxy
  Bước 7.  Đăng nhập tài khoản Telegram
  Bước 8.  Thêm nhóm cần hỗ trợ
  Bước 9.  Phân tích nhóm - AI soạn câu trả lời
  Bước 10. Duyệt và gửi câu trả lời
  Bước 11. Chạy tự động hằng ngày
  Bước 12. Lịch gửi - tự gửi mẫu tin soạn sẵn 24/24
  Bước 13. Tự trả lời tin nhắn riêng (người lạ nhắn tới)
  Phần A.  Giải thích các mục trong tab Cài đặt
  Phần B.  Sao lưu, phục hồi, chuyển sang máy khác
  Phần C.  Lỗi thường gặp và cách xử lý
  Phần D.  Lời khuyên để tài khoản an toàn


==================================================================
BƯỚC 1. GIẢI NÉN
==================================================================
1. Nhấp chuột phải vào file
       tele-crm-copilot-v1.0.0-windows-x86_64.zip
   -> chọn "Extract All..." (Giải nén tất cả) -> bấm "Extract".
2. Nên giải nén vào một thư mục cố định, ví dụ:  D:\TeleCRM
   - KHÔNG chạy trực tiếp bên trong file .zip.
   - KHÔNG để trong thư mục Downloads (dễ bị xoá nhầm).

Sau khi giải nén sẽ có 2 file:
   TeleCRM-Copilot.exe   - phần mềm
   README.txt            - hướng dẫn này

Lần chạy đầu, phần mềm tự tạo thêm các thư mục cạnh file .exe:
   data\       - dữ liệu (cài đặt, tài khoản, nhóm, lịch sử)
   sessions\   - phiên đăng nhập Telegram (RẤT QUAN TRỌNG, không
                 gửi cho ai: ai có các file này là vào được tài khoản)
   backups\    - các bản sao lưu tự động
=> KHÔNG xoá các thư mục này.


==================================================================
BƯỚC 2. MỞ PHẦN MỀM
==================================================================
1. Nhấp đúp vào  TeleCRM-Copilot.exe
2. Nếu Windows hiện khung xanh "Windows protected your PC":
   bấm "More info" (Thông tin thêm) -> bấm "Run anyway" (Vẫn chạy).
   Nếu Windows Firewall hỏi quyền mạng: bấm "Allow access" (Cho phép).
3. Một cửa sổ MÀU ĐEN mở ra - đây là phần mềm đang chạy.
   Khoảng 2 giây sau, trình duyệt TỰ MỞ trang quản lý:
        http://127.0.0.1:8000
   Nếu trình duyệt không tự mở: mở Chrome/Edge, gõ địa chỉ trên.

   QUAN TRỌNG:
   - Đóng cửa sổ màu đen = TẮT phần mềm. Hãy để nó chạy (có thể thu nhỏ).
   - Đóng tab trình duyệt KHÔNG tắt phần mềm; mở lại địa chỉ trên là dùng tiếp.
   - Nhấp đúp file .exe khi phần mềm đang chạy: chỉ mở lại trình duyệt,
     không chạy thêm bản thứ hai.

Đổi ngôn ngữ giao diện: dùng ô 🌐 viền tím ở GÓC TRÊN BÊN PHẢI màn hình
(Tiếng Việt, English, Português, 中文, Bahasa Indonesia, Русский).

Trang quản lý có các tab:
   📊 Tổng quan - số liệu, biểu đồ, hoạt động realtime
   📝 Duyệt tin - câu trả lời AI soạn, chờ bạn duyệt
   👤 Tài khoản - tài khoản Telegram dùng để trả lời
   🌐 Proxy     - proxy cho từng tài khoản
   👥 Nhóm      - các nhóm Telegram cần hỗ trợ
   📢 Lịch gửi  - tự gửi mẫu tin soạn sẵn theo chu kỳ
   💬 Tin nhắn riêng - tự trả lời người lạ nhắn tới tài khoản
   📜 Nhật ký   - lịch sử mọi hoạt động
   ⚙️ Cài đặt   - API Key, giới hạn, giờ hoạt động, sao lưu...


==================================================================
BƯỚC 3. NHẬP LICENSE KEY (chỉ làm 1 lần)
==================================================================
1. Lần đầu mở, màn hình hiện khung "Kích hoạt TeleCRM Copilot".
2. Dán License Key nhà cung cấp gửi cho bạn, dạng:
        TCRM-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX
   (viết hoa/thường, có hay không có dấu gạch đều được)
3. Bấm "Kích hoạt". Báo "Kích hoạt thành công" -> trang tự tải lại.
4. Những lần sau mở phần mềm KHÔNG phải nhập lại.

Xem hạn dùng: tab ⚙️ Cài đặt -> mục "🔑 Bản quyền (License)".
Khi còn dưới 7 ngày, phần mềm sẽ nhắc để bạn gia hạn.

Nếu báo lỗi:
 - "License Key không hợp lệ" / "sai định dạng": kiểm tra đã copy ĐỦ key.
 - "đã hết hạn": liên hệ nhà cung cấp để gia hạn.
 - "được cấp cho máy khác": bấm nút "📋 Copy" cạnh "Mã máy" trên màn
   hình kích hoạt, gửi mã đó cho nhà cung cấp để được cấp key đúng máy.


==================================================================
BƯỚC 4. LẤY VÀ ĐIỀN GEMINI API KEY (bộ não AI)
==================================================================
1. Mở  https://aistudio.google.com/apikey
2. Đăng nhập tài khoản Google -> bấm "Create API key".
3. Copy TOÀN BỘ chuỗi key vừa tạo (chuỗi dài, ví dụ "AIza..." hoặc "AQ.").
4. Trong phần mềm: tab ⚙️ Cài đặt -> mục "🔑 Kết nối"
   -> dán vào ô "Gemini API Key".
   Ô "Model" để mặc định:  gemini-3.5-flash
5. Kéo xuống CUỐI trang -> bấm "💾 Lưu cài đặt"
   (nút chuyển xanh "✔ Đã lưu" là thành công).
6. Bấm nút "Thử Gemini" -> báo "Kết nối ... thành công" là xong.


==================================================================
BƯỚC 5. LẤY VÀ ĐIỀN TELEGRAM API ID / API HASH (bắt buộc)
==================================================================
Đây là mã ứng dụng Telegram cấp MIỄN PHÍ, bắt buộc phải có trước khi
đăng nhập tài khoản Telegram. Chỉ cần lấy 1 LẦN, dùng chung cho mọi
tài khoản.

1. Mở  https://my.telegram.org
2. Nhập số điện thoại Telegram CÓ MÃ QUỐC GIA (VD: +84912345678)
   -> bấm "Next".
3. Mã xác nhận được gửi VÀO ỨNG DỤNG TELEGRAM (không phải SMS):
   mở Telegram, xem tin nhắn từ tài khoản "Telegram", copy mã,
   dán vào trang web -> đăng nhập.
4. Bấm vào ô "Development Tools".
   !!! TUYỆT ĐỐI KHÔNG bấm "Delete account" (xoá vĩnh viễn tài khoản).
5. Điền form "Create new application":
     App title  : tên bất kỳ, ít nhất 5 ký tự, KHÔNG chứa chữ
                  "Telegram". VD:  MyCRM Tool
     Short name : chỉ chữ và số, không dấu cách, 5-32 ký tự.
                  VD:  mycrmtool2026
     URL        : để trống
     Platform   : bấm chọn "Desktop"
     Description: VD  Personal desktop client
   -> bấm "Create application".
   (Nếu báo lỗi: đổi Short name khác, tắt VPN rồi thử lại.)
6. Trang hiện ra 2 dòng, copy lại:
     api_id   - một dãy số, VD 12345678
     api_hash - chuỗi 32 ký tự
7. Trong phần mềm: tab ⚙️ Cài đặt -> mục "🔑 Kết nối" -> điền
     "Telegram API ID (mặc định)"   <- api_id
     "Telegram API Hash (mặc định)" <- api_hash
   -> kéo xuống cuối -> "💾 Lưu cài đặt".

KHÔNG chia sẻ api_hash cho người khác.


==================================================================
BƯỚC 6. THÊM PROXY (khuyên dùng)
==================================================================
Mỗi tài khoản Telegram nên dùng 1 proxy RIÊNG (phần mềm không cho
2 tài khoản dùng chung 1 proxy), giúp giảm rủi ro bị khoá.
Có thể bỏ qua bước này khi chỉ test, nhưng khi dùng thật nên có.

Thêm 1 proxy: tab 🌐 Proxy -> khung "Thêm proxy" -> điền
   Tên gợi nhớ, loại (SOCKS5 / HTTP / SOCKS4), Host/IP, Port,
   Username và Password (nếu proxy có) -> bấm "＋ Thêm".

Thêm nhiều proxy: khung "Thêm hàng loạt", mỗi dòng 1 proxy theo dạng:
   host:port
   host:port:user:pass
   socks5://user:pass@host:port
-> chọn loại -> bấm "＋ Thêm hàng loạt".

Sau khi thêm, bấm nút Test ở từng proxy để kiểm tra kết nối.
Cột "Tài khoản đang dùng" cho biết proxy đã gán cho ai hay còn "Trống".
Nút "🔗 Tự gán proxy trống cho tài khoản": tự chia mỗi tài khoản 1 proxy.


==================================================================
BƯỚC 7. ĐĂNG NHẬP TÀI KHOẢN TELEGRAM
==================================================================
Nên dùng tài khoản Telegram dành riêng cho chăm sóc khách hàng
(không nên dùng tài khoản cá nhân chính).

Cách 1 - Đăng nhập bằng số điện thoại:
1. Tab 👤 Tài khoản -> bấm "＋ Đăng nhập SĐT".
2. Ô bên trái: chọn MÃ QUỐC GIA (mặc định +84 · Việt Nam).
   Ô bên phải: gõ số như bình thường, VD  0912345678
   (phần mềm tự bỏ số 0 đầu và hiện số đầy đủ bên dưới:
    → +84912345678 - kiểm tra lại cho đúng).
3. Chọn proxy cho tài khoản (danh sách chỉ hiện proxy còn trống).
   Ô API ID / API Hash: để trống (dùng mã đã lưu ở Bước 5).
4. Bấm "Gửi mã OTP".
5. Mã OTP gửi về ỨNG DỤNG TELEGRAM của số đó (tin nhắn từ
   "Telegram"). Nhập mã -> bấm "Xác nhận".
6. Nếu tài khoản có bật xác minh 2 bước: nhập MẬT KHẨU 2 LỚP
   (mật khẩu bạn tự đặt trong Telegram, không phải mã OTP)
   -> bấm "Đăng nhập".
7. Báo "Đăng nhập thành công" -> tài khoản hiện trong bảng, cột
   Live/Die là "LIVE" là dùng được.

Cách 2 - Nhập file .session có sẵn (Telethon):
   Tab 👤 Tài khoản -> "Choose Files" chọn file .session -> chọn
   proxy ("Tự gán proxy trống" khi nhập nhiều file) -> bấm "Import".

Các nút hữu ích trong tab Tài khoản:
   🔍 Check Live/Die  - kiểm tra tài khoản còn hoạt động
   🤖 Check @SpamBot  - xem Telegram có đang hạn chế tài khoản không
   🪪 Đồng bộ hồ sơ   - đổi tên/username/bio/ảnh đại diện hàng loạt
   Ô giới hạn         - số tin tối đa tài khoản được gửi mỗi ngày
   Cột "DM hôm nay"   - tick = tài khoản này được tự trả lời tin nhắn
                        riêng (Bước 13), số bên cạnh = đã trả lời hôm nay

Quản lý nhiều tài khoản (VD 30 tài khoản):
   - Dòng thống kê phía trên bảng: Tổng / LIVE / Die / Tạm dừng /
     LIMITED / Chưa proxy / Đang tắt. BẤM vào ô nào để lọc nhanh các
     tài khoản đó (VD bấm "Chưa proxy" để xem TK nào cần gán proxy).
   - Ô tìm kiếm: gõ số điện thoại, tên hoặc username.
   - Tick ô đầu dòng để chọn nhiều tài khoản, rồi dùng các nút
     "Với TK đã chọn": Bật / Tắt / Bật hoặc Tắt tự trả lời DM.


==================================================================
BƯỚC 8. THÊM NHÓM CẦN HỖ TRỢ
==================================================================
CÁCH NHANH NHẤT - lấy TẤT CẢ nhóm tài khoản đang tham gia:
  1. Tab 👥 Nhóm -> bấm nút "📥 Lấy nhóm từ tài khoản".
  2. Chọn tài khoản -> bấm "🔍 Tải danh sách nhóm". Phần mềm hiện mọi
     nhóm tài khoản đó đang ở trên Telegram (kèm số thành viên).
  3. Nhóm chưa có trong phần mềm được tick sẵn. Nhóm ghi "✔ đã có" là
     đã thêm rồi - phần mềm tự ghi nhận tài khoản này cũng đang ở nhóm
     đó (để dùng cho Lịch gửi), KHÔNG cần tick. Chỉ tick nhóm "đã có"
     khi muốn đổi tài khoản PHỤ TRÁCH (tài khoản AI trả lời) sang tài
     khoản này.
     Có ô "Tìm nhóm...", nút Chọn tất cả / Bỏ chọn, ô Tag (tuỳ chọn).
  4. Bấm "＋ Thêm nhóm đã chọn". Mỗi nhóm mất vài giây để kiểm tra
     quyền, danh sách nhóm tự cập nhật dần.
  (Kênh chỉ hiện nếu tài khoản là chủ/admin được đăng bài.)

NHÓM CÓ NHIỀU CHỦ ĐỀ (Topics - VD nhóm có mục "Chợ", "Hỏi đáp"...):
  Nhiều nhóm chỉ cho đăng bài ở 1 chủ đề (VD "Chợ"), đăng chủ đề khác
  sẽ bị ban. Cách chỉ đăng vào đúng 1 chủ đề:
  1. Trên Telegram mở chủ đề đó -> bấm chuột phải 1 tin bất kỳ trong
     chủ đề -> "Copy Message Link" (Sao chép liên kết). Link dạng
         https://t.me/tennhom/2780362
  2. Dán link này vào ô link ở khung "Thêm nhóm" -> chọn tài khoản ->
     "＋ Thêm & kiểm tra quyền".
  3. Nhóm hiện dòng "📌 Chủ đề: <tên chủ đề>". Từ đó phần mềm CHỈ đọc
     tin và CHỈ đăng (AI trả lời + Lịch gửi) trong chủ đề này.
  Nhóm đã thêm trước đó (hiện "📌 Chủ đề: General (chung)" màu cam):
  làm lại bước 1-2 với link chủ đề, phần mềm tự cập nhật (không tạo
  nhóm trùng). Muốn quay về General: thêm lại bằng link t.me/tennhom/1.
  Thêm lại nhóm bằng @username / "📥 Lấy nhóm từ tài khoản" / thêm hàng
  loạt KHÔNG làm mất chủ đề đã chọn.
  CÁCH NHANH NHẤT - CHỌN CHỦ ĐỀ TỪ DANH SÁCH:
  Nhóm có Chủ đề hiện dòng "📌 Chủ đề: ... ▾" dưới tên nhóm -> BẤM vào
  dòng đó -> hiện TOÀN BỘ chủ đề của nhóm -> tick chủ đề cần đăng ->
  💾 Lưu. Chủ đề có 🔒 "đang khoá" = chỉ admin được đăng, bị làm mờ,
  không chọn được (đăng vào đó sẽ lỗi TOPIC_CLOSED). Nút "🔄 Tải lại
  chủ đề" đọc lại danh sách mới nhất từ Telegram (nút "Kiểm tra quyền"
  cũng tự cập nhật danh sách này).
  VD nhóm Nghiện Plus: chủ đề chung "Sảnh tiếp khách (Không buôn bán)"
  đang KHOÁ -> phải chọn "Chợ Mới (New market)".
  Lịch gửi báo lỗi ở nhóm chủ đề: xem cột Trạng thái (ghi rõ mã lỗi
  Telegram + cách sửa). Thường gặp:
   - TOPIC_CLOSED -> chủ đề đang khoá (phần mềm tự đánh dấu 🔒) hoặc
     nhóm đang đăng vào General đã khoá -> bấm "📌 Chủ đề" chọn chủ đề
     đang mở.
   - CHAT_GUEST_SEND_FORBIDDEN -> tài khoản gửi chưa tham gia nhóm:
     vào nhóm bằng tài khoản đó trên Telegram.

CÁCH THÊM TỪNG NHÓM BẰNG LINK (khi tài khoản chưa vào nhóm):
1. Lấy link nhóm trên Telegram (máy tính hoặc điện thoại):
   - Nhóm công khai: dùng @username của nhóm, hoặc link t.me/tennhom
   - Nhóm riêng tư: mở nhóm -> bấm vào TÊN NHÓM ở trên cùng ->
     bấm biểu tượng bút chì (Edit / Quản lý nhóm) -> "Invite Links"
     (Link mời) -> "Copy Link". Link dạng  https://t.me/+AbCd...
     (Cần là chủ nhóm hoặc admin mới lấy được link mời.)
2. Trong phần mềm: tab 👥 Nhóm -> khung "Thêm nhóm":
   - Ô link: dán link / @username / ID nhóm
   - Chọn tài khoản phụ trách (tài khoản sẽ trả lời trong nhóm)
   - Tag: nhãn tuỳ ý để phân loại, VD "Hỗ trợ kỹ thuật"
   - Tick "Tham gia nhóm" nếu tài khoản CHƯA có trong nhóm
   - KHÔNG tick "Tự động (nội bộ)" (để mọi câu trả lời qua bạn duyệt)
   -> bấm "＋ Thêm & kiểm tra quyền".
3. Cột "Quyền / Slow Mode" hiện "✔ Có thể gửi tin" là sẵn sàng.
   Nếu "✖ ..." đỏ: đọc lý do (VD nhóm khoá chat, tài khoản bị hạn chế,
   link mời hết hạn...).

Nút ở mỗi nhóm:
   ▶ Phân tích - đọc tin nhắn và để AI xử lý NGAY (xem Bước 9)
   🛡 Quyền     - kiểm tra lại quyền gửi tin trong nhóm
   🧠 AI        - cấu hình AI riêng cho nhóm này (lời nhắc, chủ đề,
                  link tài liệu, chính sách link, reaction)
   Xoá          - bỏ theo dõi nhóm (có thể chọn cho tài khoản rời nhóm)

Chọn NHIỀU nhóm 1 lúc:
   - Tick ô đầu mỗi dòng (ô trên tiêu đề = chọn tất cả nhóm đang hiển
     thị). Một thanh màu tím hiện ra với các nút áp dụng cho mọi nhóm
     đã chọn:
       ▶ Phân tích, 🛡 Kiểm tra quyền, Bật, Tắt, Mở lại,
       Tự động bật/tắt, Gán tài khoản, Gán tag, Đặt giới hạn tin/ngày,
       📢 Tạo lịch gửi cho các nhóm này, Xoá.
   - Bộ lọc phía trên bảng: theo tag, theo TÀI KHOẢN phụ trách, theo
     trạng thái (Gửi được / Không gửi được / Tạm dừng / Đang tắt /
     Tự động). Mẹo: lọc theo 1 tài khoản -> tick ô tiêu đề -> "Gán tài
     khoản" để chuyển cả loạt nhóm sang tài khoản khác.

AUTO-JOIN NHÓM (tham gia hàng loạt, xoay vòng tài khoản)
  Tab 👥 Nhóm -> mở khung "🚪 Auto-Join nhóm":
  1. Dán danh sách nhóm, mỗi dòng 1 nhóm: https://t.me/tennhom,
     @tennhom, link mời https://t.me/+abc... hoặc t.me/joinchat/...
  2. Tick các tài khoản sẽ join (hoặc "Chọn tất cả").
  3. Nghỉ tối thiểu / tối đa (giây): giữa 2 lượt join nghỉ ngẫu nhiên
     trong khoảng này (thấp nhất 30 giây; khuyên dùng 60-120).
  4. Cách chia:
     - "Mọi tài khoản join mọi nhóm": Acc1 vào nhóm 1 -> nghỉ -> Acc2 vào
       nhóm 1 -> nghỉ -> ... rồi sang nhóm 2 (luân phiên, không để 1 tài
       khoản join liên tục).
     - "Chia đều": mỗi nhóm chỉ 1 tài khoản join, chia lần lượt.
  5. Tối đa join / tài khoản / ngày (mặc định 20, 0 = không giới hạn).
  6. (Tuỳ chọn) "Tự động thêm nhóm đã join vào danh sách quản lý" + Tag.
  7. Bấm ▶ Bắt đầu. Tiến độ + nhật ký hiện trực tiếp ngay trong khung;
     có ⏸ Tạm dừng / ⏯ Tiếp tục / ⏹ Dừng.
  Kết quả từng lượt:
     Thành công / Đã tham gia sẵn (bỏ qua ngay, không chờ lâu) /
     Đã gửi yêu cầu, chờ admin duyệt / Link lỗi (hết hạn, riêng tư,
     không tồn tại) / Lỗi.
  FloodWait (Telegram bắt chờ): tài khoản đó được tạm gác đúng số giây
  Telegram yêu cầu (có cảnh báo), các tài khoản khác vẫn chạy tiếp, lượt
  dở được làm lại sau. Tài khoản bị PeerFlood / đóng băng / phiên chết
  thì bị bỏ khỏi hàng đợi. Join quá nhiều nhóm mỗi ngày rất dễ bị
  Telegram giới hạn hoặc khoá tài khoản - nên để giới hạn thấp.


==================================================================
BƯỚC 9. PHÂN TÍCH NHÓM - AI SOẠN CÂU TRẢ LỜI
==================================================================
Lưu ý: phần mềm KHÔNG trả lời tin nhắn do CHÍNH tài khoản phụ trách
gửi. Khi test, hãy nhắn câu hỏi bằng MỘT TÀI KHOẢN KHÁC.

1. Trong nhóm, có khách nhắn câu hỏi, VD:
   "Mình nạp tiền 2 lần mà tài khoản chưa được cộng, làm sao ạ?"
2. Tab 👥 Nhóm -> bấm "▶ Phân tích" ở dòng nhóm đó.
   Nút đổi thành "⏳ Đang phân tích..." (thường vài giây).
3. Khi xong, thông báo hiện ở GIỮA PHÍA TRÊN màn hình:
   - "AI đã soạn bản nháp #..." kèm đoạn trả lời và nút
     "📝 Mở Duyệt tin" -> bấm để sang duyệt.
   - "AI bỏ qua, không cần trả lời" -> tin nhắn chỉ là chat phiếm,
     spam, hoặc không cần hỗ trợ. Đây là hành vi ĐÚNG.
   - "đang có bản nháp chờ duyệt/gửi" -> nhóm còn 1 bản nháp chưa
     xử lý; hãy duyệt hoặc bỏ qua bản nháp đó rồi phân tích lại.
   - "không có tin nhắn mới" -> chưa có gì mới kể từ lần trước.

CHECKLIST TEST AI NHANH (làm theo đúng thứ tự, khoảng 5 phút):
  a) Tạo 1 nhóm test riêng 2 người: tài khoản A (đăng nhập trong
     phần mềm) + tài khoản B (Telegram trên điện thoại của bạn).
     ĐỪNG test trong nhóm của người khác (dễ bị ban).
  b) Tab 👥 Nhóm -> "📥 Lấy nhóm từ tài khoản" (chọn A) -> tick nhóm
     test -> Thêm. Cột "Bật" phải được tick.
  c) Tab 👤 Tài khoản -> tick "🤖 AI tự động" ở tài khoản A.
  d) Tab ⚙️ Cài đặt -> ô "System Prompt" ghi shop bán gì, bảng giá,
     cách chốt đơn -> bấm Lưu (cuối trang). VD:
       Bạn là nhân viên shop bán tài khoản AI. Trả lời ngắn gọn,
       thân thiện, xưng "shop". Bảng giá:
       - ChatGPT Plus 1 tháng: 120k, bảo hành full
       - Gemini Pro 6 tháng: 250k
       Khách muốn mua thì mời nhắn riêng cho shop để chốt đơn.
     (Không có bảng giá, AI chỉ trả lời chung chung.)
     MỖI TÀI KHOẢN 1 KỊCH BẢN RIÊNG: tab 👤 Tài khoản -> cột 🤖 -> nút
     "📝 Kịch bản chung" -> viết kịch bản cho tài khoản đó -> 💾 Lưu
     (nút đổi thành "📝 Kịch bản riêng"). AI dùng kịch bản này cho TẤT
     CẢ các nhóm của tài khoản. Để trống = dùng System Prompt chung.
     Thứ tự ưu tiên: kịch bản riêng của NHÓM (nút AI ở tab Nhóm) >
     kịch bản riêng của TÀI KHOẢN > System Prompt chung.
  e) Dùng tài khoản B nhắn vào nhóm test: "Shop còn acc ChatGPT Plus
     không, giá bao nhiêu ạ?"
  f) Tab 👥 Nhóm -> "▶ Phân tích" -> chờ thông báo "AI đã soạn bản
     nháp" -> "📝 Mở Duyệt tin" -> sửa nếu cần -> "✅ Duyệt gửi".
  g) Mở Telegram: tài khoản A đã trả lời đúng tin của B. XONG.

  Muốn phần mềm TỰ quét không cần bấm tay: bật "Worker phân tích" ở
  thanh trên cùng. Lưu ý ô "Tối thiểu tin mới để phân tích" (Cài đặt,
  mặc định 5): nhóm phải có đủ chừng đó tin mới thì worker mới phân
  tích. Khi test nhóm 2 người, tạm đặt 1 và chu kỳ 5-10 phút; dùng thật
  thì trả lại 5 và 30-60 phút cho đỡ tốn lượt Gemini (gói miễn phí
  khoảng 20 lượt/ngày).
  KHÔNG tick cột "Tự động" ở tab Nhóm khi chưa test kỹ: tick + bật
  "Tự động gửi (nhóm nội bộ)" = AI gửi thẳng, không qua duyệt.

AI tự trả lời bằng ĐÚNG NGÔN NGỮ của nhóm (nhóm tiếng Anh -> trả lời
tiếng Anh, nhóm tiếng Việt -> tiếng Việt...).


==================================================================
BƯỚC 10. DUYỆT VÀ GỬI CÂU TRẢ LỜI
==================================================================
1. Tab 📝 Duyệt tin: mỗi thẻ là 1 bản nháp, gồm nhóm, tin gốc của
   khách, và câu trả lời AI soạn.
2. Bạn có thể SỬA nội dung trong ô trả lời, hoặc chọn
   "💬 Chèn mẫu trả lời..." để chèn câu mẫu có sẵn.
3. Bấm "✅ Duyệt gửi" để gửi, hoặc "❌ Bỏ qua" nếu không muốn gửi.
4. Phần mềm gửi bằng tài khoản phụ trách, trả lời TRÍCH DẪN đúng
   tin nhắn của khách, có hiệu ứng "đang nhập..." như người thật.
   Trạng thái đổi: Đã duyệt -> Đang gửi -> Đã gửi.

Ô lọc ở đầu tab: xem các bản nháp Chờ duyệt / Đã gửi / Bỏ qua / Lỗi
/ Hết hạn / Tất cả.
Bản nháp chờ quá lâu (mặc định 6 giờ) sẽ tự chuyển "Hết hạn".

LƯU Ý GIỜ HOẠT ĐỘNG: nếu đã bật "Chỉ gửi/phân tích trong khung giờ"
(mặc định 8h-22h), bản nháp duyệt NGOÀI khung giờ sẽ CHỜ tới giờ mở
cửa mới gửi. Muốn gửi ngay khi test: tạm bỏ tick ô đó trong Cài đặt.


==================================================================
BƯỚC 11. CHẠY TỰ ĐỘNG HẰNG NGÀY
==================================================================
AI CHỈ TỰ CHẠY CHO TÀI KHOẢN BẠN BẬT (mặc định TẮT ở mọi tài khoản):
  1. Tab 👤 Tài khoản -> cột "AI tự động": tick 🤖 ở tài khoản muốn AI
     tự đọc nhóm và soạn trả lời. Nhiều tài khoản: tick chọn rồi bấm
     "🤖 Bật AI tự phân tích" / "🤖 Tắt AI tự phân tích".
  2. Bật công tắc "Worker phân tích" ở GÓC TRÊN BÊN PHẢI (công tắc
     tổng - tắt ô này là AI ngừng tự chạy ở mọi tài khoản).
Phần mềm sẽ tự quét các nhóm của tài khoản đã bật AI theo chu kỳ (mặc
định 30-60 phút/lần, ngẫu nhiên cho tự nhiên), AI soạn bản nháp, bạn
chỉ việc vào tab 📝 Duyệt tin để duyệt.
Nút "▶ Phân tích" ở từng nhóm vẫn chạy được bất cứ lúc nào (bấm tay).

GEMINI HẾT LƯỢT (lỗi 429 RESOURCE_EXHAUSTED):
  Gói miễn phí của Gemini giới hạn số lượt mỗi ngày (VD 20 lượt/ngày
  với gemini-3.6-flash). Khi hết lượt, phần mềm tự TẠM DỪNG AI tới lúc
  Google cho dùng lại (thường là sang ngày mới), chỉ báo 1 dòng vàng
  "Gemini đã hết lượt miễn phí..." thay vì báo đỏ liên tục.
  Cách khắc phục:
    - Chỉ bật AI cho ít tài khoản / ít nhóm cần thiết.
    - Tăng chu kỳ quét ở tab Cài đặt để tốn ít lượt hơn.
    - Hoặc bật thanh toán (gói trả phí) cho API key ở Google AI Studio.
    - Đổi sang API key khác ở tab Cài đặt -> AI chạy lại ngay.

Công tắc "Tự động gửi (nhóm nội bộ)": cho phép gửi KHÔNG CẦN DUYỆT,
chỉ áp dụng cho nhóm đã tick "Tự động (nội bộ)". Chỉ nên dùng cho nhóm
nội bộ của bạn, KHÔNG dùng cho nhóm khách hàng.

Khi không dùng máy, có thể để phần mềm chạy (cửa sổ đen mở) để worker
làm việc liên tục.


==================================================================
BƯỚC 12. LỊCH GỬI - TỰ GỬI MẪU TIN SOẠN SẴN 24/24
==================================================================
Dùng khi bạn muốn phần mềm tự đăng một nội dung có sẵn (thông báo,
khuyến mãi, nhắc lịch...) vào các nhóm theo chu kỳ, cả ngày lẫn đêm.
Phần này KHÔNG dùng AI và KHÔNG cần duyệt.

!!! CHỈ dùng cho nhóm của bạn hoặc nhóm mà admin cho phép đăng bài.
    Gửi lặp lại vào nhóm của người khác sẽ bị báo spam, bị kick và
    tài khoản rất dễ bị Telegram khoá.

Cách tạo:
  1. Mở tab 📢 Lịch gửi -> bấm "＋ Tạo lịch gửi".
  2. ① Tên lịch: đặt tên dễ nhớ, VD "Thông báo khuyến mãi".
  3. ② Tài khoản gửi:
       - Chọn 1 tài khoản cụ thể (👤) = lịch này CHỈ gửi bằng tài khoản
         đó. Danh sách nhóm bên dưới tự lọc, chỉ còn các nhóm tài khoản
         đó đang tham gia.
         Nhiều tài khoản cùng ở 1 nhóm vẫn chạy được: mỗi tài khoản tạo
         1 lịch với kịch bản riêng, tin gửi đúng bằng tài khoản của lịch.
         VD: 12 nhóm, 10 tài khoản cùng tham gia cả 12 nhóm -> tạo 10
         lịch, mỗi lịch chọn 1 tài khoản + tick cả 12 nhóm + 1 kịch bản.
         Phần mềm tự đọc tài khoản nào đang ở nhóm nào (khi mở phần mềm
         và mỗi 6 tiếng). Tài khoản mới vào nhóm mà chưa thấy nhóm trong
         danh sách: bấm nút 🔄 cạnh ô "Tài khoản gửi" để đọc lại ngay.
       - "👥 Tất cả tài khoản" = mỗi nhóm gửi bằng tài khoản phụ trách
         của nhóm đó (chọn ở tab Nhóm).
     Muốn mỗi tài khoản chạy nội dung riêng: tạo mỗi tài khoản 1 lịch.
  4. ③ Tick các nhóm muốn gửi. Có ô "Tìm nhóm..." và nút Chọn tất cả /
     Bỏ chọn. Nhóm ghi "(không gửi được)" là tài khoản đang bị cấm chat
     ở đó.
  5. ④ Mẫu tin nhắn: gõ nội dung cần gửi. Muốn có nhiều mẫu thì ngăn
     cách bằng một dòng chỉ có 3 dấu gạch: ---
     Ví dụ:
         Chào cả nhà, hôm nay shop giảm 20% ...
         ---
         Ưu đãi cuối tuần: mua 2 tặng 1 ...
     Mỗi lần gửi phần mềm chọn ngẫu nhiên 1 mẫu, không lặp lại đúng
     mẫu vừa gửi ở nhóm đó.
     Mẹo: viết {Chào|Xin chào|Hello} cả nhà -> mỗi lần phần mềm tự
     chọn ngẫu nhiên 1 từ trong ngoặc, tin nhắn đỡ bị trùng lặp.
     Tin gửi dạng VĂN BẢN THUẦN giống gõ tay: #hashtag, @username, link
     giữ nguyên 100% (không bị biến dạng bởi định dạng **, __), link
     không bung khung xem trước. Trước khi gửi, tài khoản hiện "đang
     nhập..." 3-8 giây (đúng trong chủ đề) như người thật.
     NHÓM CÓ CHỦ ĐỀ: cạnh tên nhóm ở ③ có ô chọn chủ đề. Để "📌 Theo
     nhóm" = dùng chủ đề đã chọn ở tab Nhóm; hoặc chọn chủ đề khác RIÊNG
     cho lịch này (VD lịch A đăng "Chợ Mới", lịch B đăng "Chợ đồ cũ").
     Chủ đề 🔒 đang khoá không chọn được.
  6. ⑤ Thời gian gửi (phần mềm gửi theo VÒNG):
       - "Nghỉ giữa 2 nhóm (giây)": gửi xong 1 nhóm thì chờ một khoảng
         ngẫu nhiên trong ô này rồi mới gửi nhóm tiếp theo.
         Mặc định 60 - 120 giây. Tối thiểu 15 giây.
       - "Gửi xong 1 vòng thì nghỉ (phút) rồi gửi lại": gửi hết các nhóm
         trong danh sách = xong 1 vòng; nghỉ một khoảng ngẫu nhiên trong
         ô này rồi bắt đầu vòng mới. Mặc định 120 - 180 phút. Tối thiểu
         10 phút.
     Ví dụ 10 nhóm, nghỉ 60-120 giây giữa các nhóm, nghỉ 120 phút giữa
     các vòng: mất khoảng 15 phút để gửi hết 10 nhóm, nghỉ 2 tiếng, rồi
     gửi lại từ nhóm đầu.
     Nhóm bị lỗi / không gửi được / đã đủ tin hôm nay sẽ được bỏ qua
     trong vòng đó, không làm kẹt cả vòng.
  7. ⚙️ Tuỳ chọn nâng cao (đang thu gọn, mặc định đã an toàn, thường
     KHÔNG cần mở). Trong đó có "🤖 AI viết lại câu chữ mỗi lần gửi":
     AI đổi cách diễn đạt mỗi tin (giữ nguyên link, @username, #hashtag,
     giá) để nhiều tài khoản không gửi giống hệt nhau. Mỗi tin tốn 1
     lượt Gemini; AI lỗi / hết lượt thì tự gửi mẫu gốc.
       - Tối đa tin/nhóm/ngày: đủ số này thì nhóm đó nghỉ tới ngày mai.
         0 = không giới hạn (không khuyến khích).
       - "Chỉ gửi trong Giờ hoạt động": tick = chỉ gửi trong khung giờ
         đặt ở tab Cài đặt. BỎ TICK = gửi 24/24.
  8. Tick "Bật ngay" -> bấm 💾 Lưu.

Ô lọc tài khoản cạnh nút ↻ ở đầu tab: chọn 1 tài khoản để chỉ xem các
lịch của tài khoản đó (tiện khi chạy 30 tài khoản). Bảng của mỗi lịch
có cột "Tài khoản gửi" cho biết nhóm nào gửi bằng tài khoản nào.
Nếu tài khoản của lịch đã rời nhóm, nhóm đó được bỏ qua trong vòng
(trạng thái ghi rõ lý do).
Lịch mới bắt đầu gửi sau khoảng 30 giây. Nút "⚡ Gửi ngay 1 lượt" =
gửi ngay nhóm kế tiếp của vòng, không chờ.

Theo dõi: mỗi lịch hiện dòng "🔄 Vòng N: x/y nhóm" kèm giờ gửi nhóm
kế tiếp (hoặc giờ bắt đầu vòng mới). Bảng các nhóm có số tin đã gửi
hôm nay, cột "Vòng này" (✔ xong / ⏳ chờ) và trạng thái (Đã gửi lúc..., Giãn cách tài khoản: chờ...,
Đã đủ X tin hôm nay...). Mọi lần gửi đều ghi vào tab 📜 Nhật ký.

Các nút:
  Ô tick cạnh tên lịch - bật / tạm dừng lịch
  ⚡ Gửi ngay 1 lượt   - cho tất cả nhóm của lịch gửi luôn (vẫn giãn
                         cách giữa các tin, vẫn tính giới hạn/ngày)
  ✏️ Sửa / Xoá         - chỉnh sửa hoặc xoá lịch
  🧪 Test gửi (cuối mỗi dòng nhóm) - gửi NGAY 1 tin THẬT của lịch vào
                         đúng nhóm/chủ đề đó, hiện kết quả: gửi OK
                         (message_id) hoặc mã lỗi Telegram + cách sửa +
                         lỗi gốc của Telethon. Dùng để thử từng chủ đề
                         trước khi bật lịch. Không tính vào vòng gửi.
  Dưới tên mỗi nhóm trong bảng có dòng "📌 <chủ đề>" = chủ đề sẽ đăng
  (🔒 đỏ = chủ đề đang khoá, cần chọn chủ đề khác).

An toàn: Lịch gửi dùng chung các lớp bảo vệ với phần trả lời AI:
  - Giãn cách giữa 2 tin của cùng tài khoản (mục "Giãn cách giữa 2 tin
    của 1 TK" ở tab Cài đặt).
  - Tôn trọng Slow Mode của nhóm.
  - Giới hạn tổng tin lịch gửi/ngày cho mỗi tài khoản: mục "Lịch gửi:
    tối đa tin/ngày mỗi TK" ở tab Cài đặt (mặc định 40).
  - Telegram báo FloodWait / spam / bị cấm -> tự tạm dừng tài khoản
    hoặc nhóm đó, giống phần trả lời AI.

KHI THẤY BÁO "SPAM" / "BỊ CHẶN" - LỖI DO TOOL HAY DO TELEGRAM?
  Phần mềm KHÔNG lọc nội dung: không chặn #hashtag, @bot, link hay từ
  khoá nào; không hỏi @SpamBot, không tải chủ đề trước khi gửi. Tin
  được gửi nguyên văn dạng chữ thuần (như gõ trên app).
  Mỗi lần gửi đều ghi TỪNG BƯỚC vào tab Nhật ký:
    1. kết nối tài khoản -> 2. lấy nhóm -> 3. đang nhập... -> 4. send_message
  Đọc dòng nhật ký để biết nguồn lỗi:
  - "TOOL TỰ CHẶN — CHƯA gửi gì lên Telegram: ..." = phần mềm tự bỏ qua
    vì tài khoản/nhóm đang bị tạm dừng từ lỗi TRƯỚC ĐÓ (VD @SpamBot báo
    LIMITED, từng bị CHAT_WRITE_FORBIDDEN...). Lý do ghi ngay sau dấu ":".
    Cách gỡ: bấm "Mở lại" tài khoản/nhóm, hoặc bấm 🧪 Test gửi - nút
    này vẫn gửi thử dù đang bị tạm dừng, gửi được thì tự gỡ chặn nhóm.
  - "Lỗi gốc: XxxError [MÃ_LỖI] — Telegram API trả về: ..." = Telegram
    từ chối thật ở bước được đánh dấu ✗ (VD CHAT_WRITE_FORBIDDEN,
    USER_BANNED_IN_CHANNEL, SLOWMODE_WAIT, TOPIC_CLOSED, PEER_FLOOD).
  Cửa sổ kết quả của 🧪 Test gửi cũng hiện "Nguồn lỗi" + các bước này.
  "Telegram không trả về tin vừa đăng" (NO_MESSAGE_RETURNED) = Telegram
  nhận lệnh gửi nhưng tin không còn/không hiện: thường do bot chống spam
  hoặc admin nhóm xoá ngay, hoặc tài khoản đang bị Telegram hạn chế. Mở
  nhóm kiểm tra; nếu tin không có thì tài khoản/nội dung đang bị nhóm
  chặn. Lượt này vẫn được tính là đã gửi để không gửi lặp liên tục.
  Tài khoản bị Telegram ĐÓNG BĂNG (FROZEN_METHOD_INVALID) hoặc KHOÁ
  (USER_DEACTIVATED_BAN): phần mềm dừng ngay tài khoản đó, mọi lịch gửi
  bỏ qua tài khoản này, nhãn @SpamBot hiện FROZEN (đỏ đậm) và gửi cảnh
  báo qua bot admin. Phần mềm KHÔNG gỡ khoá được - nhắn @SpamBot trên
  tài khoản đó để xem lý do / kháng nghị; khi đã được gỡ thì bấm
  "Mở lại" tài khoản ở tab Tài khoản.
  Lưu ý: tin gửi thành công (có message_id) mà sau đó biến mất = bị bot
  quản trị của nhóm xoá (thường do luật nhóm về hashtag/quảng cáo trong
  chủ đề đó), không phải lỗi gửi.


==================================================================
BƯỚC 13. TỰ TRẢ LỜI TIN NHẮN RIÊNG (NGƯỜI LẠ NHẮN TỚI)
==================================================================
Khi có người nhắn riêng (inbox) cho tài khoản Telegram của bạn, phần
mềm tự trả lời bằng mẫu tin bạn soạn sẵn. Hữu ích khi khách thấy tài
khoản trong nhóm rồi nhắn riêng để hỏi.

Cách bật:
  1. Mở tab 💬 Tin nhắn riêng.
  2. Ô "Mẫu tin trả lời chung": soạn nội dung. Có thể dùng:
       {name}       -> tên người nhắn
       {username}   -> @username của người nhắn
       {Chào|Hi}    -> chọn ngẫu nhiên 1 từ
     Nhiều mẫu: ngăn cách bằng một dòng chỉ có ---
     Ví dụ:  Chào {name}, cảm ơn bạn đã nhắn tin! Bạn cần tư vấn
             sản phẩm nào ạ?
  3. Chỉnh các ô nếu cần (để mặc định là ổn):
       Mỗi người chỉ trả lời 1 lần trong (giờ) ... mặc định 24
       Bỏ qua tin cũ hơn (giờ) ...................... mặc định 12
       Tối đa tin tự trả lời/ngày mỗi TK ............. mặc định 50
       Kiểm tra hộp thư mỗi (giây) ................... mặc định 120
       Chỉ trả lời người lạ (chưa có trong danh bạ) .. nên tick
       Đánh dấu đã đọc trước khi trả lời ............. tuỳ bạn
       Chỉ trả lời trong Giờ hoạt động ............... bỏ tick = 24/24
  4. Tick "Bật" ở góc trên khung -> bấm "💾 Lưu cài đặt tin nhắn riêng".
  5. Tab 👤 Tài khoản: cột "DM hôm nay" có ô tick ở mỗi tài khoản (mặc
     định đều tick). Bỏ tick tài khoản nào KHÔNG muốn tự trả lời.

Kịch bản riêng cho từng tài khoản (để nhiều tài khoản không gửi tin
giống hệt nhau):
  - Khung "👤 Kịch bản riêng từng tài khoản" ở bên phải tab 💬 Tin nhắn
    riêng liệt kê mọi tài khoản. Có ô "Tìm tài khoản..." để tìm nhanh.
  - Bấm "✏️ Soạn" ở tài khoản muốn đổi -> gõ kịch bản riêng -> 💾 Lưu.
    Cách viết giống hệt mẫu chung ({name}, ---, {a|b}, khối [en]...).
    Nút "📋 Chép mẫu chung vào để sửa" giúp lấy mẫu chung ra sửa nhanh.
  - Tài khoản có kịch bản riêng hiện nhãn "Riêng"; tài khoản để trống
    hiện "Dùng mẫu chung" và sẽ trả lời bằng ô "Mẫu tin trả lời chung"
    bên trái. Muốn bỏ kịch bản riêng: bấm "Dùng mẫu chung" -> Lưu.

Khách nước ngoài - trả lời đúng ngôn ngữ người nhắn (2 cách, dùng
được cùng lúc):
  Cách 1 - Soạn sẵn mẫu cho từng thứ tiếng:
     Tick "Chọn mẫu theo ngôn ngữ người nhắn". Trong ô mẫu, thêm một
     dòng [mã tiếng] phía trên mẫu của tiếng đó. Phần trên cùng (trước
     dòng [..] đầu tiên) là mẫu mặc định. Ví dụ:
         Chào {name}, cảm ơn bạn đã nhắn tin!
         [en]
         Hi {name}, thanks for your message!
         [zh]
         {name} 您好，感谢您的留言！
         [ru]
         Здравствуйте, {name}! Спасибо за сообщение!
     Mã thường dùng: vi en zh ja ko ru uk th id ms pt es fr de it tr ar
     km lo my hi. Mỗi khối vẫn có thể có nhiều mẫu ngăn bằng ---.
     Phần mềm tự nhận ra tiếng của người nhắn (theo chữ viết và từ
     thông dụng) rồi chọn đúng khối.
  Cách 2 - Để AI dịch:
     Tick "Dùng AI (Gemini) dịch mẫu mặc định khi chưa có mẫu đúng ngôn
     ngữ". Khi người nhắn dùng tiếng chưa có khối riêng, Gemini dịch mẫu
     mặc định sang tiếng đó rồi mới gửi (giữ nguyên tên, link, emoji).
     Cần Gemini API Key ở tab Cài đặt. Nếu AI lỗi -> gửi mẫu mặc định.
  Cột "Ngôn ngữ" trong bảng "Đã tự trả lời gần đây" cho biết đã nhận ra
  tiếng gì và đã dùng mẫu đúng tiếng / AI dịch / mẫu mặc định.
  Lưu ý: 📢 Lịch gửi KHÔNG tự dịch - với nhóm nước ngoài hãy tạo lịch
  riêng và soạn mẫu bằng tiếng của nhóm đó. Còn phần AI trả lời trong
  nhóm (Bước 9) thì AI đã tự trả lời theo ngôn ngữ của nhóm.

Cách hoạt động:
  - Phần mềm kiểm tra hộp thư của từng tài khoản mỗi ~2 phút, tìm cuộc
    trò chuyện riêng có tin CHƯA ĐỌC mà tin cuối là của người kia.
  - Không trả lời: bot, tin hệ thống Telegram, người trong danh bạ (nếu
    tick "chỉ người lạ"), tin quá cũ, người đã được trả lời trong
    khoảng thời gian chờ.
  - Người nhắn đã chặn tài khoản / không cho nhắn tin -> ghi lỗi, không
    thử lại liên tục.
  - Bảng "Đã tự trả lời gần đây" bên phải: xem ai nhắn gì và đã trả lời
    gì. Mọi lần trả lời cũng ghi vào tab 📜 Nhật ký (DM_REPLY).
  - Telegram báo giới hạn (FloodWait/PeerFlood) -> tự tạm dừng tài
    khoản đó như các chức năng khác.

Lưu ý: phần mềm phải đang chạy (cửa sổ đen mở) thì mới tự trả lời được.

==================================================================
PHẦN A. GIẢI THÍCH CÁC MỤC TRONG TAB CÀI ĐẶT
==================================================================
Sau khi sửa bất kỳ mục nào: kéo xuống cuối -> "💾 Lưu cài đặt".

🔑 Kết nối
   Gemini API Key, Model, Telegram API ID/Hash (Bước 4, 5).
   Bot quản trị (tuỳ chọn): nhận thông báo & duyệt tin qua Telegram.

⏱ Chu kỳ & giới hạn (giá trị mặc định đã an toàn, không cần đổi)
   Chu kỳ kiểm tra tối thiểu/tối đa : bao lâu quét nhóm 1 lần (phút)
   Số tin đọc ngữ cảnh              : AI đọc bao nhiêu tin gần nhất
   Tối thiểu tin mới để phân tích   : worker chỉ phân tích khi đủ số tin
                                      mới (nút ▶ Phân tích thì bỏ qua)
   Giới hạn tin/ngày mỗi tài khoản  : mặc định 20
   Giới hạn tin/ngày mỗi nhóm       : mặc định 5
   Giãn cách giữa 2 tin, Typing...  : giúp gửi tự nhiên như người thật

🕐 Giờ hoạt động
   Chỉ gửi/phân tích trong khung giờ (VD 8 -> 22).

👍 Đánh dấu đã xử lý / 🔥 Reaction tương tác tự động
   Thả biểu tượng cảm xúc (👍 ❤️ 🔥 👏) lên tin của khách.

🛡 Tự ngắt khi bị giới hạn (Circuit Breaker)
   Khi Telegram bắt chờ (FloodWait) nhiều lần hoặc @SpamBot báo hạn
   chế, tài khoản tự TẠM DỪNG vài giờ để tránh bị khoá, hết giờ tự chạy lại.

🔄 Đồng bộ quyền nhóm & kết nối lại
   Tự phát hiện nhóm bật Slow Mode / khoá chat / cấm link; tự kết nối
   lại khi rớt mạng.

🧹 Dọn dẹp dữ liệu cũ: tự xoá bản nháp và nhật ký quá cũ.

System Prompt (vai trò, giọng văn)
   Mô tả cho AI biết nó là ai, nói chuyện thế nào, sản phẩm của bạn
   là gì. Viết càng rõ, AI trả lời càng đúng. VD:
   "Bạn là nhân viên CSKH của shop ABC, chuyên bán phần mềm XYZ.
    Trả lời ngắn gọn, thân thiện, xưng 'mình', gọi khách là 'bạn'.
    Chính sách hoàn tiền: trong 7 ngày..."

🔗 Link tài liệu/Website mặc định
   AI chỉ chèn link này ở cuối câu trả lời trong nhóm CHO PHÉP gửi link.

Whitelist / Blacklist chủ đề, Chặn người dùng
   Chủ đề cần hỗ trợ / chủ đề bỏ qua / người dùng không trả lời.

🔑 Bản quyền: xem hạn License, gỡ key để nhập key khác.
🔒 Bảo mật Dashboard: đặt mật khẩu mở trang quản lý (nên đặt).
💾 Sao lưu & phục hồi, 📊 Báo cáo cuối ngày: xem Phần B.


==================================================================
PHẦN B. SAO LƯU, PHỤC HỒI, CHUYỂN SANG MÁY KHÁC
==================================================================
Sao lưu tự động: mặc định mỗi 24 giờ, giữ 5 bản gần nhất trong thư
mục backups\ (tên dạng backup_YYYYMMDD_HHMM.zip). Mỗi bản gồm dữ liệu
+ các file session + ảnh đã tải lên.

Sao lưu ngay: tab ⚙️ Cài đặt -> "💾 Sao lưu ngay" hoặc
"⬇ Tải bản sao lưu" để tải về máy.

Phục hồi: "⬆ Phục hồi từ zip" -> chọn file backup.
   CẢNH BÁO: dữ liệu hiện tại sẽ bị GHI ĐÈ. Sau khi phục hồi, vào tab
   Tài khoản bấm "Check Live/Die".

Chuyển sang máy khác:
1. Tắt phần mềm (đóng cửa sổ màu đen).
2. Copy NGUYÊN thư mục (TeleCRM-Copilot.exe + data\ + sessions\ +
   backups\) sang máy mới, mở file .exe như bình thường.
3. Nếu License khoá theo máy: xin nhà cung cấp key mới cho máy đó.


==================================================================
PHẦN C. LỖI THƯỜNG GẶP VÀ CÁCH XỬ LÝ
==================================================================
"Thiếu API ID / API Hash"
   -> Chưa làm Bước 5, hoặc chưa bấm "💾 Lưu cài đặt" sau khi điền.

"Số điện thoại không hợp lệ"
   -> Kiểm tra mã quốc gia đã chọn đúng chưa và dòng xem trước
      "→ +84..." có đúng số không.

"Mã OTP không đúng" / "đã hết hạn"
   -> Mã nằm trong ứng dụng Telegram; nhập nhanh, nếu hết hạn bấm
      Đóng rồi đăng nhập lại để nhận mã mới.

Thử Gemini báo lỗi 404 / model không khả dụng
   -> Tab Cài đặt, ô "Model" điền:  gemini-3.5-flash  -> Lưu -> thử lại.
Thử Gemini báo lỗi 400 / 403 / API key
   -> Key sai hoặc bị thu hồi: tạo key mới (Bước 4).
Lỗi 429 (quá giới hạn)
   -> Gói Gemini miễn phí bị giới hạn số lượt; đợi vài phút hoặc nâng gói.

Bấm Phân tích mà không có bản nháp
   -> Đọc thông báo kết quả (Bước 9). Thường do: AI thấy không cần trả
      lời, nhóm đang có bản nháp chờ, hoặc câu hỏi do chính tài khoản
      phụ trách gửi.

Đã duyệt nhưng tin không gửi
   -> Ngoài giờ hoạt động (xem lưu ý ở Bước 10), hoặc tài khoản/nhóm đã
      chạm giới hạn tin/ngày, hoặc nhóm khoá chat. Xem tab 📜 Nhật ký.

Nhóm báo "✖" đỏ
   -> Tài khoản chưa vào nhóm (tick "Tham gia nhóm"), link mời hết hạn,
      nhóm khoá chat, hoặc admin hạn chế tài khoản.

Tài khoản chuyển "PAUSED" (tạm dừng)
   -> Telegram đang giới hạn tài khoản; phần mềm tự dừng để bảo vệ và
      tự chạy lại khi hết thời gian. Không cần làm gì.

Trình duyệt báo "Internal Server Error" hoặc không vào được trang
   -> Tắt phần mềm (đóng cửa sổ đen), mở lại file .exe.

Cổng 8000 bị phần mềm khác chiếm
   -> Liên hệ nhà cung cấp để được hướng dẫn đổi cổng.

Bị khoá màn hình License dù đã kích hoạt
   -> Key hết hạn, hoặc đã chuyển máy (key khoá theo máy). Liên hệ
      nhà cung cấp.


==================================================================
PHẦN D. LỜI KHUYÊN ĐỂ TÀI KHOẢN AN TOÀN
==================================================================
- Mỗi tài khoản dùng 1 proxy riêng, ổn định, cùng khu vực với số điện thoại.
- Tài khoản mới: dùng tay vài ngày (nhắn tin, vào nhóm) trước khi
  cho phần mềm trả lời. Đặt tên, ảnh đại diện, bio như người thật.
- Giữ giới hạn tin/ngày ở mức thấp (mặc định là an toàn), bật giờ
  hoạt động, không tăng tốc độ quét quá nhanh.
- Luôn DUYỆT TAY câu trả lời trong nhóm khách hàng; không spam,
  không gửi quảng cáo hàng loạt.
- Thường xuyên bấm "Check @SpamBot". Nếu báo hạn chế: tạm ngưng dùng
  tài khoản đó vài ngày.
- Không chia sẻ thư mục sessions\, api_hash, License Key cho người khác.
- Đặt mật khẩu Dashboard (tab Cài đặt -> 🔒 Bảo mật Dashboard).

Mọi vấn đề khác vui lòng liên hệ nhà cung cấp phần mềm.
