"""Tầng dữ liệu SQLite (aiosqlite) cho Telegram Multi-Account CRM.

Mọi mốc thời gian được lưu dạng chuỗi giờ địa phương 'YYYY-MM-DD HH:MM:SS'
để có thể so sánh trực tiếp bằng chuỗi trong SQL.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

import aiosqlite


# Khi đóng gói bằng PyInstaller (.exe 1 file): mã nguồn/templates được giải nén vào thư mục tạm
# sys._MEIPASS, còn dữ liệu (data/, sessions/, backups/) phải nằm cạnh file .exe để không bị mất.
FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = (Path(sys.executable).resolve().parent if FROZEN
            else Path(__file__).resolve().parent)          # thư mục dữ liệu gốc
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # templates/...
# Cho phép đổi thư mục dữ liệu qua biến môi trường CRM_DATA_DIR (hữu ích khi test/di chuyển).
DATA_DIR = Path(os.environ.get("CRM_DATA_DIR") or (BASE_DIR / "data")).resolve()
SESSIONS_DIR = Path(os.environ.get("CRM_SESSIONS_DIR") or (BASE_DIR / "sessions")).resolve()
UPLOADS_DIR = DATA_DIR / "uploads"
BACKUPS_DIR = Path(os.environ.get("CRM_BACKUPS_DIR") or (BASE_DIR / "backups")).resolve()
DB_PATH = DATA_DIR / "crm.db"

TIME_FMT = "%Y-%m-%d %H:%M:%S"
FOREVER = "9999-12-31 23:59:59"


def now_str() -> str:
    return datetime.now().strftime(TIME_FMT)


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def shift_str(seconds: float) -> str:
    return (datetime.now() + timedelta(seconds=seconds)).strftime(TIME_FMT)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, TIME_FMT)
    except ValueError:
        return None


DEFAULT_SYSTEM_PROMPT = (
    "Bạn là chuyên viên tư vấn & hỗ trợ khách hàng chính thức của doanh nghiệp, đang tham gia "
    "các nhóm Telegram để giải đáp thắc mắc chuyên môn.\n"
    "Phong cách: chuyên nghiệp, thân thiện, ngắn gọn (tối đa 3-4 câu), đi thẳng vào vấn đề, "
    "không dùng biểu tượng cảm xúc quá mức.\n"
    "Ngôn ngữ: luôn trả lời bằng đúng ngôn ngữ chủ đạo của nhóm/người hỏi "
    "(Tiếng Việt, English, ...).\n"
    "Chỉ trả lời khi chắc chắn về thông tin; nếu câu hỏi cần dữ liệu riêng của khách hàng, "
    "hãy hướng dẫn họ cung cấp thông tin cần thiết một cách lịch sự."
)

DEFAULT_SETTINGS: dict[str, str] = {
    "GEMINI_API_KEY": "",
    "GEMINI_MODEL": "gemini-3.5-flash",
    "AI_TEMPERATURE": "0.4",
    "TELEGRAM_API_ID": "",
    "TELEGRAM_API_HASH": "",
    "ADMIN_BOT_TOKEN": "",
    "ADMIN_CHAT_ID": "",
    "ADMIN_NOTIFY_DRAFTS": "0",
    "SYSTEM_PROMPT": DEFAULT_SYSTEM_PROMPT,
    "TOPIC_WHITELIST": "",
    "TOPIC_BLACKLIST": "",
    "CHECK_INTERVAL_MIN": "30",
    "CHECK_INTERVAL_MAX": "60",
    "CONTEXT_MESSAGES": "30",
    "MIN_NEW_MESSAGES": "5",
    "ACCOUNT_DAILY_LIMIT": "20",
    "GROUP_DAILY_LIMIT": "5",
    "ACCOUNT_SEND_GAP_SECONDS": "90",
    "SCHEDULE_ACCOUNT_DAILY_LIMIT": "40",   # Lịch gửi: tối đa tin/ngày mỗi tài khoản (0 = không giới hạn)
    # Tự trả lời tin nhắn riêng (người lạ nhắn tới tài khoản)
    "DM_AUTOREPLY_ENABLED": "0",
    "DM_TEMPLATES": "",                 # nhiều mẫu ngăn cách bằng dòng '---'; hỗ trợ {name} {username} và {a|b}
    "DM_ONLY_STRANGERS": "1",           # 1 = chỉ trả lời người chưa có trong danh bạ
    "DM_COOLDOWN_HOURS": "24",          # mỗi người chỉ được trả lời 1 lần trong N giờ
    "DM_MAX_AGE_HOURS": "12",           # bỏ qua tin chưa đọc cũ hơn N giờ
    "DM_DAILY_LIMIT": "50",             # tối đa tin tự trả lời/ngày mỗi tài khoản (0 = không giới hạn)
    "DM_POLL_SECONDS": "120",           # chu kỳ kiểm tra hộp thư mỗi tài khoản (giây, tối thiểu 30)
    "DM_MARK_READ": "1",                # đánh dấu đã đọc trước khi trả lời
    "DM_RESPECT_HOURS": "0",            # 1 = chỉ trả lời trong Giờ hoạt động
    "DM_LANG_TEMPLATES": "1",           # 1 = chọn mẫu theo ngôn ngữ người nhắn (khối [en], [zh]...)
    "DM_AI_TRANSLATE": "0",             # 1 = không có mẫu đúng ngôn ngữ → Gemini dịch mẫu mặc định
    "TYPING_MIN_SECONDS": "3",
    "TYPING_MAX_SECONDS": "8",
    "DRAFT_EXPIRE_HOURS": "6",
    "MAX_PARALLEL_GROUPS": "3",
    "FLOOD_BUFFER_SECONDS": "30",
    "WORKER_ENABLED": "0",
    "AUTO_MODE_ENABLED": "0",
    # Giờ hoạt động (chỉ gửi/phân tích trong khung giờ)
    "WORKING_HOURS_ENABLED": "0",
    "WORKING_START": "8",            # giờ bắt đầu (0-23)
    "WORKING_END": "22",            # giờ kết thúc (0-23); nếu nhỏ hơn start = qua đêm
    # Tự kiểm tra sức khỏe tài khoản định kỳ (phút); 0 = tắt
    "HEALTH_CHECK_MINUTES": "0",
    # Danh sách user bỏ qua (username hoặc id, mỗi dòng/ dấu phẩy)
    "USER_BLACKLIST": "",
    # Thả reaction đánh dấu tin của khách đã được CSKH xử lý (chỉ với QUOTE_REPLY)
    "REACTION_ENABLED": "0",
    "REACTION_EMOJI": "👍",
    # Link tài liệu/website mặc định AI được phép đính kèm (chỉ khi nhóm cho phép gửi link)
    "REFERENCE_URL": "",
    # Tự thả reaction tương tác theo ngữ cảnh (kể cả khi AI quyết định SKIP)
    "ENGAGE_REACTION_ENABLED": "0",
    "ENGAGE_REACTION_RATE": "40",           # % số lượt quét được phép thả reaction (0–100)
    "ENGAGE_REACTION_DAILY_LIMIT": "30",    # tối đa reaction/ngày mỗi tài khoản (0 = không giới hạn)
    "ENGAGE_REACTION_EMOJIS": "👍,❤️,🔥,👏",  # danh sách emoji AI được chọn

    # Circuit Breaker thông minh: tự ngắt tài khoản khi lặp lại lỗi giới hạn API
    "RATE_LIMIT_STRIKES": "3",          # số lần FloodWait trong cửa sổ để ngắt hẳn (PAUSED)
    "RATE_LIMIT_WINDOW_MINUTES": "60",
    "RATE_LIMIT_PAUSE_HOURS": "24",     # thời gian ngắt tài khoản khi vượt ngưỡng / @SpamBot LIMITED
    "SPAMBOT_AUTO_PAUSE": "1",          # @SpamBot báo LIMITED → tự ngắt tài khoản
    "HEALTH_CHECK_SPAMBOT": "0",        # kiểm tra sức khỏe định kỳ có hỏi kèm @SpamBot
    # Đồng bộ quyền nhóm (SlowMode / send_messages / embed_links)
    "PERMISSION_SYNC_MINUTES": "60",    # quyền cũ hơn N phút → đọc lại trước lượt xử lý; 0 = tắt
    # Sao lưu tự động
    "AUTO_BACKUP_ENABLED": "1",
    "AUTO_BACKUP_HOURS": "24",
    "BACKUP_KEEP": "5",
    "LAST_AUTO_BACKUP_AT": "",          # nội bộ
    # Dọn dẹp dữ liệu cũ (ngày; 0 = giữ mãi)
    "DRAFT_PURGE_DAYS": "30",           # xoá bản nháp EXPIRED/REJECTED/FAILED cũ
    "LOG_RETENTION_DAYS": "60",         # xoá nhật ký hoạt động cũ
    # Tự kết nối lại khi rớt mạng (giây, lùi dần)
    "RECONNECT_DELAYS": "10,30,60",
    # Báo cáo tổng kết cuối ngày qua Bot quản trị
    "DAILY_REPORT_ENABLED": "0",
    "DAILY_REPORT_TIME": "23:00",
    "LAST_DAILY_REPORT_DATE": "",       # nội bộ
    # --- License (nội bộ) ---
    "LICENSE_KEY": "",                  # key đã kích hoạt (kiểm tra lại chữ ký/hạn mỗi lần dùng)
    "LICENSE_ACTIVATED_AT": "",
    "LICENSE_LAST_SEEN": "",            # ngày lớn nhất từng thấy — chống lùi đồng hồ để kéo dài hạn

    # Bảo mật Dashboard
    "DASHBOARD_PASSWORD_HASH": "",   # trống = không bắt đăng nhập (chế độ mở, chỉ localhost)
    "AUTH_SECRET": "",               # tự sinh ngẫu nhiên lần đầu chạy
    "SESSION_HOURS": "24",           # thời hạn phiên đăng nhập
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS proxies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    proxy_type  TEXT NOT NULL CHECK (proxy_type IN ('socks5', 'socks4', 'http')),
    host        TEXT NOT NULL,
    port        INTEGER NOT NULL,
    username    TEXT,
    password    TEXT,
    rdns        INTEGER NOT NULL DEFAULT 1,
    last_status TEXT,
    last_checked TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_name  TEXT NOT NULL UNIQUE,
    phone         TEXT,
    api_id        INTEGER NOT NULL,
    api_hash      TEXT NOT NULL,
    proxy_id      INTEGER REFERENCES proxies(id) ON DELETE SET NULL,
    tg_user_id    INTEGER,
    first_name    TEXT,
    last_name     TEXT,
    username      TEXT,
    bio           TEXT,
    status        TEXT NOT NULL DEFAULT 'NEW',
    status_detail TEXT,
    spam_status   TEXT NOT NULL DEFAULT 'UNKNOWN',
    spam_detail   TEXT,
    daily_limit   INTEGER,
    enabled       INTEGER NOT NULL DEFAULT 1,
    paused_until  TEXT,
    pause_reason  TEXT,
    last_checked  TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_ref          TEXT NOT NULL,
    tg_chat_id        INTEGER NOT NULL UNIQUE,
    title             TEXT,
    username          TEXT,
    tag               TEXT,
    account_id        INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    members_count     INTEGER,
    slowmode_seconds  INTEGER NOT NULL DEFAULT 0,
    can_send_messages INTEGER NOT NULL DEFAULT 1,
    permission_note   TEXT,
    banned_rights_json TEXT,
    auto_mode         INTEGER NOT NULL DEFAULT 0,
    enabled           INTEGER NOT NULL DEFAULT 1,
    daily_limit       INTEGER,
    last_seen_msg_id  INTEGER NOT NULL DEFAULT 0,
    last_checked_at   TEXT,
    next_check_at     TEXT,
    paused_until      TEXT,
    pause_reason      TEXT,
    last_inspected_at TEXT,
    ai_system_prompt  TEXT,
    ai_whitelist      TEXT,
    ai_blacklist      TEXT,
    reference_url     TEXT,
    allow_links       INTEGER,
    reactions_enabled INTEGER,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_replies (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id            INTEGER REFERENCES groups(id) ON DELETE CASCADE,
    account_id          INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    action              TEXT NOT NULL CHECK (action IN ('QUOTE_REPLY', 'GENERAL_CHAT')),
    topic_summary       TEXT,
    target_message_id   INTEGER,
    target_message_text TEXT,
    target_sender       TEXT,
    reply_text          TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'PENDING',
    error               TEXT,
    decided_by          TEXT,
    sent_message_id     INTEGER,
    created_at          TEXT NOT NULL,
    decided_at          TEXT,
    sent_at             TEXT
);

CREATE TABLE IF NOT EXISTS activity_logs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       TEXT NOT NULL,
    level            TEXT NOT NULL DEFAULT 'INFO',
    event            TEXT NOT NULL,
    account_id       INTEGER,
    group_id         INTEGER,
    topic            TEXT,
    original_message TEXT,
    reply_text       TEXT,
    status           TEXT,
    detail           TEXT
);

CREATE TABLE IF NOT EXISTS canned_replies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Lịch gửi mẫu tin định kỳ (gửi theo chu kỳ, không cần AI/duyệt)
CREATE TABLE IF NOT EXISTS scheduled_posts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    templates     TEXT NOT NULL,                 -- nhiều mẫu, ngăn cách bằng dòng '---'
    interval_min  INTEGER NOT NULL DEFAULT 120,  -- phút nghỉ sau khi gửi xong 1 vòng
    interval_max  INTEGER NOT NULL DEFAULT 180,  -- phút
    gap_min       INTEGER NOT NULL DEFAULT 60,   -- giây nghỉ giữa 2 nhóm trong 1 vòng
    gap_max       INTEGER NOT NULL DEFAULT 120,
    round_no      INTEGER NOT NULL DEFAULT 1,    -- vòng hiện tại
    next_at       TEXT,                          -- lúc được gửi nhóm kế tiếp / bắt đầu vòng mới
    daily_limit   INTEGER NOT NULL DEFAULT 6,    -- tối đa tin/ngày mỗi nhóm của lịch này
    respect_hours INTEGER NOT NULL DEFAULT 0,    -- 1 = chỉ gửi trong Giờ hoạt động; 0 = 24/24
    enabled       INTEGER NOT NULL DEFAULT 0,
    account_id    INTEGER,                       -- NULL = mỗi nhóm dùng tài khoản phụ trách; có giá trị = chỉ chạy tài khoản này
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_targets (
    post_id       INTEGER NOT NULL REFERENCES scheduled_posts(id) ON DELETE CASCADE,
    group_id      INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    next_run_at   TEXT,
    last_index    INTEGER,
    last_status   TEXT,
    done_round    INTEGER NOT NULL DEFAULT 0,    -- = round_no của lịch khi nhóm đã xong vòng đó
    PRIMARY KEY (post_id, group_id)
);

CREATE TABLE IF NOT EXISTS scheduled_sends (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER,
    group_id    INTEGER,
    account_id  INTEGER,
    message_id  INTEGER,
    text        TEXT,
    sent_at     TEXT NOT NULL
);

-- Tài khoản nào đang là thành viên nhóm nào (nhiều tài khoản có thể cùng ở 1 nhóm).
-- groups.account_id vẫn là tài khoản PHỤ TRÁCH (AI trả lời); bảng này cho Lịch gửi chọn tài khoản gửi.
CREATE TABLE IF NOT EXISTS account_groups (
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    PRIMARY KEY (account_id, group_id)
);

-- Danh sách chủ đề (Topics) của nhóm dạng Forum: chọn đúng chủ đề cần đăng, đánh dấu chủ đề bị khoá.
CREATE TABLE IF NOT EXISTS group_topics (
    group_id    INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    topic_id    INTEGER NOT NULL,
    title       TEXT,
    closed      INTEGER NOT NULL DEFAULT 0,
    hidden      INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT,
    PRIMARY KEY (group_id, topic_id)
);

CREATE TABLE IF NOT EXISTS dm_replies (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    INTEGER,
    user_id       INTEGER NOT NULL,
    user_name     TEXT,
    username      TEXT,
    incoming_text TEXT,
    reply_text    TEXT,
    status        TEXT NOT NULL,
    error         TEXT,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dm_replies ON dm_replies(account_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_sched_sends ON scheduled_sends(account_id, group_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON draft_replies(status);
CREATE INDEX IF NOT EXISTS idx_drafts_sent ON draft_replies(account_id, group_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_logs_created ON activity_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_groups_next ON groups(next_check_at);
"""


class Database:
    """Wrapper mỏng quanh một kết nối aiosqlite dùng chung."""

    def __init__(self, path: Path = DB_PATH) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        for folder in (DATA_DIR, SESSIONS_DIR, UPLOADS_DIR):
            folder.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.executescript(SCHEMA)
        await self._conn.executemany(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            list(DEFAULT_SETTINGS.items()),
        )
        await self._conn.commit()
        await self._migrate()

    async def _migrate(self) -> None:
        """Nâng cấp CSDL đã tồn tại từ phiên bản cũ (thêm cột/sinh khoá còn thiếu)."""
        import secrets

        # Thêm cột cấu hình AI riêng theo nhóm nếu DB cũ chưa có.
        cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(groups)")}
        for col in ("ai_system_prompt", "ai_whitelist", "ai_blacklist", "reference_url"):
            if col not in cols:
                await self._conn.execute(f"ALTER TABLE groups ADD COLUMN {col} TEXT")
        # allow_links / reactions_enabled: NULL = tự động / theo cấu hình chung, 1 = bật, 0 = tắt.
        for col in ("allow_links", "reactions_enabled"):
            if col not in cols:
                await self._conn.execute(f"ALTER TABLE groups ADD COLUMN {col} INTEGER")
        # Bật/tắt tự trả lời tin nhắn riêng theo từng tài khoản (mặc định bật, công tắc chung ở cài đặt).
        acc_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(accounts)")}
        if "dm_autoreply" not in acc_cols:
            await self._conn.execute("ALTER TABLE accounts ADD COLUMN dm_autoreply INTEGER NOT NULL DEFAULT 1")
        dm_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(dm_replies)")}
        for col in ("lang", "mode"):
            if col not in dm_cols:
                await self._conn.execute(f"ALTER TABLE dm_replies ADD COLUMN {col} TEXT")
        sp_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(scheduled_posts)")}
        if "account_id" not in sp_cols:
            await self._conn.execute("ALTER TABLE scheduled_posts ADD COLUMN account_id INTEGER")
        for col, ddl in (("gap_min", "INTEGER NOT NULL DEFAULT 60"), ("gap_max", "INTEGER NOT NULL DEFAULT 120"),
                         ("round_no", "INTEGER NOT NULL DEFAULT 1"), ("next_at", "TEXT")):
            if col not in sp_cols:
                await self._conn.execute(f"ALTER TABLE scheduled_posts ADD COLUMN {col} {ddl}")
        st_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(scheduled_targets)")}
        if "done_round" not in st_cols:
            await self._conn.execute("ALTER TABLE scheduled_targets ADD COLUMN done_round INTEGER NOT NULL DEFAULT 0")
        # Tự trả lời tin nhắn riêng: kịch bản riêng cho từng tài khoản (trống = dùng mẫu chung).
        # AI tự phân tích theo từng tài khoản (mặc định TẮT: chỉ chạy cho tài khoản được bật).
        if "ai_auto" not in acc_cols:
            await self._conn.execute("ALTER TABLE accounts ADD COLUMN ai_auto INTEGER NOT NULL DEFAULT 0")
        # Tài khoản phụ trách luôn được tính là thành viên nhóm.
        await self._conn.execute(
            "INSERT OR IGNORE INTO account_groups(account_id, group_id) "
            "SELECT account_id, id FROM groups WHERE account_id IS NOT NULL")
        # Nhóm dạng Chủ đề (forum): chỉ đọc/đăng trong 1 chủ đề (topic) đã chọn.
        g_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(groups)")}
        if "topic_id" not in g_cols:
            await self._conn.execute("ALTER TABLE groups ADD COLUMN topic_id INTEGER")
        if "topic_title" not in g_cols:
            await self._conn.execute("ALTER TABLE groups ADD COLUMN topic_title TEXT")
        if "is_forum" not in g_cols:
            await self._conn.execute("ALTER TABLE groups ADD COLUMN is_forum INTEGER NOT NULL DEFAULT 0")
            await self._conn.execute(
                "UPDATE groups SET is_forum=1 WHERE topic_id IS NOT NULL OR topic_title='General'")
        # Lịch gửi: chọn chủ đề riêng cho từng nhóm (NULL = theo chủ đề của nhóm, 1 = General).
        t_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(scheduled_targets)")}
        if "topic_id" not in t_cols:
            await self._conn.execute("ALTER TABLE scheduled_targets ADD COLUMN topic_id INTEGER")
        # Lịch gửi: AI viết lại mẫu tin mỗi lần gửi (tránh nhiều tài khoản gửi giống hệt nhau).
        p_cols = {r["name"] for r in await self.fetchall("PRAGMA table_info(scheduled_posts)")}
        if "ai_rewrite" not in p_cols:
            await self._conn.execute("ALTER TABLE scheduled_posts ADD COLUMN ai_rewrite INTEGER NOT NULL DEFAULT 0")
        if "dm_templates" not in acc_cols:
            await self._conn.execute("ALTER TABLE accounts ADD COLUMN dm_templates TEXT")
        # Kịch bản AI riêng cho từng tài khoản (dùng cho mọi nhóm của tài khoản; trống = System Prompt chung).
        if "ai_prompt" not in acc_cols:
            await self._conn.execute("ALTER TABLE accounts ADD COLUMN ai_prompt TEXT")
        await self._conn.commit()

        # Sinh AUTH_SECRET ngẫu nhiên lần đầu để ký cookie phiên đăng nhập.
        if not (await self.get_setting("AUTH_SECRET")).strip():
            await self.set_settings({"AUTH_SECRET": secrets.token_hex(32)})

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database chưa được kết nối")
        return self._conn

    # ------------------------------------------------------------------ core
    async def execute(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Cursor:
        async with self._write_lock:
            cursor = await self.conn.execute(sql, tuple(params))
            await self.conn.commit()
            return cursor

    async def insert(self, sql: str, params: Iterable[Any] = ()) -> int:
        cursor = await self.execute(sql, params)
        return int(cursor.lastrowid)

    async def update(self, sql: str, params: Iterable[Any] = ()) -> int:
        cursor = await self.execute(sql, params)
        return int(cursor.rowcount)

    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        async with self.conn.execute(sql, tuple(params)) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        async with self.conn.execute(sql, tuple(params)) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def fetchval(self, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
        async with self.conn.execute(sql, tuple(params)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row and row[0] is not None else default

    async def update_fields(self, table: str, row_id: int, fields: dict[str, Any]) -> int:
        allowed_tables = {"accounts", "groups", "proxies", "draft_replies", "scheduled_posts"}
        if table not in allowed_tables:
            raise ValueError(f"Bảng không hợp lệ: {table}")
        if not fields:
            return 0
        for key in fields:
            if not key.replace("_", "").isalnum():
                raise ValueError(f"Tên cột không hợp lệ: {key}")
        assignments = ", ".join(f"{key}=?" for key in fields)
        return await self.update(
            f"UPDATE {table} SET {assignments} WHERE id=?", [*fields.values(), row_id]
        )

    # -------------------------------------------------------------- settings
    async def get_settings(self) -> dict[str, str]:
        rows = await self.fetchall("SELECT key, value FROM settings")
        result = dict(DEFAULT_SETTINGS)
        result.update({r["key"]: r["value"] for r in rows})
        return result

    async def get_setting(self, key: str, default: str = "") -> str:
        value = await self.fetchval("SELECT value FROM settings WHERE key=?", (key,))
        if value is None:
            return DEFAULT_SETTINGS.get(key, default)
        return str(value)

    async def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(float((await self.get_setting(key, str(default))).strip()))
        except (TypeError, ValueError):
            return default

    async def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float((await self.get_setting(key, str(default))).strip())
        except (TypeError, ValueError):
            return default

    async def get_bool(self, key: str, default: bool = False) -> bool:
        value = (await self.get_setting(key, "1" if default else "0")).strip().lower()
        return value in {"1", "true", "yes", "on"}

    async def set_settings(self, values: dict[str, Any]) -> None:
        async with self._write_lock:
            await self.conn.executemany(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [(k, "" if v is None else str(v)) for k, v in values.items()],
            )
            await self.conn.commit()

    # --------------------------------------------------------------- helpers
    async def get_account(self, account_id: int | None) -> dict[str, Any] | None:
        if account_id is None:
            return None
        return await self.fetchone("SELECT * FROM accounts WHERE id=?", (account_id,))

    async def get_group(self, group_id: int | None) -> dict[str, Any] | None:
        if group_id is None:
            return None
        return await self.fetchone("SELECT * FROM groups WHERE id=?", (group_id,))

    async def get_proxy(self, proxy_id: int | None) -> dict[str, Any] | None:
        if proxy_id is None:
            return None
        return await self.fetchone("SELECT * FROM proxies WHERE id=?", (proxy_id,))

    async def count_sent_today(
        self, account_id: int | None = None, group_id: int | None = None
    ) -> int:
        sql = "SELECT COUNT(*) FROM draft_replies WHERE status='SENT' AND substr(sent_at,1,10)=?"
        params: list[Any] = [today_str()]
        if account_id is not None:
            sql += " AND account_id=?"
            params.append(account_id)
        if group_id is not None:
            sql += " AND group_id=?"
            params.append(group_id)
        return int(await self.fetchval(sql, params, 0))

    async def last_sent_at(
        self, account_id: int, group_id: int | None = None
    ) -> datetime | None:
        """Lần gửi gần nhất của tài khoản (gồm cả trả lời AI lẫn tin theo Lịch gửi)."""
        grp = " AND group_id=?" if group_id is not None else ""
        sql = (f"SELECT MAX(t) FROM ("
               f"SELECT MAX(sent_at) AS t FROM draft_replies WHERE status='SENT' AND account_id=?{grp} "
               f"UNION ALL SELECT MAX(sent_at) FROM scheduled_sends WHERE account_id=?{grp})")
        params: list[Any] = [account_id] + ([group_id] if group_id is not None else [])
        return parse_time(await self.fetchval(sql, params * 2))


db = Database()
