"""Xác thực Dashboard: băm mật khẩu (PBKDF2) và ký token phiên (HMAC) — chỉ dùng stdlib.

Nếu DASHBOARD_PASSWORD_HASH trống → chế độ mở (không bắt đăng nhập), phù hợp khi chỉ
chạy trên localhost. Khi đặt mật khẩu, mọi API và WebSocket đều yêu cầu phiên hợp lệ.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time

COOKIE_NAME = "crm_session"
_PBKDF2_ROUNDS = 240_000


def hash_password(password: str) -> str:
    """Băm mật khẩu bằng PBKDF2-HMAC-SHA256, trả về chuỗi tự mô tả."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """So khớp mật khẩu với chuỗi băm đã lưu (an toàn với timing attack)."""
    try:
        algo, rounds_s, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds_s))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(dk.hex(), hash_hex)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _sign(message: str, secret: str) -> str:
    sig = hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
    return _b64(sig)


def create_token(secret: str, hours: float = 24) -> str:
    """Tạo token phiên dạng '<expiry>.<signature>'."""
    expiry = str(int(time.time() + hours * 3600))
    return f"{expiry}.{_sign(expiry, secret)}"


def verify_token(token: str | None, secret: str) -> bool:
    """Kiểm tra chữ ký và hạn của token phiên."""
    if not token or not secret:
        return False
    try:
        expiry_s, sig = token.split(".", 1)
        expiry = int(expiry_s)
    except (ValueError, AttributeError):
        return False
    if expiry < int(time.time()):
        return False
    return hmac.compare_digest(sig, _sign(expiry_s, secret))
