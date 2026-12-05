"""Module thay thế `tgcrypto` dùng AES-256-IGE thuần Python của Telethon.

opentele chỉ cần hai hàm `ige256_encrypt` / `ige256_decrypt` để đọc tdata.
Gói `tgcrypto` gốc viết bằng C nên cần Visual C++ Build Tools để biên dịch;
module này dùng cài đặt AES-IGE có sẵn trong Telethon nên không cần biên dịch.

Khi chạy `python tools/tdata_to_session.py`, thư mục `tools/` nằm đầu sys.path
nên `import tgcrypto` của opentele sẽ dùng file này.

Nếu bạn đã cài được gói tgcrypto thật (bằng C), hãy xoá/đổi tên file này để ưu tiên bản gốc nhanh hơn.
"""
from __future__ import annotations

from telethon.crypto import AES


def ige256_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """Mã hóa AES-256-IGE. key dài 32 byte, iv dài 32 byte, data là bội số của 16 byte."""
    if len(key) != 32:
        raise ValueError("key phải dài 32 byte (AES-256)")
    if len(iv) != 32:
        raise ValueError("iv phải dài 32 byte (IGE dùng 2 khối)")
    if len(data) % 16 != 0:
        raise ValueError("độ dài data phải là bội số của 16 byte")
    return AES.encrypt_ige(bytes(data), bytes(key), bytes(iv))


def ige256_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """Giải mã AES-256-IGE (nghịch đảo của ige256_encrypt)."""
    if len(key) != 32:
        raise ValueError("key phải dài 32 byte (AES-256)")
    if len(iv) != 32:
        raise ValueError("iv phải dài 32 byte (IGE dùng 2 khối)")
    if len(data) % 16 != 0:
        raise ValueError("độ dài data phải là bội số của 16 byte")
    return AES.decrypt_ige(bytes(data), bytes(key), bytes(iv))
