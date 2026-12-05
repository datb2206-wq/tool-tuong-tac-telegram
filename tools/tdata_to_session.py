"""Chuyển thư mục tdata của Telegram Desktop sang file .session của Telethon.

Dùng để SAO LƯU tài khoản Telegram của chính bạn. Chỉ chạy trên tdata do bạn sở hữu.

Yêu cầu (xem tools/requirements.txt):
    pip install --no-deps opentele
    pip install PyQt5 telethon
    # KHÔNG cần cài gói tgcrypto (cần biên dịch C). Script đã kèm tools/tgcrypto.py thay thế.
    # Script cũng tự vá opentele để chạy được trên Python 3.13/3.14.

Ví dụ:
    # tdata nằm trong thư mục cài Telegram Desktop (…\\Telegram Desktop\\tdata)
    python tdata_to_session.py --tdata "C:/Users/MY PC/AppData/Roaming/Telegram Desktop/tdata" --out sessions/my_account

    # Không truyền --tdata sẽ tự tìm ở vị trí mặc định của Windows
    python tdata_to_session.py --out sessions/my_account

Lưu ý:
    - Hãy ĐÓNG Telegram Desktop trước khi chạy (tdata có thể bị khoá khi app đang mở).
    - Nên sao chép cả thư mục tdata ra chỗ khác rồi trỏ --tdata vào bản sao, để không làm hỏng bản gốc.
    - File .session cho phép đăng nhập thẳng vào tài khoản: giữ bí mật như mật khẩu.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path


def default_tdata() -> Path | None:
    """Đoán vị trí tdata mặc định theo hệ điều hành."""
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "Telegram Desktop" / "tdata")
    elif sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Application Support" / "Telegram Desktop" / "tdata")
    else:
        candidates.append(Path.home() / ".local" / "share" / "TelegramDesktop" / "tdata")
    for path in candidates:
        if path.is_dir():
            return path
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Chuyển tdata của Telegram Desktop sang file .session của Telethon (sao lưu tài khoản cá nhân).",
    )
    parser.add_argument(
        "--tdata",
        type=str,
        default=None,
        help="Đường dẫn tới thư mục tdata. Bỏ trống để tự dò vị trí mặc định.",
    )
    parser.add_argument(
        "--out",
        type=str,
        required=True,
        help="Đường dẫn file .session đầu ra (không cần đuôi .session). VD: sessions/my_account",
    )
    parser.add_argument(
        "--passcode",
        type=str,
        default="",
        help="Mật khẩu Local Passcode của Telegram Desktop (nếu bạn đã đặt).",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Ghi đè nếu file .session đã tồn tại.",
    )
    return parser.parse_args()


def _patch_opentele_for_py313() -> None:
    """Vá opentele để chạy được trên Python 3.13+.

    Decorator @extend_class của opentele báo lỗi với các dunder mới mà Python 3.13/3.14
    tự thêm vào class (__firstlineno__, __static_attributes__). Hàm này thay __new__ để
    bỏ qua các dunder đó. Phải gọi TRƯỚC khi import opentele.td/opentele.api.
    """
    import importlib
    import importlib.util

    # Nạp opentele.utils MÀ KHÔNG chạy opentele/__init__.py (vì __init__ import td/tl
    # sẽ kích hoạt @extend_class lỗi ngay trước khi kịp vá). Tạo package "opentele" rỗng
    # trong sys.modules với đúng __path__, rồi import thẳng submodule utils.
    if "opentele" not in sys.modules:
        spec = importlib.util.find_spec("opentele")  # không thực thi code module
        if spec is None:
            raise ImportError("Không tìm thấy gói opentele")
        pkg = importlib.util.module_from_spec(spec)  # chỉ dựng, không exec __init__
        sys.modules["opentele"] = pkg

    _u = importlib.import_module("opentele.utils")

    if getattr(_u.extend_class, "_py313_patched", False):
        return

    ignored = {
        "__abstractmethods__", "__module__", "_abc_impl", "__doc__",
        "__dict__", "__weakref__", "__firstlineno__", "__static_attributes__",
    }

    def patched_new(cls, decorated_cls, isOverride: bool = False):
        new_attributes = {k: v for k, v in decorated_cls.__dict__.items() if k not in ignored}
        base = decorated_cls.__bases__[0]
        if not isOverride:
            cross_delete = {}
            for name, value in new_attributes.items():
                result = _u.extend_class.getattr(base, name)
                if result is not None:
                    if id(result["value"]) == id(value):
                        cross_delete[name] = value
                    elif not _u.override.isOverride(value):
                        # Bỏ qua va chạm ở các dunder do trình thông dịch tự sinh.
                        if name.startswith("__") and name.endswith("__"):
                            continue
                        raise BaseException(f"@extend_class: thuộc tính xung đột không được override: {name}")
            for name in cross_delete:
                new_attributes.pop(name, None)
        for name, value in new_attributes.items():
            result = _u.extend_class.getattr(base, name)
            if result is not None:
                backup = f"__{decorated_cls.__name__}__{name}"
                setattr(base, backup, result["value"])
                setattr(decorated_cls, backup, result["value"])
            setattr(base, name, value)
        return decorated_cls

    patched_new._py313_patched = True  # type: ignore[attr-defined]
    _u.extend_class.__new__ = staticmethod(patched_new)
    _u.extend_class._py313_patched = True  # type: ignore[attr-defined]


async def convert(tdata_path: Path, out_path: Path, passcode: str) -> None:
    # Import ở trong hàm để thông báo thiếu thư viện rõ ràng hơn.
    try:
        _patch_opentele_for_py313()
        from opentele.td import TDesktop
        from opentele.api import UseCurrentSession
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "Thiếu thư viện opentele. Cài bằng: pip install opentele telethon"
        ) from exc

    print(f"→ Đang đọc tdata: {tdata_path}")
    # opentele có thể ném cả Exception lẫn BaseException khi tdata hỏng/rỗng/sai passcode.
    try:
        tdesk = TDesktop(str(tdata_path), passcode=passcode or None)
        loaded = tdesk.isLoaded() and bool(tdesk.accounts)
    except BaseException as exc:  # noqa: BLE001 - opentele dùng BaseException
        raise SystemExit(
            f"Không đọc được tdata ({type(exc).__name__}: {exc}). "
            "Kiểm tra: đường dẫn trỏ đúng thư mục 'tdata', đã ĐÓNG Telegram Desktop, "
            "và nhập đúng --passcode nếu bạn đặt Local Passcode."
        ) from exc

    if not loaded:
        raise SystemExit(
            "Không tìm thấy tài khoản nào trong tdata. Kiểm tra lại đường dẫn, "
            "đóng Telegram Desktop, hoặc nhập đúng --passcode nếu có đặt Local Passcode."
        )

    print(f"→ Tìm thấy {len(tdesk.accounts)} tài khoản trong tdata.")

    # UseCurrentSession giữ nguyên phiên hiện tại, không tạo phiên đăng nhập mới
    # (không gửi mã, không làm Telegram cảnh báo đăng nhập lạ).
    try:
        client = await tdesk.ToTelethon(session=str(out_path), flag=UseCurrentSession)
        await client.connect()
    except BaseException as exc:  # noqa: BLE001
        raise SystemExit(f"Không tạo được phiên Telethon ({type(exc).__name__}: {exc}).") from exc
    try:
        me = await client.get_me()
        if me is None:
            raise SystemExit("Kết nối được nhưng phiên không còn hợp lệ (tài khoản có thể đã đăng xuất).")
        name = " ".join(x for x in (me.first_name, me.last_name) if x) or "(không tên)"
        username = f"@{me.username}" if me.username else "(không có username)"
        phone = f"+{me.phone}" if me.phone else "(ẩn)"
        print("✓ Chuyển đổi thành công:")
        print(f"    Tên       : {name}")
        print(f"    Username  : {username}")
        print(f"    SĐT       : {phone}")
        print(f"    User ID   : {me.id}")
    finally:
        await client.disconnect()

    session_file = out_path.with_suffix(".session")
    print(f"✓ Đã lưu file session: {session_file.resolve()}")
    print("  Giữ bí mật file này — nó cho phép đăng nhập thẳng vào tài khoản của bạn.")


def main() -> None:
    args = parse_args()

    tdata_path = Path(args.tdata) if args.tdata else default_tdata()
    if tdata_path is None:
        raise SystemExit(
            "Không tìm thấy tdata ở vị trí mặc định. Hãy truyền đường dẫn qua --tdata."
        )
    if not tdata_path.is_dir():
        raise SystemExit(f"Thư mục tdata không tồn tại: {tdata_path}")

    out_path = Path(args.out)
    if out_path.suffix.lower() == ".session":
        out_path = out_path.with_suffix("")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    session_file = out_path.with_suffix(".session")
    if session_file.exists() and not args.overwrite:
        raise SystemExit(
            f"File đã tồn tại: {session_file}. Dùng --overwrite để ghi đè, hoặc đổi --out."
        )
    if session_file.exists() and args.overwrite:
        session_file.unlink()

    asyncio.run(convert(tdata_path, out_path, args.passcode))


if __name__ == "__main__":
    main()
