"""AI Engine: phân tích ngữ cảnh hội thoại & soạn gợi ý trả lời bằng Google Gemini (Structured Output)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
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


HARD_RULES = """
=== QUY TẮC BẮT BUỘC (hệ thống) ===
1. Đọc kỹ tin nhắn ghim và cây trả lời (reply_to) để hiểu đúng luồng hội thoại.
2. Chỉ hỗ trợ các câu hỏi/nhu cầu thuộc DANH SÁCH CHỦ ĐỀ HỖ TRỢ (nếu danh sách trống: mọi câu hỏi chuyên môn liên quan tới sản phẩm/dịch vụ của doanh nghiệp).
3. Nếu hội thoại thuộc CHỦ ĐỀ BỎ QUA, là chuyện phiếm, tranh cãi, chính trị, hoặc câu hỏi đã được người khác trả lời đầy đủ → action = "SKIP".
4. Không bao giờ trả lời tin nhắn được đánh dấu [CỦA TÔI] (đó là tin do chính tài khoản này gửi). Không lặp lại ý mình đã nói.
5. TUYỆT ĐỐI KHÔNG chèn đường link, URL, tên miền, mã giới thiệu, lời mời inbox/nhắn riêng hay nội dung quảng cáo.
6. Không bịa đặt thông tin, giá cả, chính sách. Nếu không chắc chắn → "SKIP".
7. QUOTE_REPLY: khi có một câu hỏi cụ thể của một người → target_message_id = id của tin nhắn đó (phải là id có trong danh sách).
   GENERAL_CHAT: khi nhiều người cùng hỏi một vấn đề, trả lời chung cho cả nhóm → target_message_id = null.
8. reply_text viết đúng ngôn ngữ chủ đạo của nhóm, ngắn gọn, tự nhiên, chuyên nghiệp; không dùng markdown, không ký tên.
9. Trả về DUY NHẤT một JSON đúng schema.
"""

URL_RE = re.compile(
    r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|"
    r"\b[\w-]+\.(?:com|net|org|io|vn|xyz|me|app|link|info|biz|co|top|site|online|club|shop)(?:/\S*)?\b)",
    re.IGNORECASE,
)


def parse_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[\n,;]+", raw)
    return [p.strip() for p in parts if p.strip()]


def strip_links(text: str) -> str:
    cleaned = URL_RE.sub("", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class AIEngine:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._client: genai.Client | None = None
        self._client_key = ""

    async def _get_client(self) -> genai.Client:
        key = (await self.db.get_setting("GEMINI_API_KEY")).strip()
        if not key:
            raise AIError("Chưa cấu hình GEMINI_API_KEY trong tab Cài đặt")
        if self._client is None or key != self._client_key:
            self._client = genai.Client(api_key=key)
            self._client_key = key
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
    ) -> str:
        lines: list[str] = []
        lines.append(f"NHÓM: {group_title}")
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
        model = (settings.get("GEMINI_MODEL") or "gemini-2.5-flash").strip()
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
        )
        config = genai_types.GenerateContentConfig(
            system_instruction=system_prompt.strip() + "\n" + HARD_RULES,
            response_mime_type="application/json",
            response_schema=AIDecision,
            temperature=temperature,
            max_output_tokens=8192,
            thinking_config=genai_types.ThinkingConfig(thinking_budget=1024),
        )
        client = await self._get_client()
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
        return self._sanitize(decision, messages, blacklist)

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
    def _sanitize(decision: AIDecision, messages: list[ChatMessage], blacklist: list[str]) -> AIDecision:
        valid_ids = {m.id for m in messages if not m.is_self}
        topic = (decision.topic_summary or "").strip()[:500]
        if decision.action == ReplyAction.SKIP:
            return AIDecision(action=ReplyAction.SKIP, topic_summary=topic, target_message_id=None, reply_text="")

        reply = strip_links(decision.reply_text or "")[:1500]
        if not reply:
            return AIDecision(action=ReplyAction.SKIP, topic_summary=topic or "Không có nội dung trả lời",
                              target_message_id=None, reply_text="")
        lowered = reply.lower()
        for word in blacklist:
            if word.lower() in lowered:
                return AIDecision(action=ReplyAction.SKIP,
                                  topic_summary=f"{topic} (bỏ qua: câu trả lời chứa từ khoá cấm '{word}')",
                                  target_message_id=None, reply_text="")

        action = decision.action
        target = decision.target_message_id
        if action == ReplyAction.QUOTE_REPLY and target not in valid_ids:
            action = ReplyAction.GENERAL_CHAT
            target = None
        if action == ReplyAction.GENERAL_CHAT:
            target = None
        return AIDecision(action=action, topic_summary=topic, target_message_id=target, reply_text=reply)

    async def test_connection(self) -> tuple[bool, str]:
        try:
            client = await self._get_client()
            model = (await self.db.get_setting("GEMINI_MODEL")) or "gemini-2.5-flash"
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
