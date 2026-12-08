# Telegram Multi-Account CRM & AI Support Copilot

Hệ thống quản lý tập trung nhiều tài khoản CSKH trên Telegram: theo dõi nhóm, AI (Gemini) phân tích ngữ cảnh
và soạn gợi ý trả lời, nhân viên duyệt trước khi gửi, Circuit Breaker tự ngắt khi gặp giới hạn.

## Cài đặt & chạy

**Cách nhanh nhất (Windows):** double-click **`start.bat`**. Lần đầu nó tự tạo môi trường ảo,
cài thư viện, mở trình duyệt; nếu server đã chạy thì chỉ mở lại trình duyệt (không mở trùng).

Hoặc chạy thủ công:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py
```

Mở <http://127.0.0.1:8000> (đổi cổng bằng biến môi trường `CRM_PORT`). Server chỉ lắng nghe localhost.

### Bảo mật Dashboard (khuyến nghị)

Mặc định Dashboard **chạy chế độ mở** (không hỏi mật khẩu) để tiện dùng trên localhost.
Vào tab **⚙️ Cài đặt → 🔒 Bảo mật Dashboard** để đặt mật khẩu. Khi đã đặt, mọi truy cập đều
phải đăng nhập (mật khẩu băm PBKDF2, phiên ký bằng HMAC, hết hạn sau `SESSION_HOURS` giờ).
Bắt buộc đặt mật khẩu nếu mở tool ra ngoài localhost.

### Tính năng tiện ích khác

- **Biểu đồ & CSV**: tab Tổng quan có biểu đồ tin gửi/phân tích 14 ngày và top nhóm hôm nay;
  tab Nhật ký có nút **⬇ Xuất CSV**.
- **Mẫu trả lời nhanh**: tab Duyệt tin → **💬 Mẫu trả lời** để tạo/sửa mẫu; khi duyệt có thể chèn
  mẫu vào bản nháp.
- **Cấu hình AI riêng theo nhóm**: tab Nhóm → nút **🧠 AI** để đặt System Prompt / Whitelist /
  Blacklist riêng cho từng nhóm (bỏ trống = dùng cấu hình chung).
- **Sao lưu & phục hồi**: tab Cài đặt → tải về 1 file zip gồm DB + toàn bộ `.session`, và phục hồi
  lại khi cần (phục hồi sẽ ghi đè dữ liệu hiện tại).
- **Giờ hoạt động**: chỉ gửi/phân tích trong khung giờ đặt sẵn (hỗ trợ khung qua đêm, VD 22→6).
- **Tự kiểm tra sức khỏe tài khoản**: đặt `HEALTH_CHECK_MINUTES` > 0 để worker định kỳ tự Check
  Live/Die, kết nối lại tài khoản rớt và cảnh báo qua Bot khi có tài khoản Die.
- **Chặn người dùng + thao tác hàng loạt**: bỏ qua tin của user trong danh sách chặn; nút
  **Duyệt tất cả / Bỏ qua tất cả** ở tab Duyệt tin.

Thư mục dữ liệu có thể đổi qua biến môi trường `CRM_DATA_DIR` và `CRM_SESSIONS_DIR`.

## Thiết lập lần đầu (tab ⚙️ Cài đặt)

1. **Telegram API ID / API Hash**: lấy tại <https://my.telegram.org> → API development tools.
2. **Gemini API Key**: lấy tại Google AI Studio. Model mặc định `gemini-3.5-flash`.
3. **ADMIN_BOT_TOKEN / ADMIN_CHAT_ID** (tuỳ chọn): tạo bot qua @BotFather, nhắn `/start` cho bot, lấy chat id
   của bạn (VD qua @userinfobot). Bấm "Thử Bot quản trị" để kiểm tra. Bot sẽ nhận cảnh báo Circuit Breaker và
   bản nháp kèm nút **Duyệt gửi / Bỏ qua**.
4. Nhập System Prompt, Whitelist (chủ đề cần hỗ trợ), Blacklist (chủ đề bỏ qua) → **Lưu**.

## Quy trình sử dụng

1. **Proxy** → thêm proxy SOCKS5/HTTP (nếu cần) và bấm Test.
2. **Tài khoản** → Import file `.session` (Telethon) hoặc "Đăng nhập SĐT" (OTP + 2FA). Gắn proxy từng tài khoản,
   bấm *Check Live/Die* và *Check @SpamBot*. *Đồng bộ hồ sơ* hỗ trợ biến `{index}`, `{id}`, `{phone4}`.
3. **Nhóm** → thêm link/username, chọn tài khoản phụ trách, gắn tag. Hệ thống tự đọc `ChatBannedRights`
   và `slowmode_seconds` để biết nhóm có cho gửi tin / đang bật Slow Mode.
4. Bật công tắc **Worker phân tích** trên thanh tiêu đề. Theo chu kỳ ngẫu nhiên (mặc định 30–60 phút) worker đọc
   N tin gần nhất + tin ghim + cây trả lời; chỉ gọi AI khi có ≥ 5 tin mới.
5. **Duyệt tin** → sửa nội dung nếu cần, bấm *Duyệt gửi* hoặc *Bỏ qua*. Tin được gửi kèm trạng thái "đang soạn tin",
   tuân thủ giới hạn/ngày (tài khoản & nhóm), giãn cách giữa các tin và Slow Mode của nhóm.

### Chế độ tự động (chỉ nhóm nội bộ)

Một nhóm chỉ gửi không cần duyệt khi **cả hai** điều kiện đúng: công tắc toàn cục "Tự động gửi (nhóm nội bộ)" bật
**và** nhóm đó được tích "Tự động". Mặc định cả hai đều tắt.

## Circuit Breaker

| Lỗi Telegram | Hành động |
|---|---|
| `FloodWaitError` | Tạm dừng tài khoản `seconds + FLOOD_BUFFER_SECONDS` |
| `SlowModeWaitError` | Tạm dừng nhóm theo thời gian chờ |
| `PeerFloodError`, `UserBannedInChannelError` | Đánh dấu LIMITED, tạm dừng tài khoản 24h |
| `ChatWriteForbiddenError`, `ChatRestrictedError`, `ChannelPrivateError`… | Khoá nhóm (cần "Mở lại" sau khi kiểm tra quyền) |
| `AuthKeyUnregisteredError`, `UserDeactivated*`, `SessionRevokedError` | Đánh dấu DIE, ngắt kết nối |

Mọi sự kiện được ghi vào `activity_logs`, đẩy realtime lên Dashboard và gửi về Bot quản trị.

## Cấu trúc

```
main.py               FastAPI + WebSocket + khởi chạy worker
database.py           Schema SQLite (accounts, proxies, groups, draft_replies, activity_logs, settings)
core/account_manager  Session, đăng nhập OTP/2FA, proxy, Live/Die, @SpamBot, đồng bộ hồ sơ
core/group_manager    Thêm/xoá nhóm, tag, gán tài khoản, đọc quyền & Slow Mode
core/ai_engine        Gemini Structured Output (JSON schema), lọc link/blacklist
core/worker           Vòng quét ngữ cảnh → bản nháp → hàng đợi gửi có giới hạn
core/safety           Circuit Breaker, Bot quản trị (thông báo + duyệt qua nút inline)
core/events           WebSocket hub + ghi nhật ký
templates/index.html  Dashboard TailwindCSS
```

Dữ liệu nằm trong `data/crm.db`, file phiên trong `sessions/` (đều nằm trong `.gitignore`, hãy bảo mật thư mục này).

## Lưu ý sử dụng

Chỉ dùng cho các nhóm mà doanh nghiệp của bạn quản lý hoặc được phép hỗ trợ khách hàng, và tuân thủ
Điều khoản dịch vụ của Telegram. Giữ chế độ duyệt tay cho các nhóm cộng đồng/khách hàng.
