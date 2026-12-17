"""AI Engine: phân tích ngữ cảnh hội thoại & soạn gợi ý trả lời bằng Google Gemini (Structured Output)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, Field, ValidationError

from database import Database

logger = logging.getLogger("crm.ai")


class ReplyAction(str, Enum):
    QUOTE_REPLY = "QUOTE_REPLY"
    GENERAL_CHAT = "GENERAL_CHAT"
    SKIP = "SKIP"


class AIDecision(BaseModel):
    action: ReplyAction = Field(description="QUOTE_REPLY, GENERAL_CHAT hoặc SKIP")
    topic_summary: str = Field(description="Tóm tắt ngắn chủ đề đang thảo luận (1-2 câu)")
    target_message_id: Optional[int] = Field(
        default=None, description="id tin nhắn cần trả lời đích danh (chỉ khi QUOTE_REPLY), ngược lại null"
    )
    reply_text: str = Field(description="Nội dung trả lời; chuỗi rỗng nếu SKIP")
    reaction_emoji: Optional[str] = Field(
        default=None,
        description="Một emoji để thả lên tin nhắn hữu ích của thành viên khác (chỉ chọn trong danh sách cho phép), "
                    "hoặc null nếu không có tin nào đáng thả",
    )
    reaction_target_id: Optional[int] = Field(
        default=None, description="id tin nhắn sẽ thả reaction_emoji (không phải tin [CỦA TÔI]), hoặc null"
    )


@dataclass
class ChatMessage:
    id: int
    sender_name: str
    sender_username: str | None
    text: str
    reply_to: int | None
    date: str
    is_self: bool


class AIError(Exception):
    pass


class AIQuotaError(AIError):
    """Gemini báo hết hạn mức (429 RESOURCE_EXHAUSTED). retry_after = số giây nên chờ."""

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _fmt_wait(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, m = divmod(seconds // 60, 60)
    return f"{h} giờ {m} phút" if h else (f"{m} phút" if m else f"{seconds} giây")


def _quota_error(exc: Exception) -> AIQuotaError | None:
    """Nhận diện lỗi hết hạn mức và đọc thời gian chờ Gemini gợi ý."""
    text = str(exc)
    if getattr(exc, "code", None) != 429 and "RESOURCE_EXHAUSTED" not in text:
        return None
    wait = 60.0
    m = re.search(r"retryDelay'?\"?:\s*'?\"?(\d+(?:\.\d+)?)s", text)
    if m:
        wait = float(m.group(1))
    else:
        m = re.search(r"retry in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", text)
        if m:
            parts = dict((u, float(v)) for v, u in re.findall(r"([\d.]+)([hms])", m.group(1)))
            wait = parts.get("h", 0) * 3600 + parts.get("m", 0) * 60 + parts.get("s", 0) or 60.0
    per_day = "PerDay" in text or "per day" in text.lower()
    if per_day:
        msg = f"Gemini đã hết lượt miễn phí trong ngày. AI tự tạm dừng, dùng lại sau khoảng {_fmt_wait(wait)}."
    else:
        msg = f"Gemini báo gọi quá nhanh (hết hạn mức theo phút). AI tạm dừng khoảng {_fmt_wait(wait)}."
    lim = re.search(r"limit:\s*(\d+)", text)
    if lim and per_day:
        msg += f" (Gói hiện tại: {lim.group(1)} lượt/ngày — nâng cấp gói trả phí ở Google AI Studio để dùng nhiều hơn.)"
    return AIQuotaError(msg, wait + 30)


HARD_RULES = """
=== QUY TẮC BẮT BUỘC (hệ thống) ===
1. Đọc kỹ tin nhắn ghim và cây trả lời (reply_to) để hiểu đúng luồng hội thoại. Ưu tiên tìm CÂU HỎI hoặc
   chủ đề thảo luận THỰC TẾ của các thành viên khác (đặc biệt tin [MỚI]) để trả lời đúng trọng tâm.
2. Chỉ hỗ trợ các câu hỏi/nhu cầu thuộc DANH SÁCH CHỦ ĐỀ HỖ TRỢ (nếu danh sách trống: mọi câu hỏi chuyên môn liên quan tới sản phẩm/dịch vụ của doanh nghiệp).
3. Nếu hội thoại thuộc CHỦ ĐỀ BỎ QUA, là chuyện phiếm, tranh cãi, chính trị, hoặc câu hỏi đã được người khác trả lời đầy đủ → action = "SKIP".
4. Không bao giờ trả lời tin nhắn được đánh dấu [CỦA TÔI] (đó là tin do chính tài khoản này gửi). Không lặp lại ý mình đã nói.
5. Không chèn mã giới thiệu, lời mời inbox/nhắn riêng hay nội dung quảng cáo. Quy tắc về đường link: xem mục
   CHÍNH SÁCH LINK bên dưới (bắt buộc tuân thủ).
6. Không bịa đặt thông tin, giá cả, chính sách. Nếu không chắc chắn → "SKIP".
7. QUOTE_REPLY: khi có một câu hỏi cụ thể của một người → target_message_id = id của tin nhắn đó (phải là id có trong danh sách).
   GENERAL_CHAT: khi nhiều người cùng hỏi một vấn đề, trả lời chung cho cả nhóm → target_message_id = null.
8. reply_text viết đúng ngôn ngữ chủ đạo của nhóm, ngắn gọn, giọng thân thiện tự nhiên như một thành viên có kinh
   nghiệm trong cộng đồng (không văn mẫu, không giọng quảng cáo); không dùng markdown, không ký tên.
9. REACTION: độc lập với action (kể cả khi SKIP). Nếu có một tin của thành viên KHÁC thật sự hữu ích (chia sẻ kinh
   nghiệm, câu trả lời đúng cho người khác, lời cảm ơn/thông báo tích cực) → reaction_target_id = id tin đó và
   reaction_emoji = MỘT emoji trong DANH SÁCH EMOJI ĐƯỢC PHÉP phù hợp nội dung. Không thả lên tin [CỦA TÔI], tin
   tiêu cực, tranh cãi, spam/quảng cáo. Không có tin phù hợp → cả hai = null.
10. Trả về DUY NHẤT một JSON đúng schema.
"""

LINKS_ALLOWED_RULE = """
=== CHÍNH SÁCH LINK CỦA NHÓM: ĐƯỢC PHÉP CHIA SẺ LINK ===
- Giải đáp câu hỏi một cách tự nhiên trước. Nếu câu trả lời có ích khi kèm tài liệu, khéo léo đính kèm ĐÚNG link
  tham khảo sau ở CUỐI câu trả lời (dạng "chi tiết/hướng dẫn tham khảo thêm: <link>"), viết nguyên văn, không rút gọn:
  {url}
- Chỉ được dùng đúng link trên; KHÔNG chèn bất kỳ URL/tên miền nào khác.
"""

LINKS_ALLOWED_NO_URL_RULE = """
=== CHÍNH SÁCH LINK CỦA NHÓM ===
- Không có link tham khảo được cấu hình → KHÔNG chèn bất kỳ URL hay tên miền nào; chỉ trả lời bằng văn bản.
"""

LINKS_FORBIDDEN_RULE = """
=== CHÍNH SÁCH LINK CỦA NHÓM: CẤM GỬI LINK ===
- Nhóm hạn chế gửi link: CHỈ trả lời thuần văn bản (chia sẻ kinh nghiệm, giải đáp trực tiếp vấn đề).
- TUYỆT ĐỐI KHÔNG chèn URL, tên miền (kể cả viết tách/ẩn như "abc chấm com"), username kênh, hay gợi ý
  "xem link/website" để tránh vi phạm nội quy và bị xoá tin.
"""

URL_RE = re.compile(
    r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|"
    r"\b[\w-]+\.(?:com|net|org|io|vn|xyz|me|app|link|info|biz|co|top|site|online|club|shop)(?:/\S*)?\b)",
    re.IGNORECASE,
)


def parse_emojis(raw: str | None) -> list[str]:
    """Danh sách emoji cho phép (phân tách bằng dấu phẩy/khoảng trắng/xuống dòng)."""
    if not raw:
        return []
    return [p.strip() for p in re.split(r"[\s,;]+", raw) if p.strip()]


def parse_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[\n,;]+", raw)
    return [p.strip() for p in parts if p.strip()]


def strip_links(text: str, keep_url: str | None = None) -> str:
    """Xoá mọi URL/tên miền khỏi text; nếu có keep_url thì giữ nguyên các lần xuất hiện của đúng link đó."""
    placeholder = "\x00REFURL\x00"
    if keep_url:
        text = text.replace(keep_url, placeholder)
    cleaned = URL_RE.sub("", text)
    if keep_url:
        cleaned = cleaned.replace(placeholder, keep_url)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class AIEngine:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._client: genai.Client | None = None
        self._client_key = ""
        self.quota_until: datetime | None = None  # Gemini hết hạn mức → không gọi API tới mốc này
        self.quota_message = ""

    def quota_paused(self) -> bool:
        return self.quota_until is not None and datetime.now() < self.quota_until

    def _check_quota(self) -> None:
        if self.quota_paused():
            left = (self.quota_until - datetime.now()).total_seconds()  # type: ignore[operator]
            raise AIQuotaError(self.quota_message or f"AI đang tạm dừng do hết hạn mức Gemini, còn {_fmt_wait(left)}", left)

    def _on_quota(self, err: AIQuotaError) -> AIQuotaError:
        self.quota_until = datetime.now() + timedelta(seconds=err.retry_after)
        self.quota_message = str(err)
        return err

    async def _get_client(self) -> genai.Client:
        key = (await self.db.get_setting("GEMINI_API_KEY")).strip()
        if not key:
            raise AIError("Chưa cấu hình GEMINI_API_KEY trong tab Cài đặt")
        if self._client is None or key != self._client_key:
            self._client = genai.Client(api_key=key)
            self._client_key = key
            self.quota_until = None  # đổi API key → bỏ tạm dừng do hết hạn mức
        return self._client

    @staticmethod
    def build_prompt(
        *,
        group_title: str,
        group_tag: str | None,
        pinned_text: str | None,
        messages: list[ChatMessage],
        whitelist: list[str],
        blacklist: list[str],
        new_since_id: int,
        allow_links: bool = False,
        reference_url: str | None = None,
        reaction_emojis: list[str] | None = None,
    ) -> str:
        lines: list[str] = []
        lines.append(f"NHÓM: {group_title}")
        if allow_links and reference_url:
            lines.append(f"CHÍNH SÁCH LINK: allow_links=true | reference_url={reference_url}")
        elif allow_links:
            lines.append("CHÍNH SÁCH LINK: allow_links=true | reference_url=(không có) → không chèn link")
        else:
            lines.append("CHÍNH SÁCH LINK: allow_links=false → chỉ trả lời thuần văn bản, không URL/tên miền")
        lines.append(
            "DANH SÁCH EMOJI ĐƯỢC PHÉP (reaction): "
            + (" ".join(reaction_emojis) if reaction_emojis else "(không thả reaction → null)")
        )
        if group_tag:
            lines.append(f"PHÂN LOẠI NHÓM: {group_tag}")
        lines.append(
            "CHỦ ĐỀ HỖ TRỢ (whitelist): " + ("; ".join(whitelist) if whitelist else "(trống - mọi câu hỏi chuyên môn)")
        )
        lines.append("CHỦ ĐỀ BỎ QUA (blacklist): " + ("; ".join(blacklist) if blacklist else "(không có)"))
        lines.append("")
        lines.append("TIN NHẮN GHIM:")
        lines.append((pinned_text or "(không có)")[:1500])
        lines.append("")
        lines.append(
            f"LỊCH SỬ HỘI THOẠI (cũ → mới). Tin có id > {new_since_id} là tin MỚI kể từ lần kiểm tra trước; "
            "ưu tiên xử lý tin mới."
        )
        for m in messages:
            sender = m.sender_name + (f" (@{m.sender_username})" if m.sender_username else "")
            marker = " [CỦA TÔI]" if m.is_self else ""
            new_marker = " [MỚI]" if m.id > new_since_id and not m.is_self else ""
            reply = f" ↳trả lời #{m.reply_to}" if m.reply_to else ""
            text = m.text.replace("\n", " ⏎ ")[:800]
            lines.append(f"[#{m.id}] {m.date} | {sender}{marker}{new_marker}{reply}: {text}")
        lines.append("")
        lines.append("Hãy phân tích và trả về JSON theo schema.")
        return "\n".join(lines)

    async def analyze(
        self,
        *,
        group_title: str,
        group_tag: str | None,
        pinned_text: str | None,
        messages: list[ChatMessage],
        new_since_id: int,
        override_system_prompt: str | None = None,
        override_whitelist: str | None = None,
        override_blacklist: str | None = None,
        allow_links: bool = False,
        reference_url: str | None = None,
        reaction_emojis: list[str] | None = None,
    ) -> AIDecision:
        settings = await self.db.get_settings()
        # Ưu tiên cấu hình riêng của nhóm (nếu có), ngược lại dùng cấu hình chung.
        whitelist = parse_keywords(
            override_whitelist if override_whitelist and override_whitelist.strip()
            else settings.get("TOPIC_WHITELIST")
        )
        blacklist = parse_keywords(
            override_blacklist if override_blacklist and override_blacklist.strip()
            else settings.get("TOPIC_BLACKLIST")
        )
        system_prompt = (
            override_system_prompt if override_system_prompt and override_system_prompt.strip()
            else settings.get("SYSTEM_PROMPT")
        ) or ""
        model = (settings.get("GEMINI_MODEL") or "gemini-3.5-flash").strip()
        try:
            temperature = float(settings.get("AI_TEMPERATURE") or 0.4)
        except ValueError:
            temperature = 0.4

        prompt = self.build_prompt(
            group_title=group_title,
            group_tag=group_tag,
            pinned_text=pinned_text,
            messages=messages,
            whitelist=whitelist,
            blacklist=blacklist,
            new_since_id=new_since_id,
            allow_links=allow_links,
            reference_url=reference_url,
            reaction_emojis=reaction_emojis,
        )
        reference_url = (reference_url or "").strip() or None
        if allow_links and reference_url:
            link_rule = LINKS_ALLOWED_RULE.format(url=reference_url)
        elif allow_links:
            link_rule = LINKS_ALLOWED_NO_URL_RULE
        else:
            link_rule = LINKS_FORBIDDEN_RULE
        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt.strip() + "\n" + HARD_RULES + link_rule,
            response_mime_type="application/json",
            response_schema=AIDecision,
            temperature=temperature,
            max_output_tokens=8192,
            thinking_config=genai_types.ThinkingConfig(thinking_budget=1024),
        )
        client = await self._get_client()
        self._check_quota()
        response = None
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(model=model, contents=prompt, config=config),
                    timeout=90,
                )
                break
            except genai_errors.APIError as exc:
                last_error = exc
                code = getattr(exc, "code", None)
                quota = _quota_error(exc)
                if quota and (quota.retry_after > 90 or attempt >= 1):
                    raise self._on_quota(quota) from exc
                if code in (429, 500, 502, 503, 504) and attempt < 2:
                    await asyncio.sleep(5 * (2 ** attempt))
                    continue
                raise AIError(f"Gemini API lỗi {code}: {exc}") from exc
            except asyncio.TimeoutError as exc:
                last_error = exc
                if attempt < 2:
                    continue
                raise AIError("Gemini API quá thời gian phản hồi") from exc
        if response is None:
            raise AIError(f"Gemini không phản hồi: {last_error}")

        decision = self._parse(response)
        return self._sanitize(
            decision, messages, blacklist,
            keep_url=reference_url if allow_links else None,
            reaction_emojis=reaction_emojis or [],
        )

    @staticmethod
    def _parse(response: Any) -> AIDecision:
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, AIDecision):
            return parsed
        text = (getattr(response, "text", None) or "").strip()
        if not text:
            raise AIError("Gemini trả về rỗng (có thể bị chặn bởi bộ lọc an toàn)")
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        try:
            return AIDecision.model_validate(json.loads(text))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise AIError(f"JSON không đúng schema: {text[:300]}") from exc

    @staticmethod
    def _sanitize_reaction(
        decision: AIDecision, valid_ids: set[int], allowed: list[str]
    ) -> tuple[str | None, int | None]:
        emoji = (decision.reaction_emoji or "").strip()
        target = decision.reaction_target_id
        if not emoji or not allowed or target not in valid_ids:
            return None, None
        if emoji not in allowed:
            # AI đôi khi thêm/bớt ký tự biến thể (U+FE0F): so khớp lỏng trước khi bỏ.
            bare = emoji.replace("\ufe0f", "")
            emoji = next((e for e in allowed if e.replace("\ufe0f", "") == bare), "")
            if not emoji:
                return None, None
        return emoji, target

    @classmethod
    def _sanitize(
        cls,
        decision: AIDecision,
        messages: list[ChatMessage],
        blacklist: list[str],
        keep_url: str | None = None,
        reaction_emojis: list[str] | None = None,
    ) -> AIDecision:
        valid_ids = {m.id for m in messages if not m.is_self}
        topic = (decision.topic_summary or "").strip()[:500]
        r_emoji, r_target = cls._sanitize_reaction(decision, valid_ids, reaction_emojis or [])

        def skip(summary: str) -> AIDecision:
            return AIDecision(action=ReplyAction.SKIP, topic_summary=summary, target_message_id=None,
                              reply_text="", reaction_emoji=r_emoji, reaction_target_id=r_target)

        if decision.action == ReplyAction.SKIP:
            return skip(topic)

        # Nhóm cấm link → xoá mọi URL; nhóm cho phép → chỉ giữ đúng reference_url.
        reply = strip_links(decision.reply_text or "", keep_url=keep_url)[:1500]
        if not reply:
            return skip(topic or "Không có nội dung trả lời")
        lowered = reply.lower()
        for word in blacklist:
            if word.lower() in lowered:
                return skip(f"{topic} (bỏ qua: câu trả lời chứa từ khoá cấm '{word}')")

        action = decision.action
        target = decision.target_message_id
        if action == ReplyAction.QUOTE_REPLY and target not in valid_ids:
            action = ReplyAction.GENERAL_CHAT
            target = None
        if action == ReplyAction.GENERAL_CHAT:
            target = None
        return AIDecision(action=action, topic_summary=topic, target_message_id=target, reply_text=reply,
                          reaction_emoji=r_emoji, reaction_target_id=r_target)

    async def translate_reply(self, reply: str, incoming: str) -> tuple[str, str]:
        """Dịch câu trả lời mẫu sang ngôn ngữ của tin nhắn đến → (mã ngôn ngữ ISO-639-1, bản dịch).

        Giữ nguyên tên riêng, @username, link, số, emoji. Nếu tin đến đã cùng ngôn ngữ với mẫu thì
        trả lại nguyên văn. Ném AIError khi Gemini lỗi để nơi gọi dùng mẫu gốc.
        """
        class _Out(BaseModel):
            language: str = Field(description="mã ISO-639-1 ngôn ngữ của TIN NHẮN ĐẾN, vd en, vi, zh, ru")
            reply: str = Field(description="câu trả lời đã dịch sang ngôn ngữ đó")

        client = await self._get_client()
        self._check_quota()
        model = (await self.db.get_setting("GEMINI_MODEL")) or "gemini-3.5-flash"
        prompt = (
            "Detect the language of INCOMING MESSAGE. Then translate REPLY TEMPLATE into that language, "
            "natural and polite, same meaning and tone. Keep names, @usernames, links, numbers, emojis and line "
            "breaks unchanged. If the REPLY is already in that language, return it unchanged. If the incoming "
            "message has no clear language (only emoji/sticker/number), return the reply unchanged with language "
            "'und'.\n\nINCOMING MESSAGE:\n" + (incoming or "")[:1500] + "\n\nREPLY TEMPLATE:\n" + reply[:3000]
        )
        try:
            resp = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model, contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        response_mime_type="application/json", response_schema=_Out, temperature=0.2,
                        max_output_tokens=2048, thinking_config=genai_types.ThinkingConfig(thinking_budget=0),
                    ),
                ),
                timeout=40,
            )
        except genai_errors.APIError as exc:
            quota = _quota_error(exc)
            if quota:
                raise self._on_quota(quota) from exc
            raise AIError(f"Gemini API lỗi {getattr(exc, 'code', '')}: {exc}") from exc
        except asyncio.TimeoutError as exc:
            raise AIError("Gemini API quá thời gian phản hồi") from exc
        out = getattr(resp, "parsed", None)
        if not isinstance(out, _Out):
            try:
                out = _Out.model_validate_json(resp.text or "")
            except Exception as exc:  # noqa: BLE001
                raise AIError(f"Không đọc được bản dịch: {exc}") from exc
        text = (out.reply or "").strip()
        if not text:
            raise AIError("Gemini trả về bản dịch rỗng")
        return (out.language or "und").strip().lower()[:8], text

    async def rewrite_post(self, text: str) -> str:
        """Viết lại mẫu tin đăng nhóm cho khác câu chữ (tránh nhiều tài khoản gửi giống hệt nhau).

        Giữ nguyên ý, ngôn ngữ, link, @username, #hashtag, giá/số, emoji chính và cách xuống dòng.
        Ném AIError/AIQuotaError khi lỗi để nơi gọi dùng mẫu gốc.
        """
        client = await self._get_client()
        self._check_quota()
        model = (await self.db.get_setting("GEMINI_MODEL")) or "gemini-3.5-flash"
        prompt = (
            "Rewrite the Telegram group post below so it reads naturally but is worded differently from the "
            "original (different sentence structure / synonyms), as a real person would post it. Rules: keep the "
            "SAME language and meaning; keep EVERY link, @username, #hashtag, price, number, phone and product name "
            "exactly unchanged; keep roughly the same length, line breaks and emoji style; no markdown, no quotes, "
            "no explanations. Output ONLY the rewritten post.\n\nPOST:\n" + text[:3500]
        )
        try:
            resp = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model, contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        temperature=0.9, max_output_tokens=2048,
                        thinking_config=genai_types.ThinkingConfig(thinking_budget=0),
                    ),
                ),
                timeout=40,
            )
        except genai_errors.APIError as exc:
            quota = _quota_error(exc)
            if quota:
                raise self._on_quota(quota) from exc
            raise AIError(f"Gemini API lỗi {getattr(exc, 'code', '')}: {exc}") from exc
        except asyncio.TimeoutError as exc:
            raise AIError("Gemini API quá thời gian phản hồi") from exc
        out = (resp.text or "").strip().strip('"').strip()
        if not out:
            raise AIError("Gemini trả về nội dung rỗng")
        # An toàn: AI làm rơi link / @username / #hashtag → không dùng bản viết lại.
        must_keep = set(re.findall(r"(?:https?://|t\.me/)\S+|[@#][\w\d_]{3,}", text))
        if any(tok not in out for tok in must_keep):
            raise AIError("Bản viết lại làm mất link/@username/#hashtag → dùng mẫu gốc")
        return out

    async def test_connection(self) -> tuple[bool, str]:
        try:
            client = await self._get_client()
            model = (await self.db.get_setting("GEMINI_MODEL")) or "gemini-3.5-flash"
            resp = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=model,
                    contents="Trả lời đúng một từ: OK",
                    config=genai_types.GenerateContentConfig(
                        max_output_tokens=50,
                        temperature=0,
                        thinking_config=genai_types.ThinkingConfig(thinking_budget=0),
                    ),
                ),
                timeout=40,
            )
            return True, f"Kết nối {model} thành công: {(resp.text or '').strip()[:50]}"
        except (AIError, genai_errors.APIError, asyncio.TimeoutError) as exc:
            return False, f"Lỗi: {exc}"
