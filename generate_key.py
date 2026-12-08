"""Tạo License Key cấp cho khách hàng (CHỈ dùng trên máy người bán — không đóng gói vào .exe).

Lần chạy đầu tiên script tự tạo core/_license_secret.py (khoá bí mật HMAC). Giữ file này cẩn
thận và KHÔNG chia sẻ: mất file = mọi key đã cấp không còn kiểm tra được; lộ file = ai cũng tự
tạo được key. Phải build .exe SAU khi đã có file này (build_exe.bat sẽ kiểm tra).

Ví dụ:
  python generate_key.py                              # 1 key vĩnh viễn, dùng trên mọi máy
  python generate_key.py --days 30 --customer "Anh A" # hết hạn sau 30 ngày
  python generate_key.py --expires 2027-12-31         # hết hạn vào ngày cụ thể
  python generate_key.py --machine 1A2B-3C4D-5E6F-7A8B --days 365   # khoá theo máy khách
  python generate_key.py --count 10 --days 90         # tạo 10 key một lúc
  python generate_key.py --check TCRM-XXXXX-...       # kiểm tra 1 key
Mỗi key tạo ra được ghi thêm vào licenses_issued.csv để tra cứu.
"""
from __future__ import annotations

import argparse
import csv
import secrets
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SECRET_FILE = ROOT / "core" / "_license_secret.py"
LOG_FILE = ROOT / "licenses_issued.csv"


def ensure_secret() -> None:
    if SECRET_FILE.exists():
        return
    SECRET_FILE.write_text(
        '"""Khoá bí mật ký License Key — KHÔNG commit, KHÔNG chia sẻ. Tạo bởi generate_key.py."""\n'
        f"SECRET = bytes.fromhex({secrets.token_hex(32)!r})\n",
        encoding="utf-8",
    )
    print(f"[+] Đã tạo khoá bí mật mới: {SECRET_FILE}")
    print("    → Sao lưu file này ở nơi an toàn. Build lại .exe để dùng khoá này.\n")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(description="Tạo License Key cho TeleCRM Copilot")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--days", type=int, help="Số ngày sử dụng kể từ hôm nay")
    group.add_argument("--expires", help="Ngày hết hạn YYYY-MM-DD")
    ap.add_argument("--machine", help="Mã máy của khách (hiện trên màn hình khoá) để khoá key theo máy")
    ap.add_argument("--customer", default="", help="Tên/ghi chú khách hàng (chỉ lưu vào licenses_issued.csv)")
    ap.add_argument("--count", type=int, default=1, help="Số key cần tạo")
    ap.add_argument("--check", metavar="KEY", help="Kiểm tra một key thay vì tạo mới")
    args = ap.parse_args()

    ensure_secret()
    sys.path.insert(0, str(ROOT))
    from core import license as lic  # import sau khi chắc chắn đã có secret

    if args.check:
        info = lic.verify_key(args.check, machine=args.machine or lic.machine_id())
        print("Hợp lệ" if info.valid else f"KHÔNG hợp lệ: {info.reason}")
        if info.key_id:
            print(f"  Mã key   : {info.key_id}")
            print(f"  Hết hạn  : {info.expires:%d/%m/%Y}" if info.expires else "  Hết hạn  : Vĩnh viễn")
            print(f"  Khoá máy : {'Có' if info.machine_locked else 'Không (mọi máy)'}")
        return 0 if info.valid else 1

    expires = None
    if args.days is not None:
        if args.days < 1:
            ap.error("--days phải >= 1")
        expires = date.today() + timedelta(days=args.days)
    elif args.expires:
        try:
            expires = datetime.strptime(args.expires, "%Y-%m-%d").date()
        except ValueError:
            ap.error("--expires phải có dạng YYYY-MM-DD")
        if expires < date.today():
            ap.error("--expires đã ở quá khứ")
    if args.machine and len(lic.normalize_machine_id(args.machine)) < 8:
        ap.error("--machine không hợp lệ (copy nguyên Mã máy từ màn hình khoá của khách)")
    if args.count < 1:
        ap.error("--count phải >= 1")

    new_log = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        if new_log:
            writer.writerow(["created_at", "key_id", "customer", "expires", "machine", "key"])
        for _ in range(args.count):
            key, key_id = lic.generate_key(expires=expires, machine=args.machine)
            writer.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), key_id, args.customer,
                             expires.isoformat() if expires else "forever", args.machine or "*", key])
            print(key)

    print(f"\nHết hạn : {expires:%d/%m/%Y}" if expires else "\nHết hạn : Vĩnh viễn")
    print(f"Khoá máy: {args.machine}" if args.machine else "Khoá máy: Không (dùng được trên mọi máy)")
    print(f"Đã ghi vào {LOG_FILE.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
