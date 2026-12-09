"""Nhận diện ngôn ngữ nhanh, không cần thư viện/AI: theo bảng chữ cái + từ thông dụng.

Trả về mã ISO-639-1 (vi, en, zh, ru, ...) hoặc "" nếu không chắc (tin quá ngắn, chỉ emoji/số).
Dùng cho Tự trả lời tin nhắn riêng để chọn mẫu đúng ngôn ngữ người nhắn.
"""
from __future__ import annotations

import re

# Tên hiển thị cho giao diện / nhật ký.
LANG_NAMES = {
    "vi": "Tiếng Việt", "en": "English", "zh": "中文", "ja": "日本語", "ko": "한국어", "ru": "Русский",
    "uk": "Українська", "th": "ไทย", "ar": "العربية", "fa": "فارسی", "hi": "हिन्दी", "he": "עברית",
    "id": "Bahasa Indonesia", "ms": "Bahasa Melayu", "pt": "Português", "es": "Español", "fr": "Français",
    "de": "Deutsch", "it": "Italiano", "tr": "Türkçe", "km": "ខ្មែរ", "lo": "ລາວ", "my": "မြန်မာ",
    "fil": "Filipino", "pl": "Polski", "nl": "Nederlands",
}

# Bảng chữ cái đặc trưng → ngôn ngữ (kiểm tra theo thứ tự).
_SCRIPTS: list[tuple[str, str]] = [
    ("ja", r"[぀-ヿ]"),            # Hiragana/Katakana (trước Hán tự)
    ("ko", r"[가-힯ᄀ-ᇿ]"),
    ("zh", r"[一-鿿]"),
    ("th", r"[฀-๿]"),
    ("km", r"[ក-៿]"),
    ("lo", r"[຀-໿]"),
    ("my", r"[က-႟]"),
    ("hi", r"[ऀ-ॿ]"),
    ("he", r"[֐-׿]"),
    ("fa", r"[پچژگ]"),                    # chữ riêng của tiếng Ba Tư
    ("ar", r"[؀-ۿ]"),
    ("uk", r"[іїєґ]"),
    ("ru", r"[Ѐ-ӿ]"),
]

# Dấu tiếng Việt đặc trưng (không có trong ngôn ngữ Latinh khác).
_VI_CHARS = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)

_STOPWORDS: dict[str, set[str]] = {
    "en": {"the", "and", "is", "are", "you", "your", "i", "to", "of", "for", "what", "how", "can", "do", "hello",
           "hi", "please", "thanks", "thank", "price", "want", "need", "this", "that", "it", "my", "me", "have",
           "with", "about", "buy", "sell", "interested", "info", "good", "morning", "hey", "bro"},
    "vi": {"anh", "chi", "em", "minh", "ban", "cho", "hoi", "gia", "bao", "nhieu", "khong", "ko", "dc", "duoc",
           "nhe", "a", "oi", "shop", "can", "mua", "voi", "la", "co", "toi", "xin", "chao", "ib", "inbox"},
    "id": {"saya", "anda", "yang", "dan", "ini", "itu", "apa", "berapa", "harga", "mau", "bisa", "tidak", "ada",
           "kak", "gan", "terima", "kasih", "selamat", "pagi", "siang", "malam", "dong", "aja", "gak", "mas", "bang"},
    "ms": {"saya", "awak", "boleh", "tak", "berapa", "harga", "nak", "terima", "kasih", "encik", "cik"},
    "pt": {"você", "voce", "olá", "ola", "obrigado", "obrigada", "não", "nao", "quanto", "custa", "preço", "preco",
           "quero", "por", "favor", "bom", "dia", "tudo", "bem", "está", "esta", "uma", "um", "que", "com", "para"},
    "es": {"hola", "gracias", "usted", "cuánto", "cuanto", "precio", "quiero", "por", "favor", "buenos", "días",
           "dias", "qué", "que", "está", "esta", "una", "con", "para", "como", "tengo", "necesito"},
    "fr": {"bonjour", "merci", "vous", "je", "est", "le", "la", "les", "une", "pour", "combien", "prix", "voudrais",
           "salut", "avec", "c'est", "oui", "non"},
    "de": {"hallo", "danke", "ich", "sie", "und", "ist", "der", "die", "das", "nicht", "wie", "viel", "kostet",
           "preis", "bitte", "guten", "tag", "möchte", "mit"},
    "it": {"ciao", "grazie", "sono", "quanto", "costa", "prezzo", "vorrei", "buongiorno", "per", "che", "non",
           "come", "stai"},
    "tr": {"merhaba", "teşekkür", "tesekkur", "ederim", "nasıl", "nasil", "fiyat", "ne", "kadar", "evet", "hayır",
           "bir", "ve", "için", "icin", "istiyorum"},
    "fil": {"po", "salamat", "magkano", "ako", "ikaw", "ang", "ng", "mga", "kumusta", "opo", "hindi", "pwede"},
    "nl": {"hallo", "dank", "je", "ik", "het", "een", "niet", "hoeveel", "kost", "prijs", "graag", "goedemorgen"},
    "pl": {"cześć", "czesc", "dziękuję", "dziekuje", "ile", "kosztuje", "cena", "proszę", "prosze", "jest", "nie"},
}
_WORD = re.compile(r"[a-zA-ZÀ-ÿ'şğıçöüÇÖÜŞĞİ]+")


def detect_lang(text: str | None) -> str:
    """→ mã ngôn ngữ hoặc "" nếu không đoán được."""
    t = (text or "").strip()
    if not t:
        return ""
    letters = sum(ch.isalpha() for ch in t)
    if letters == 0:
        return ""
    for code, pattern in _SCRIPTS:
        hits = len(re.findall(pattern, t))
        if hits and hits >= max(1, letters * 0.3 if code not in ("uk", "fa") else 1):
            if code in ("uk", "fa"):
                # chữ đặc trưng chỉ để phân biệt khi văn bản chủ yếu là Cyrillic / Ả Rập
                base = r"[Ѐ-ӿ]" if code == "uk" else r"[؀-ۿ]"
                if len(re.findall(base, t)) < letters * 0.5:
                    continue
            return code
    if _VI_CHARS.search(t):
        return "vi"
    words = [w.lower() for w in _WORD.findall(t)]
    if not words:
        return ""
    scores = {code: sum(1 for w in words if w in sw) for code, sw in _STOPWORDS.items()}
    best = max(scores, key=lambda c: scores[c])
    if scores[best] == 0:
        # Latinh nhưng không khớp từ nào: chữ không dấu → nhiều khả năng tiếng Anh nếu đủ dài
        return "en" if len(words) >= 3 and all(w.isascii() for w in words) else ""
    # Hoà điểm id/ms: ưu tiên id (phổ biến hơn trên Telegram)
    tied = [c for c, s in scores.items() if s == scores[best]]
    if len(tied) > 1:
        for pref in ("en", "vi", "id", "pt", "es"):
            if pref in tied:
                return pref
    return best


_LANG_HEADER = re.compile(r"^\s*\[([a-zA-Z]{2,3}(?:-[a-zA-Z]{2})?)\]\s*$", re.M)


def split_lang_templates(raw: str | None) -> dict[str, str]:
    """Tách ô mẫu tin thành từng khối ngôn ngữ.

    Phần trước dòng [xx] đầu tiên là mẫu MẶC ĐỊNH (khoá ""). Ví dụ:
        Chào {name}...        ← mặc định
        [en]
        Hi {name}...
        [zh]
        你好 {name}...
    """
    text = raw or ""
    parts = _LANG_HEADER.split(text)
    blocks: dict[str, str] = {}
    default = parts[0].strip()
    if default:
        blocks[""] = default
    for i in range(1, len(parts) - 1, 2):
        code = parts[i].lower().split("-")[0]
        body = parts[i + 1].strip()
        if body:
            blocks[code] = blocks[code] + "\n---\n" + body if code in blocks else body
    return blocks
