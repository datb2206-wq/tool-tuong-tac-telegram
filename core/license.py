"""License Key: tạo/kiểm tra mã kích hoạt ký bằng HMAC-SHA256 — chỉ dùng stdlib.

Định dạng key:  TCRM-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XXXXX  (base32, 40 ký tự)

  payload (13 byte) = version(1) | ngày hết hạn(2, số ngày kể từ 2020-01-01, 0 = vĩnh viễn)
                      | máy(6, 6 byte đầu SHA-256 của Machine ID, toàn 0 = mọi máy) | mã key(4, ngẫu nhiên)
  chữ ký (12 byte)  = HMAC-SHA256(SECRET, "TCRM" + payload)[:12]

SECRET nằm trong core/_license_secret.py (tạo tự động bởi generate_key.py, KHÔNG commit lên git).
Mã nguồn kiểm tra key và secret được đóng gói vào .exe; ai có file .exe và đủ kỹ năng dịch ngược
vẫn có thể lấy secret — đây là giới hạn chung của mọi cơ chế khoá dùng khoá đối xứng.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import platform
import secrets
import struct
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Optional

try:  # secret chỉ có trên máy người bán (tạo bởi generate_key.py) và trong bản build .exe
    from core._license_secret import SECRET as _SECRET  # type: ignore
except ImportError:  # pragma: no cover - chưa tạo secret
    _SECRET = b""

PREFIX = "TCRM"
VERSION = 1
EPOCH = date(2020, 1, 1)
_PAYLOAD_FMT = ">BH6s4s"  # 13 byte
_SIG_LEN = 12
_ANY_MACHINE = b"\x00" * 6


@dataclass
class LicenseInfo:
    valid: bool
    reason: str = ""
    key_id: str = ""
    expires: Optional[date] = None   # None = vĩnh viễn
    machine_locked: bool = False

    @property
    def days_left(self) -> Optional[int]:
        return None if self.expires is None else (self.expires - date.today()).days

    def to_dict(self) -> dict:
        return {
            "valid": self.valid,
            "reason": self.reason,
            "key_id": self.key_id,
            "expires": self.expires.isoformat() if self.expires else None,
            "days_left": self.days_left,
            "machine_locked": self.machine_locked,
        }


def has_secret() -> bool:
    return bool(_SECRET)


@lru_cache(maxsize=1)
def machine_id() -> str:
    """Mã máy ổn định để khoá key theo máy (Windows MachineGuid; dự phòng MAC + tên máy)."""
    raw = ""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                            0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
            raw = str(winreg.QueryValueEx(k, "MachineGuid")[0])
    except Exception:  # noqa: BLE001 - không phải Windows / không đọc được registry
        raw = f"{uuid.getnode():012x}|{platform.node()}"
    digest = hashlib.sha256(f"tcrm-machine|{raw}".encode()).hexdigest().upper()
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))  # VD: 1A2B-3C4D-5E6F-7A8B


def _machine_bytes(mid: str) -> bytes:
    norm = normalize_machine_id(mid)
    return hashlib.sha256(norm.encode()).digest()[:6]


def normalize_machine_id(mid: str) -> str:
    return "".join(ch for ch in (mid or "").upper() if ch.isalnum())


def _sign(payload: bytes, secret: bytes) -> bytes:
    return hmac.new(secret, PREFIX.encode() + payload, hashlib.sha256).digest()[:_SIG_LEN]


def _format(raw: bytes) -> str:
    body = base64.b32encode(raw).decode().rstrip("=")
    return PREFIX + "-" + "-".join(body[i:i + 5] for i in range(0, len(body), 5))


def normalize_key(key: str) -> str:
    """Bỏ khoảng trắng, gạch nối, tiền tố; đổi chữ hoa; sửa lỗi gõ nhầm 0/O, 1/I, 8/B."""
    text = "".join(ch for ch in (key or "").upper() if ch.isalnum())
    if text.startswith(PREFIX):
        text = text[len(PREFIX):]
    return text.translate(str.maketrans({"0": "O", "1": "I", "8": "B"}))


def generate_key(expires: Optional[date] = None, machine: Optional[str] = None,
                 secret: Optional[bytes] = None) -> tuple[str, str]:
    """Tạo key mới. Trả về (key, key_id). Dùng bởi generate_key.py."""
    secret = secret or _SECRET
    if not secret:
        raise RuntimeError("Chưa có LICENSE SECRET (chạy generate_key.py để tạo)")
    days = 0
    if expires is not None:
        days = (expires - EPOCH).days
        if not 0 < days < 0xFFFF:
            raise ValueError("Ngày hết hạn không hợp lệ")
    mbytes = _machine_bytes(machine) if machine else _ANY_MACHINE
    key_id = secrets.token_bytes(4)
    payload = struct.pack(_PAYLOAD_FMT, VERSION, days, mbytes, key_id)
    return _format(payload + _sign(payload, secret)), key_id.hex().upper()


def verify_key(key: str, *, today: Optional[date] = None, machine: Optional[str] = None) -> LicenseInfo:
    """Kiểm tra chữ ký, hạn dùng và máy của key."""
    if not _SECRET:
        return LicenseInfo(False, "Bản cài đặt thiếu dữ liệu bản quyền (liên hệ nhà cung cấp)")
    text = normalize_key(key)
    if not text:
        return LicenseInfo(False, "Chưa nhập License Key")
    try:
        raw = base64.b32decode(text + "=" * (-len(text) % 8))
    except (ValueError, base64.binascii.Error):
        return LicenseInfo(False, "License Key sai định dạng")
    size = struct.calcsize(_PAYLOAD_FMT)
    if len(raw) != size + _SIG_LEN:
        return LicenseInfo(False, "License Key sai định dạng")
    payload, sig = raw[:size], raw[size:]
    if not hmac.compare_digest(sig, _sign(payload, _SECRET)):
        return LicenseInfo(False, "License Key không hợp lệ")
    version, days, mbytes, key_id = struct.unpack(_PAYLOAD_FMT, payload)
    if version != VERSION:
        return LicenseInfo(False, "License Key thuộc phiên bản khác")
    info = LicenseInfo(True, key_id=key_id.hex().upper(), machine_locked=mbytes != _ANY_MACHINE,
                       expires=(EPOCH + timedelta(days=days)) if days else None)
    if info.machine_locked and not hmac.compare_digest(mbytes, _machine_bytes(machine or machine_id())):
        info.valid, info.reason = False, "License Key được cấp cho máy khác (gửi Mã máy cho nhà cung cấp)"
        return info
    if info.expires is not None and (today or date.today()) > info.expires:
        info.valid, info.reason = False, f"License Key đã hết hạn ngày {info.expires:%d/%m/%Y}"
    return info
