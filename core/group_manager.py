"""Quản lý nhóm theo dõi: thêm/xoá, gắn tag, gán tài khoản, đọc quyền & Slow Mode."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import random
import re
from datetime import datetime, timezone
from typing import Any

from telethon import TelegramClient, errors, functions, types, utils

from core.account_manager import AccountError, AccountManager
from core.events import hub, log_activity
from core.safety import CircuitBreaker, _fire_and_forget
from database import FOREVER, Database, now_str, shift_str

logger = logging.getLogger("crm.groups")

INVITE_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:joinchat/|\+)([A-Za-z0-9_\-]+)",
    re.IGNORECASE,
)
LINK_USERNAME_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})(?:[/?].*)?$",
    re.IGNORECASE,
)
USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
# Link tới chủ đề / tin trong chủ đề: t.me/<username>/<số>[/<số>]
TOPIC_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?[A-Za-z][A-Za-z0-9_]{3,31}/(\d+)(?:/(\d+))?",
    re.IGNORECASE,
)


def topic_numbers(ref: str) -> tuple[int, int | None] | None:
    m = TOPIC_LINK_RE.match((ref or "").strip())
    if not m:
        return None
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)


class GroupError(Exception):
    pass


def parse_chat_ref(ref: str) -> tuple[str, str | int]:
    ref = (ref or "").strip()
    if not ref:
        raise GroupError("Link/username nhóm trống")
    if m := INVITE_RE.match(ref):
        return "invite", m.group(1)
    if m := LINK_USERNAME_RE.match(ref):
        return "username", m.group(1)
    if re.fullmatch(r"-?\d+", ref):
        return "id", int(ref)
    if m := USERNAME_RE.match(ref):
        return "username", m.group(1)
    raise GroupError(f"Không nhận dạng được nhóm: {ref}")


def _rights_dict(rights: types.ChatBannedRights | None) -> dict[str, Any]:
    if rights is None:
        return {}
    data = rights.to_dict()
    data.pop("_", None)
    until = data.get("until_date")
    if isinstance(until, datetime):
        data["until_date"] = until.isoformat()
    return data


def _blocks_text(rights: types.ChatBannedRights | None, check_until: bool) -> bool:
    if rights is None:
        return False
    blocked = bool(rights.send_messages or getattr(rights, "send_plain", False) or rights.view_messages)
    if not blocked:
        return False
    if check_until and rights.until_date:
        until = rights.until_date
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if until.year < 2037 and until <= datetime.now(timezone.utc):
            return False
    return True


def _rights_ban_active(rights: dict[str, Any] | None, flag: str, check_until: bool) -> bool:
    """True nếu quyền `flag` đang bị cấm trong dict ChatBannedRights (đã lưu ở banned_rights_json)."""
    if not rights or not rights.get(flag):
        return False
    if check_until and rights.get("until_date"):
        try:
            until = datetime.fromisoformat(str(rights["until_date"]))
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if until.year < 2037 and until <= now:
                return False  # lệnh hạn chế riêng đã hết hạn
        except ValueError:
            pass
    return True


def links_allowed_by_rights(banned_rights_json: str | None) -> bool:
    """Suy ra nhóm có cho tài khoản gửi link không, dựa trên ChatBannedRights đã lưu.

    Bị chặn nếu quyền mặc định của nhóm hoặc hạn chế riêng của tài khoản cấm `embed_links`
    (hoặc cấm gửi tin). Admin/creator luôn được phép. Chưa có dữ liệu quyền → coi như KHÔNG cho phép
    (an toàn: thà trả lời thuần văn bản còn hơn bị xoá tin).
    """
    if not banned_rights_json:
        return False
    try:
        rights = json.loads(banned_rights_json) or {}
    except (TypeError, ValueError):
        return False
    if rights.get("is_admin"):
        return True
    if "default_banned_rights" not in rights:
        return False  # chưa kiểm tra quyền nhóm lần nào
    for key, check_until in (("default_banned_rights", False), ("my_banned_rights", True)):
        r = rights.get(key) or {}
        if any(_rights_ban_active(r, flag, check_until) for flag in ("embed_links", "send_messages", "view_messages")):
            return False
    return True


# Lý do tạm dừng do đồng bộ quyền tự động gắn (để tự gỡ khi nhóm mở lại quyền).
AUTO_PERM_PAUSE = "Nhóm khoá gửi tin (tự đồng bộ quyền)"


GROUP_SELECT = """
SELECT g.*,
       COALESCE(a.first_name || COALESCE(' ' || a.last_name, ''), a.phone, a.session_name) AS account_label,
       a.status AS account_status,
       (SELECT COUNT(*) FROM draft_replies d WHERE d.group_id=g.id AND d.status='SENT'
          AND substr(d.sent_at,1,10)=?) AS sent_today,
       (SELECT COUNT(*) FROM draft_replies d WHERE d.group_id=g.id AND d.status='PENDING') AS pending_drafts,
       (SELECT GROUP_CONCAT(ag.account_id) FROM account_groups ag WHERE ag.group_id=g.id) AS member_ids,
       (SELECT COUNT(*) FROM group_topics t WHERE t.group_id=g.id) AS topic_count,
       (SELECT t.closed FROM group_topics t WHERE t.group_id=g.id AND t.topic_id=COALESCE(g.topic_id, 1)) AS topic_closed
FROM groups g
LEFT JOIN accounts a ON a.id = g.account_id
"""


class GroupManager:
    def __init__(self, db: Database, accounts: AccountManager, breaker: CircuitBreaker) -> None:
        self.db = db
        self.accounts = accounts
        self.breaker = breaker

    async def list_groups(self) -> list[dict[str, Any]]:
        return await self.db.fetchall(GROUP_SELECT + " ORDER BY g.id DESC", (datetime.now().strftime("%Y-%m-%d"),))

    async def get_group_full(self, group_id: int) -> dict[str, Any] | None:
        return await self.db.fetchone(GROUP_SELECT + " WHERE g.id=?", (datetime.now().strftime("%Y-%m-%d"), group_id))

    # ------------------------------------------------------------ resolve
    async def _resolve_new(self, client: TelegramClient, chat_ref: str, join: bool) -> Any:
        kind, value = parse_chat_ref(chat_ref)
        if kind == "invite":
            try:
                invite = await client(functions.messages.CheckChatInviteRequest(hash=str(value)))
            except (errors.InviteHashExpiredError, errors.InviteHashInvalidError) as exc:
                raise GroupError("Link mời đã hết hạn hoặc không hợp lệ") from exc
            if isinstance(invite, types.ChatInviteAlready):
                return invite.chat
            if not join:
                raise GroupError("Tài khoản chưa là thành viên nhóm (bật 'Tham gia nhóm' để join)")
            try:
                updates = await client(functions.messages.ImportChatInviteRequest(hash=str(value)))
                if updates.chats:
                    return updates.chats[0]
            except errors.UserAlreadyParticipantError:
                invite = await client(functions.messages.CheckChatInviteRequest(hash=str(value)))
                if isinstance(invite, (types.ChatInviteAlready, types.ChatInvitePeek)):
                    return invite.chat
            except errors.InviteRequestSentError as exc:
                raise GroupError("Nhóm yêu cầu admin duyệt; đã gửi yêu cầu tham gia, thử lại sau khi được duyệt") from exc
            raise GroupError("Không tham gia được nhóm qua link mời")

        try:
            entity = await client.get_entity(value)
        except (ValueError, errors.UsernameNotOccupiedError, errors.UsernameInvalidError) as exc:
            raise GroupError(f"Không tìm thấy nhóm: {value}") from exc
        if isinstance(entity, types.User):
            raise GroupError("Đây là người dùng, không phải nhóm")
        if isinstance(entity, types.Channel) and entity.left:
            if not join:
                raise GroupError("Tài khoản chưa là thành viên nhóm (bật 'Tham gia nhóm' để join)")
            updates = await client(functions.channels.JoinChannelRequest(entity))
            for chat in getattr(updates, "chats", []):
                if chat.id == entity.id:
                    return chat
            entity = await client.get_entity(entity.id)
        return entity

    async def send_peer(self, client: TelegramClient, group: dict[str, Any]) -> Any:
        """Peer để GỬI tin: lấy từ cache session (không gọi API nào). Chỉ khi cache chưa có mới tra qua mạng.

        Tránh gọi dư GetChannels/ResolveUsername/GetDialogs ngay trước send_message.
        """
        try:
            return await client.get_input_entity(int(group["tg_chat_id"]))
        except (ValueError, TypeError, KeyError):
            return await self.resolve_entity(client, group)

    async def resolve_entity(self, client: TelegramClient, group: dict[str, Any]) -> Any:
        """Lấy entity nhóm theo tg_chat_id (cache session), fallback username/dialogs."""
        try:
            return await client.get_entity(int(group["tg_chat_id"]))
        except ValueError:
            pass
        if group.get("username"):
            try:
                return await client.get_entity(group["username"])
            except ValueError:
                pass
        await client.get_dialogs(limit=None)
        try:
            return await client.get_entity(int(group["tg_chat_id"]))
        except ValueError as exc:
            raise GroupError("Tài khoản phụ trách không thấy nhóm này (chưa tham gia?)") from exc

    # ------------------------------------------------------------- auto-join
    @staticmethod
    def _is_member(entity: Any) -> bool:
        """Trả về True nếu tài khoản hiện là thành viên của entity nhóm/kênh."""
        if entity is None:
            return False
        if isinstance(entity, (types.ChatForbidden, types.ChannelForbidden)):
            return False
        if isinstance(entity, types.Channel) and entity.left:
            return False
        if isinstance(entity, types.Chat) and (entity.left or entity.deactivated):
            return False
        return True

    async def ensure_joined(self, client: TelegramClient, group: dict[str, Any]) -> Any:
        """Đảm bảo tài khoản đã THAM GIA nhóm trước khi thu thập ngữ cảnh.

        - Nếu đã là thành viên: trả về entity ngay.
        - Nếu chưa: tự tham gia bằng JoinChannelRequest (username/link công khai)
          hoặc ImportChatInviteRequest (link mời riêng tư dạng t.me/+...).
        - Xử lý an toàn: UserAlreadyParticipantError, InviteHashExpiredError/Invalid,
          InviteRequestSentError (nhóm cần admin duyệt) và cập nhật trạng thái vào SQLite.

        Ném GroupError cho các trường hợp đã xử lý (không retry); các lỗi RPC khác
        (FloodWait, quyền...) để Circuit Breaker ở worker bắt.
        """
        group_id = int(group["id"])

        # 1) Đã là thành viên chưa?
        try:
            entity = await client.get_entity(int(group["tg_chat_id"]))
            if self._is_member(entity):
                return entity
        except ValueError:
            entity = None

        # 2) Xác định cách tham gia từ chat_ref / username đã lưu.
        kind = value = None
        try:
            kind, value = parse_chat_ref(group.get("chat_ref") or "")
        except GroupError:
            kind = None
        if kind in (None, "id") and group.get("username"):
            kind, value = "username", group["username"]

        if kind == "invite":
            return await self._join_via_invite(client, group_id, str(value))
        if kind == "username":
            return await self._join_via_username(client, group_id, str(value))

        # Không đủ dữ liệu để tự join (chỉ có ID số, không có username/link mời).
        await self.db.update_fields(
            "groups", group_id,
            {"can_send_messages": 0, "permission_note": "Chưa tham gia & thiếu link/username để tự join"},
        )
        raise GroupError("Tài khoản chưa tham gia nhóm và không có link/username để tự tham gia")

    async def _after_join(self, group_id: int, entity: Any, how: str) -> Any:
        """Cập nhật DB sau khi tham gia thành công và trả về entity."""
        fields: dict[str, Any] = {"last_inspected_at": now_str()}
        title = getattr(entity, "title", None)
        if title:
            fields["title"] = title
        if getattr(entity, "username", None):
            fields["username"] = entity.username
        # Gỡ tạm dừng nếu trước đó bị treo vì lý do tham gia.
        grp = await self.db.get_group(group_id)
        if grp and grp.get("pause_reason") and "tham gia" in str(grp["pause_reason"]).lower():
            fields.update(paused_until=None, pause_reason=None)
        await self.db.update_fields("groups", group_id, fields)
        await log_activity(self.db, "AUTO_JOIN", group_id=group_id, status="JOINED",
                           detail=f"Đã tự tham gia nhóm ({how})")
        await hub.broadcast("group", {"id": group_id})
        return entity

    async def _join_via_username(self, client: TelegramClient, group_id: int, value: str) -> Any:
        try:
            entity = await client.get_entity(value)
        except (ValueError, errors.UsernameNotOccupiedError, errors.UsernameInvalidError) as exc:
            await self.db.update_fields(
                "groups", group_id,
                {"can_send_messages": 0, "permission_note": f"Không tìm thấy nhóm: {value}"},
            )
            raise GroupError(f"Không tìm thấy nhóm để tham gia: {value}") from exc
        if isinstance(entity, types.User):
            raise GroupError("Tham chiếu là người dùng, không phải nhóm")
        if not self._is_member(entity):
            try:
                await client(functions.channels.JoinChannelRequest(entity))
            except errors.UserAlreadyParticipantError:
                pass
            except errors.ChannelsTooMuchError as exc:
                await self.breaker.pause_group(group_id, shift_str(6 * 3600),
                                               "Tài khoản tham gia quá nhiều nhóm, chờ dọn bớt")
                raise GroupError("Tài khoản đã tham gia quá nhiều kênh/nhóm") from exc
            entity = await client.get_entity(entity.id)
        return await self._after_join(group_id, entity, f"username @{str(value).lstrip('@')}")

    async def _join_via_invite(self, client: TelegramClient, group_id: int, invite_hash: str) -> Any:
        # Kiểm tra link mời trước để biết đã tham gia hay chưa.
        try:
            invite = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
        except (errors.InviteHashExpiredError, errors.InviteHashInvalidError) as exc:
            await self.db.update_fields(
                "groups", group_id,
                {"can_send_messages": 0, "permission_note": "Link mời đã hết hạn hoặc không hợp lệ"},
            )
            raise GroupError("Link mời đã hết hạn hoặc không hợp lệ") from exc

        if isinstance(invite, types.ChatInviteAlready):
            return await self._after_join(group_id, invite.chat, "link mời (đã là thành viên)")

        try:
            updates = await client(functions.messages.ImportChatInviteRequest(hash=invite_hash))
            chat = updates.chats[0] if getattr(updates, "chats", None) else None
            if chat is None:
                raise GroupError("Tham gia nhóm nhưng không lấy được thông tin nhóm")
            return await self._after_join(group_id, chat, "link mời riêng tư")
        except errors.UserAlreadyParticipantError:
            invite = await client(functions.messages.CheckChatInviteRequest(hash=invite_hash))
            if isinstance(invite, (types.ChatInviteAlready, types.ChatInvitePeek)):
                return await self._after_join(group_id, invite.chat, "link mời (đã là thành viên)")
            raise GroupError("Đã là thành viên nhưng không lấy được thông tin nhóm")
        except errors.InviteRequestSentError as exc:
            await self.breaker.pause_group(
                group_id, shift_str(24 * 3600),
                "Đã gửi yêu cầu tham gia, chờ admin duyệt",
            )
            await log_activity(self.db, "AUTO_JOIN", level="WARNING", group_id=group_id,
                               status="REQUEST_SENT", detail="Nhóm cần admin duyệt; đã gửi yêu cầu tham gia")
            raise GroupError("Nhóm yêu cầu admin duyệt; đã gửi yêu cầu tham gia, sẽ thử lại sau") from exc
        except (errors.InviteHashExpiredError, errors.InviteHashInvalidError) as exc:
            await self.db.update_fields(
                "groups", group_id,
                {"can_send_messages": 0, "permission_note": "Link mời đã hết hạn hoặc không hợp lệ"},
            )
            raise GroupError("Link mời đã hết hạn hoặc không hợp lệ") from exc

    # -------------------------------------------------------- permissions
    async def read_permissions(self, client: TelegramClient, entity: Any) -> dict[str, Any]:
        info: dict[str, Any] = {
            "title": getattr(entity, "title", None),
            "username": getattr(entity, "username", None),
            "slowmode_seconds": 0,
            "can_send_messages": 1,
            "permission_note": "Có thể gửi tin",
            "members_count": None,
            "rights": {},
        }
        if isinstance(entity, (types.ChatForbidden, types.ChannelForbidden)):
            info.update(can_send_messages=0, permission_note="Đã bị xoá khỏi nhóm / nhóm bị cấm")
            return info

        if isinstance(entity, types.Channel):
            full = await client(functions.channels.GetFullChannelRequest(entity))
            for chat in full.chats:
                if chat.id == entity.id:
                    entity = chat
            raw_slow = int(getattr(full.full_chat, "slowmode_seconds", 0) or 0)
            info["members_count"] = getattr(full.full_chat, "participants_count", None)
            is_admin = bool(entity.creator or entity.admin_rights)
            info["rights"] = {
                "default_banned_rights": _rights_dict(entity.default_banned_rights),
                "my_banned_rights": _rights_dict(entity.banned_rights),
                "is_admin": is_admin,
                "raw_slowmode_seconds": raw_slow,
                "broadcast": bool(entity.broadcast),
            }
            info["slowmode_seconds"] = 0 if is_admin else raw_slow
            if entity.left:
                info.update(can_send_messages=0, permission_note="Tài khoản chưa tham gia / đã rời nhóm")
            elif entity.broadcast and not (
                entity.creator or (entity.admin_rights and entity.admin_rights.post_messages)
            ):
                info.update(can_send_messages=0, permission_note="Kênh broadcast: chỉ admin được đăng")
            elif not is_admin and _blocks_text(entity.default_banned_rights, check_until=False):
                info.update(can_send_messages=0, permission_note="Nhóm đang khoá gửi tin cho thành viên")
            elif not is_admin and _blocks_text(entity.banned_rights, check_until=True):
                info.update(can_send_messages=0, permission_note="Tài khoản bị admin hạn chế gửi tin")
            elif raw_slow and not is_admin:
                info["permission_note"] = f"Slow Mode {raw_slow}s"
            return info

        if isinstance(entity, types.Chat):
            full = await client(functions.messages.GetFullChatRequest(entity.id))
            for chat in full.chats:
                if chat.id == entity.id:
                    entity = chat
            info["members_count"] = getattr(entity, "participants_count", None)
            is_admin = bool(entity.creator or entity.admin_rights)
            info["rights"] = {
                "default_banned_rights": _rights_dict(entity.default_banned_rights),
                "is_admin": is_admin,
            }
            if entity.deactivated:
                info.update(can_send_messages=0, permission_note="Nhóm đã bị nâng cấp/vô hiệu hoá")
            elif entity.left:
                info.update(can_send_messages=0, permission_note="Tài khoản đã rời nhóm")
            elif not is_admin and _blocks_text(entity.default_banned_rights, check_until=False):
                info.update(can_send_messages=0, permission_note="Nhóm đang khoá gửi tin cho thành viên")
            return info

        raise GroupError("Đối tượng không phải nhóm/kênh")

    # ----------------------------------------------------------------- CRUD
    async def list_account_dialogs(self, account_id: int) -> list[dict[str, Any]]:
        """Liệt kê mọi nhóm (và kênh tài khoản được đăng) mà tài khoản đang tham gia trên Telegram."""
        acc = await self.db.get_account(account_id)
        if not acc:
            raise GroupError("Tài khoản không tồn tại")
        try:
            async with self.accounts.lock(account_id):
                client = await self.accounts.get_client(account_id)
                dialogs = await client.get_dialogs(limit=1000, ignore_migrated=True)
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, context="Lấy danh sách nhóm của tài khoản")
            raise GroupError(f"Lỗi Telegram: {exc}") from exc
        except AccountError as exc:
            raise GroupError(str(exc)) from exc
        existing = {r["tg_chat_id"]: r for r in await self.db.fetchall(
            "SELECT id, tg_chat_id, account_id FROM groups")}
        out: list[dict[str, Any]] = []
        member_of: set[int] = set()
        for d in dialogs:
            e = d.entity
            if isinstance(e, types.Chat):
                if e.deactivated or getattr(e, "left", False):
                    continue
                kind = "group"
            elif isinstance(e, types.Channel):
                if e.left:
                    continue
                if e.megagroup or e.gigagroup:
                    kind = "supergroup"
                elif e.creator or (e.admin_rights and e.admin_rights.post_messages):
                    kind = "channel"  # kênh: chỉ lấy kênh tài khoản có quyền đăng
                else:
                    continue
            else:
                continue
            peer_id = utils.get_peer_id(e)
            ex = existing.get(peer_id)
            if ex:
                member_of.add(int(ex["id"]))
            out.append({
                "peer_id": peer_id,
                "title": d.name or getattr(e, "title", "") or str(peer_id),
                "username": getattr(e, "username", None),
                "kind": kind,
                "members": getattr(e, "participants_count", None),
                "group_id": ex["id"] if ex else None,
                "group_account_id": ex["account_id"] if ex else None,
            })
        # Ghi nhận tài khoản đang ở những nhóm đã có trong phần mềm (để Lịch gửi dùng tài khoản này gửi được).
        for gid in member_of:
            await self.db.update("INSERT OR IGNORE INTO account_groups(account_id, group_id) VALUES (?,?)", (account_id, gid))
        stale = await self.db.fetchall(
            "SELECT ag.group_id FROM account_groups ag JOIN groups g ON g.id = ag.group_id "
            "WHERE ag.account_id=? AND COALESCE(g.account_id, 0) <> ?", (account_id, account_id))
        for r in stale:
            if int(r["group_id"]) not in member_of:  # tài khoản đã rời nhóm
                await self.db.update("DELETE FROM account_groups WHERE account_id=? AND group_id=?", (account_id, r["group_id"]))
        if member_of or stale:
            await hub.broadcast("group", {})
        return out

    # ------------------------------------------------------------ chủ đề (Topics) của nhóm Forum
    async def fetch_topics(self, client: TelegramClient, entity: Any, group_id: int | None = None) -> list[dict[str, Any]]:
        """Đọc TOÀN BỘ chủ đề của nhóm Forum (id, title, closed, hidden); lưu vào group_topics nếu có group_id."""
        if not getattr(entity, "forum", False):
            return []
        topics: dict[int, dict[str, Any]] = {}
        offset_date, offset_id, offset_topic = None, 0, 0
        for _ in range(10):  # tối đa ~1000 chủ đề
            res = await client(functions.messages.GetForumTopicsRequest(
                peer=entity, offset_date=offset_date, offset_id=offset_id, offset_topic=offset_topic, limit=100))
            page = [t for t in getattr(res, "topics", []) if isinstance(t, types.ForumTopic)]
            for t in page:
                topics[int(t.id)] = {"topic_id": int(t.id), "title": t.title or f"#{t.id}",
                                     "closed": 1 if t.closed else 0, "hidden": 1 if t.hidden else 0}
            raw = getattr(res, "topics", [])
            if len(raw) < 100 or not page:
                break
            last = page[-1]
            if (offset_topic, offset_id) == (int(last.id), int(last.top_message)):
                break
            offset_date, offset_id, offset_topic = last.date, int(last.top_message), int(last.id)
        if 1 not in topics:
            topics[1] = {"topic_id": 1, "title": "General", "closed": 0, "hidden": 0}
        rows = sorted(topics.values(), key=lambda r: (r["topic_id"] != 1, r["title"].lower()))
        if group_id is not None:
            await self.save_topics(group_id, rows)
        return rows

    async def save_topics(self, group_id: int, rows: list[dict[str, Any]]) -> None:
        now = now_str()
        for r in rows:
            await self.db.update(
                "INSERT INTO group_topics(group_id, topic_id, title, closed, hidden, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(group_id, topic_id) DO UPDATE SET title=excluded.title, closed=excluded.closed, "
                "hidden=excluded.hidden, updated_at=excluded.updated_at",
                (group_id, r["topic_id"], r["title"], r["closed"], r["hidden"], now))
        keep = [r["topic_id"] for r in rows]
        await self.db.update(
            f"DELETE FROM group_topics WHERE group_id=? AND topic_id NOT IN ({','.join('?' * len(keep))})",
            (group_id, *keep))
        await self.db.update("UPDATE groups SET is_forum=1 WHERE id=?", (group_id,))
        # Cập nhật lại tên chủ đề đang chọn (nếu admin đổi tên).
        await self.db.update(
            "UPDATE groups SET topic_title=(SELECT title FROM group_topics t WHERE t.group_id=groups.id "
            "AND t.topic_id=groups.topic_id) WHERE id=? AND topic_id IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM group_topics t WHERE t.group_id=groups.id AND t.topic_id=groups.topic_id)",
            (group_id,))

    async def list_topics(self, group_id: int) -> list[dict[str, Any]]:
        return await self.db.fetchall(
            "SELECT topic_id, title, closed, hidden, updated_at FROM group_topics WHERE group_id=? "
            "ORDER BY topic_id<>1, LOWER(title)", (group_id,))

    async def refresh_group_topics(self, group_id: int, account_id: int | None = None) -> list[dict[str, Any]]:
        """Tải lại danh sách chủ đề từ Telegram (dùng tài khoản phụ trách hoặc tài khoản chỉ định)."""
        group = await self.db.get_group(group_id)
        if not group:
            raise GroupError("Nhóm không tồn tại")
        account_id = account_id or group.get("account_id")
        if not account_id:
            raise GroupError("Nhóm chưa được gán tài khoản phụ trách")
        try:
            async with self.accounts.lock(int(account_id)):
                client = await self.accounts.get_client(int(account_id))
                entity = await self.resolve_entity(client, group)
                if not getattr(entity, "forum", False):
                    await self.db.update("UPDATE groups SET is_forum=0 WHERE id=?", (group_id,))
                    raise GroupError("Nhóm này không chia Chủ đề (không phải nhóm Forum)")
                rows = await self.fetch_topics(client, entity, group_id)
        except errors.RPCError as exc:
            raise GroupError(f"Lỗi Telegram khi đọc danh sách chủ đề: {exc}") from exc
        except AccountError as exc:
            raise GroupError(str(exc)) from exc
        await hub.broadcast("group", {"id": group_id})
        return rows

    async def set_group_topic(self, group_id: int, topic_id: Any) -> dict[str, Any]:
        """Chọn chủ đề mặc định của nhóm (AI đọc/trả lời + Lịch gửi). 0/1/None = General."""
        group = await self.db.get_group(group_id)
        if not group:
            raise GroupError("Nhóm không tồn tại")
        tid = int(topic_id or 0)
        if tid <= 1:
            await self.db.update_fields("groups", group_id, {"topic_id": None, "topic_title": "General"})
        else:
            t = await self.db.fetchone("SELECT title, closed FROM group_topics WHERE group_id=? AND topic_id=?",
                                       (group_id, tid))
            if not t:
                raise GroupError("Chủ đề không có trong danh sách — bấm «Tải lại chủ đề» rồi chọn lại")
            await self.db.update_fields("groups", group_id, {"topic_id": tid, "topic_title": t["title"]})
        await log_activity(self.db, "GROUP_TOPIC", group_id=group_id, status="SET",
                           detail=f"Chọn chủ đề đăng: {'General' if tid <= 1 else tid}")
        await hub.broadcast("group", {"id": group_id})
        result = await self.get_group_full(group_id)
        assert result is not None
        return result

    async def mark_topic(self, group_id: int, topic_id: int | None, code: str) -> None:
        """Telegram báo chủ đề đóng / bị xoá → ghi nhận vào DB để giao diện cảnh báo, không chọn nhầm."""
        tid = int(topic_id or 1)
        if code == "TOPIC_CLOSED":
            n = await self.db.update(
                "UPDATE group_topics SET closed=1, updated_at=? WHERE group_id=? AND topic_id=?",
                (now_str(), group_id, tid))
            if not n:
                await self.db.update(
                    "INSERT OR IGNORE INTO group_topics(group_id, topic_id, title, closed, hidden, updated_at) "
                    "VALUES (?,?,?,1,0,?)", (group_id, tid, "General" if tid == 1 else f"#{tid}", now_str()))
        else:
            await self.db.update("DELETE FROM group_topics WHERE group_id=? AND topic_id=?", (group_id, tid))
        await hub.broadcast("group", {"id": group_id})

    async def _resolve_topic(self, client: TelegramClient, entity: Any, chat_ref: str) -> tuple[int | None, str | None]:
        """Link dạng t.me/nhom/<số> vào nhóm có Chủ đề → tìm chủ đề (topic) tương ứng.

        <số> có thể là id chủ đề (t.me/nhom/123) hoặc id 1 tin nằm trong chủ đề (t.me/nhom/123/456 hoặc link tin).
        """
        nums = topic_numbers(chat_ref)
        if not getattr(entity, "forum", False):
            return None, None
        if not nums:
            return None, "General"  # nhóm có Chủ đề nhưng chưa chọn chủ đề → đăng vào General
        first, second = nums
        topic_id = first
        if second is None:
            try:
                msg = await client.get_messages(entity, ids=first)
            except errors.RPCError:
                msg = None
            if msg is not None:
                action = getattr(msg, "action", None)
                rt = getattr(msg, "reply_to", None)
                if isinstance(action, types.MessageActionTopicCreate):
                    topic_id = first
                elif rt is not None and getattr(rt, "forum_topic", False):
                    topic_id = rt.reply_to_top_id or rt.reply_to_msg_id
        if topic_id == 1:  # chủ đề "General" = gửi bình thường
            return None, "General"
        title = None
        try:
            res = await client(functions.messages.GetForumTopicsByIDRequest(peer=entity, topics=[topic_id]))
            for t in getattr(res, "topics", []):
                if getattr(t, "id", None) == topic_id:
                    title = getattr(t, "title", None)
        except errors.RPCError:
            title = None
        if not title:
            raise GroupError(f"Không tìm thấy chủ đề #{topic_id} trong nhóm này (kiểm tra lại link chủ đề)")
        return int(topic_id), title

    async def add_group(
        self,
        chat_ref: str,
        account_id: int,
        tag: str | None = None,
        join: bool = False,
        auto_mode: bool = False,
        daily_limit: int | None = None,
    ) -> dict[str, Any]:
        acc = await self.db.get_account(account_id)
        if not acc:
            raise GroupError("Tài khoản phụ trách không tồn tại")
        try:
            async with self.accounts.lock(account_id):
                client = await self.accounts.get_client(account_id)
                entity = await self._resolve_new(client, chat_ref, join)
                perms = await self.read_permissions(client, entity)
                topic_id, topic_title = await self._resolve_topic(client, entity, chat_ref)
                topics: list[dict[str, Any]] = []
                if getattr(entity, "forum", False):
                    try:
                        topics = await self.fetch_topics(client, entity)
                    except errors.RPCError as exc:  # danh sách chủ đề là phụ, không chặn việc thêm nhóm
                        logger.warning("Không đọc được danh sách chủ đề %s: %s", chat_ref, exc)
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, context=f"Thêm nhóm {chat_ref}")
            raise GroupError(f"Lỗi Telegram: {exc}") from exc
        except AccountError as exc:
            raise GroupError(str(exc)) from exc

        tg_chat_id = utils.get_peer_id(entity)
        existing = await self.db.fetchone(
            "SELECT id, chat_ref, tag, auto_mode, daily_limit, topic_id, topic_title FROM groups WHERE tg_chat_id=?",
            (tg_chat_id,))
        fields = {
            "chat_ref": chat_ref.strip(),
            "title": perms["title"],
            "username": perms["username"],
            "tag": (tag or "").strip() or None,
            "account_id": account_id,
            "members_count": perms["members_count"],
            "slowmode_seconds": perms["slowmode_seconds"],
            "can_send_messages": perms["can_send_messages"],
            "permission_note": perms["permission_note"],
            "banned_rights_json": json.dumps(perms["rights"], ensure_ascii=False, default=str),
            "auto_mode": 1 if auto_mode else 0,
            "daily_limit": daily_limit,
            "last_inspected_at": now_str(),
            "topic_id": topic_id,
            "topic_title": topic_title,
            "is_forum": 1 if getattr(entity, "forum", False) else 0,
        }
        if existing:
            group_id = existing["id"]
            # Thêm lại nhóm đã có bằng @username / ID (VD "Lấy nhóm từ tài khoản", thêm hàng loạt) mà KHÔNG kèm
            # link chủ đề → giữ nguyên chủ đề đã chọn trước đó (không tự quay về General) và link chủ đề cũ.
            if not topic_numbers(chat_ref) and existing["topic_id"]:
                fields.update(topic_id=existing["topic_id"], topic_title=existing["topic_title"],
                              chat_ref=existing["chat_ref"])
            # Không ghi đè tag / giới hạn / chế độ tự động đã đặt khi lần thêm lại không chỉ định.
            if not fields["tag"]:
                fields["tag"] = existing["tag"]
            if daily_limit is None:
                fields["daily_limit"] = existing["daily_limit"]
            if not auto_mode:
                fields["auto_mode"] = existing["auto_mode"]
            await self.db.update_fields("groups", group_id, fields)
        else:
            columns = ", ".join(["tg_chat_id", "next_check_at", "created_at", *fields.keys()])
            placeholders = ", ".join("?" for _ in range(len(fields) + 3))
            group_id = await self.db.insert(
                f"INSERT INTO groups({columns}) VALUES ({placeholders})",
                [tg_chat_id, shift_str(random.uniform(60, 300)), now_str(), *fields.values()],
            )
        await self.db.update("INSERT OR IGNORE INTO account_groups(account_id, group_id) VALUES (?,?)", (account_id, group_id))
        if topics:
            await self.save_topics(group_id, topics)
        await log_activity(
            self.db, "ADD_GROUP", account_id=account_id, group_id=group_id, status="OK",
            detail=f"{perms['title']} | {perms['permission_note']}",
        )
        await hub.broadcast("group", {"id": group_id})
        group = await self.get_group_full(group_id)
        assert group is not None
        return group

    async def sync_permissions(
        self, client: TelegramClient, entity: Any, group: dict[str, Any], *, source: str = "auto"
    ) -> dict[str, Any]:
        """Đọc lại quyền nhóm (ChatBannedRights, Slow Mode), cập nhật SQLite và phát hiện thay đổi.

        - SlowMode bật/đổi, khoá send_messages, tắt embed_links → cập nhật cờ trong bảng groups + ghi log.
        - Nhóm khoá gửi tin hoàn toàn → tạm dừng (PAUSED) riêng nhóm này để không gửi request thừa.
        - Nhóm mở lại quyền → tự gỡ tạm dừng do đồng bộ quyền đặt trước đó.
        Ném RPCError để caller chuyển cho Circuit Breaker.
        """
        group_id = int(group["id"])
        perms = await self.read_permissions(client, entity)
        rights_json = json.dumps(perms["rights"], ensure_ascii=False, default=str)
        known = bool(group.get("last_inspected_at"))  # đã từng đọc quyền → mới so sánh thay đổi
        old_slow, new_slow = int(group.get("slowmode_seconds") or 0), int(perms["slowmode_seconds"] or 0)
        old_send, new_send = bool(group.get("can_send_messages")), bool(perms["can_send_messages"])
        old_links = links_allowed_by_rights(group.get("banned_rights_json"))
        new_links = links_allowed_by_rights(rights_json)

        changes: list[str] = []
        if known:
            if old_slow != new_slow:
                changes.append(f"Slow Mode {old_slow}s → {new_slow}s" if new_slow else f"Tắt Slow Mode (trước {old_slow}s)")
            if old_send != new_send:
                changes.append("Mở lại quyền gửi tin" if new_send else f"Khoá gửi tin: {perms['permission_note']}")
            if old_links != new_links and new_send:
                changes.append("Cho phép gửi link (embed_links)" if new_links else "Tắt quyền gửi link (embed_links)")

        fields: dict[str, Any] = {
            "title": perms["title"] or group.get("title"),
            "username": perms["username"],
            "members_count": perms["members_count"],
            "slowmode_seconds": new_slow,
            "can_send_messages": int(new_send),
            "permission_note": perms["permission_note"],
            "banned_rights_json": rights_json,
            "last_inspected_at": now_str(),
        }
        reason = str(group.get("pause_reason") or "")
        if not new_send:
            if group.get("paused_until") != FOREVER:
                fields.update(paused_until=FOREVER, pause_reason=AUTO_PERM_PAUSE)
        elif reason and (reason == AUTO_PERM_PAUSE or "Forbidden" in reason):
            fields.update(paused_until=None, pause_reason=None)
        await self.db.update_fields("groups", group_id, fields)

        if changes:
            locked = old_send and not new_send
            await log_activity(
                self.db, "PERMISSION_SYNC", level="WARNING" if locked or not new_links else "INFO",
                account_id=group.get("account_id"), group_id=group_id,
                status="LOCKED" if locked else ("CAN_SEND" if new_send else "READ_ONLY"),
                detail=f"[{source}] " + "; ".join(changes)
                       + (" → đã tạm dừng nhóm" if locked else ""),
            )
            if old_send != new_send:
                title = html.escape(fields["title"] or group.get("chat_ref") or str(group_id))
                _fire_and_forget(self.breaker.notifier.send(
                    ("🔒" if locked else "🔓") + f" <b>Quyền nhóm thay đổi</b>: {title}\n"
                    + html.escape("; ".join(changes))
                    + ("\nĐã tạm dừng nhóm, hệ thống sẽ tự kiểm tra lại định kỳ." if locked else "")
                ))
        await hub.broadcast("group", {"id": group_id})
        return {"perms": perms, "changes": changes, "can_send": new_send, "links_allowed": new_links}

    async def inspect_group(self, group_id: int, source: str = "manual") -> dict[str, Any]:
        group = await self.db.get_group(group_id)
        if not group:
            raise GroupError("Nhóm không tồn tại")
        if not group.get("account_id"):
            raise GroupError("Nhóm chưa được gán tài khoản phụ trách")
        account_id = int(group["account_id"])
        try:
            async with self.accounts.lock(account_id):
                client = await self.accounts.get_client(account_id, retry=(source != "manual"))
                entity = await self.resolve_entity(client, group)
                synced = await self.sync_permissions(client, entity, group, source=source)
                if getattr(entity, "forum", False):
                    try:
                        await self.fetch_topics(client, entity, group_id)
                    except errors.RPCError as exc:
                        logger.warning("Không đọc được danh sách chủ đề nhóm %s: %s", group_id, exc)
                elif group.get("is_forum"):
                    await self.db.update("UPDATE groups SET is_forum=0 WHERE id=?", (group_id,))
        except errors.RPCError as exc:
            await self.breaker.handle(exc, account_id=account_id, group_id=group_id, context="Kiểm tra quyền nhóm")
            raise GroupError(f"Lỗi Telegram: {exc}") from exc
        except AccountError as exc:
            raise GroupError(str(exc)) from exc

        perms = synced["perms"]
        if source == "manual":
            await log_activity(
                self.db, "INSPECT_GROUP", account_id=account_id, group_id=group_id,
                status="CAN_SEND" if perms["can_send_messages"] else "READ_ONLY",
                detail=perms["permission_note"],
            )
        result = await self.get_group_full(group_id)
        assert result is not None
        return result

    async def inspect_all(self) -> list[dict[str, Any]]:
        results = []
        for group in await self.db.fetchall("SELECT id FROM groups WHERE account_id IS NOT NULL"):
            try:
                g = await self.inspect_group(group["id"])
                results.append({"id": group["id"], "ok": True, "note": g.get("permission_note")})
            except GroupError as exc:
                results.append({"id": group["id"], "ok": False, "error": str(exc)})
            await asyncio.sleep(random.uniform(1.5, 4))
        return results

    async def update_group(self, group_id: int, data: dict[str, Any]) -> dict[str, Any]:
        allowed = {"tag", "account_id", "auto_mode", "enabled", "daily_limit"}
        fields = {k: v for k, v in data.items() if k in allowed}
        if "account_id" in fields:
            if fields["account_id"] in ("", None):
                fields["account_id"] = None
            else:
                fields["account_id"] = int(fields["account_id"])
                if not await self.db.get_account(fields["account_id"]):
                    raise GroupError("Tài khoản không tồn tại")
        for key in ("auto_mode", "enabled"):
            if key in fields:
                fields[key] = 1 if fields[key] in (True, 1, "1", "true", "on") else 0
        if "daily_limit" in fields:
            fields["daily_limit"] = int(fields["daily_limit"]) if str(fields["daily_limit"]).strip() not in ("", "None") else None
        if "tag" in fields:
            fields["tag"] = (fields["tag"] or "").strip() or None
        await self.db.update_fields("groups", group_id, fields)
        await hub.broadcast("group", {"id": group_id})
        group = await self.get_group_full(group_id)
        if not group:
            raise GroupError("Nhóm không tồn tại")
        return group

    async def delete_group(self, group_id: int, leave: bool = False) -> None:
        group = await self.db.get_group(group_id)
        if not group:
            return
        if leave and group.get("account_id"):
            try:
                client = await self.accounts.get_client(int(group["account_id"]))
                entity = await self.resolve_entity(client, group)
                await client.delete_dialog(entity)
            except (AccountError, GroupError, errors.RPCError) as exc:
                logger.warning("Không rời được nhóm %s: %s", group_id, exc)
        await self.db.update("DELETE FROM group_topics WHERE group_id=?", (group_id,))
        await self.db.update("DELETE FROM groups WHERE id=?", (group_id,))
        await log_activity(self.db, "DELETE_GROUP", status="DELETED",
                           detail=f"Xoá nhóm {group.get('title') or group['chat_ref']}")
        await hub.broadcast("group", {"id": group_id, "deleted": True})
