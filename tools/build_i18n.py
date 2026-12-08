"""Tạo templates/i18n.js (bộ dịch giao diện) từ các file i18n/<lang>.json.

Giao diện gốc viết bằng tiếng Việt. Mỗi file i18n/<lang>.json là từ điển
  "câu tiếng Việt" -> "bản dịch"
Câu có phần thay đổi dùng {0}, {1}... (VD "Đã thêm {0} proxy" -> "Added {0} proxies").

Lệnh:
  python tools/build_i18n.py           # tạo lại templates/i18n.js
  python tools/build_i18n.py --check   # liệt kê câu tiếng Việt trong giao diện/thông báo chưa có bản dịch
Sau khi sửa giao diện: chạy --check, bổ sung bản dịch vào i18n/*.json, rồi chạy lại lệnh tạo.
"""
from __future__ import annotations

import html as H
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
I18N_DIR = ROOT / "i18n"
OUT = ROOT / "templates" / "i18n.js"

LANGS = {
    "vi": "Tiếng Việt",
    "en": "English",
    "pt": "Português (Brasil)",
    "zh": "中文 (简体)",
    "id": "Bahasa Indonesia",
    "ru": "Русский",
}

VI = re.compile(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ"
                r"ÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]")


# ----------------------------------------------------------------- trích chuỗi
def _renumber(key: str) -> str:
    order: list[str] = []

    def sub(m: re.Match) -> str:
        if m.group(1) not in order:
            order.append(m.group(1))
        return "{%d}" % order.index(m.group(1))

    return re.sub(r"\{(\d+)\}", sub, key)


class _Collector:
    def __init__(self) -> None:
        self.keys: list[str] = []

    def add(self, text: str) -> None:
        text = _renumber(re.sub(r"\s+", " ", H.unescape(text)).strip())
        if VI.search(text) and text not in self.keys:
            self.keys.append(text)

    def segments(self, text: str, pieces: bool = True) -> None:
        for seg in re.sub(r"<[^>]*>", "\x00", text).split("\x00"):
            if VI.search(seg):
                seg = seg.strip()
                self.add(seg)
                if not pieces:  # chuỗi thường dạng T('...{0}...'): dịch nguyên câu mẫu
                    continue
                # template `...${x}...`: phần chữ quanh ${} cũng có thể là text node riêng
                for piece in re.split(r"\{\d+\}", seg):
                    self.add(piece)


def _js_literals(js: str) -> list[tuple[str, bool]]:
    """Lexer JS tối giản: (chuỗi, là_template). Template `...`: biểu thức ${} → {n}."""
    out: list[tuple[str, bool]] = []
    regex_prev = set("(,=:[!&|?{};+-*%<>~^") | {""}

    def string(i: int, q: str) -> tuple[str, int]:
        i += 1
        buf = []
        while i < len(js):
            c = js[i]
            if c == "\\":
                buf.append(js[i:i + 2])
                i += 2
                continue
            if c == q or c == "\n":
                return "".join(buf), i + 1
            buf.append(c)
            i += 1
        return "".join(buf), i

    def template(i: int) -> tuple[str, int]:
        i += 1
        buf, n = [], 0
        while i < len(js):
            c = js[i]
            if c == "\\":
                buf.append(js[i:i + 2])
                i += 2
                continue
            if c == "`":
                return "".join(buf), i + 1
            if c == "$" and js[i + 1:i + 2] == "{":
                i = code(i + 2, True)
                buf.append("{%d}" % n)
                n += 1
                continue
            buf.append(c)
            i += 1
        return "".join(buf), i

    def skip_regex(i: int) -> int:
        i += 1
        in_class = False
        while i < len(js):
            c = js[i]
            if c == "\\":
                i += 2
                continue
            if c == "[":
                in_class = True
            elif c == "]":
                in_class = False
            elif c == "/" and not in_class:
                i += 1
                while i < len(js) and js[i].isalpha():
                    i += 1
                return i
            elif c == "\n":
                return i
            i += 1
        return i

    def code(i: int, stop_at_brace: bool) -> int:
        depth, prev = 0, ""
        while i < len(js):
            c = js[i]
            if c in " \t\r\n":
                i += 1
                continue
            if js.startswith("//", i):
                j = js.find("\n", i)
                i = len(js) if j < 0 else j
                continue
            if js.startswith("/*", i):
                j = js.find("*/", i + 2)
                i = len(js) if j < 0 else j + 2
                continue
            if c in "'\"":
                s, i = string(i, c)
                out.append((s, False))
                prev = "a"
                continue
            if c == "`":
                s, i = template(i)
                out.append((s, True))
                prev = "a"
                continue
            if c == "/" and prev in regex_prev:
                i = skip_regex(i)
                prev = "a"
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                if stop_at_brace and depth == 0:
                    return i + 1
                depth -= 1
            prev = "a" if (c.isalnum() or c in "_$)]") else c
            i += 1
        return i

    code(0, False)
    return out


_PY_MSG = re.compile(
    r"(?:HTTPException\(\s*\d+\s*,|(?:Account|Group|AI)Error\(|ValueError\(|LicenseInfo\(\s*False\s*,|"
    r"\"(?:message|note|error|detail|reason|permission_note|pause_reason)\":|reason=|error=|pause_reason=|permission_note=|"
    r"AUTO_PERM_PAUSE\s*=|raise\s+\w+\()"
    r"\s*(f?)\"([^\"\n]*)\""
)


def extract() -> list[str]:
    col = _Collector()
    for name in ("index.html", "login.html"):
        s = (ROOT / "templates" / name).read_text(encoding="utf-8")
        s = re.sub(r"<!--.*?-->", "", s, flags=re.S)
        scripts = re.findall(r"<script>(.*?)</script>", s, flags=re.S)
        body = re.sub(r"<script>.*?</script>", "", s, flags=re.S)
        for m in re.finditer(r'(?:placeholder|title)="([^"]*)"', body):
            col.add(m.group(1))
        for seg in re.split(r"<[^>]*>", body):
            col.add(seg)
        for js in scripts:
            for lit, is_template in _js_literals(js):
                lit = lit.replace("\\n", " ")
                if VI.search(lit):
                    for m in re.finditer(r"(?:placeholder|title)=\\?[\"']([^\"'$]*)", lit):
                        col.add(m.group(1))
                    col.segments(lit, pieces=is_template)
    for f in [ROOT / "main.py", *sorted((ROOT / "core").glob("*.py"))]:
        if f.name.startswith("_"):
            continue
        for m in _PY_MSG.finditer(f.read_text(encoding="utf-8")):
            txt = m.group(2)
            if not VI.search(txt):
                continue
            if m.group(1):
                n = iter(range(99))
                txt = re.sub(r"\{[^{}]*\}", lambda _: "{%d}" % next(n), txt)
            col.add(txt.replace("\\n", " "))
    return col.keys


# ------------------------------------------------------------------- runtime
RUNTIME = r"""
(function () {
  'use strict';
  var LANGS = __LANGS__;
  var DICT = __DICT__;
  var VI_RE = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]/;
  var KEY = 'crm_lang';

  function detect() {
    try { var saved = localStorage.getItem(KEY); if (saved && LANGS[saved]) return saved; } catch (e) {}
    var list = (navigator.languages && navigator.languages.length) ? navigator.languages : [navigator.language || ''];
    for (var i = 0; i < list.length; i++) {
      var c = String(list[i] || '').toLowerCase().slice(0, 2);
      if (c === 'in') c = 'id';
      if (LANGS[c]) return c;
    }
    return 'en';
  }
  var LANG = detect();
  var D = LANG === 'vi' ? null : (DICT[LANG] || null);
  var PATS = [];
  function reEsc(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  if (D) {
    Object.keys(D).forEach(function (k) {
      if (!/\{\d+\}/.test(k)) return;
      var parts = k.split(/\{\d+\}/);
      PATS.push([new RegExp('^' + parts.map(reEsc).join('([\\s\\S]+?)') + '$'), D[k], k.length]);
    });
    PATS.sort(function (a, b) { return b[2] - a[2]; });
  }
  function norm(s) { return String(s).replace(/\s+/g, ' ').trim(); }
  function lookup(n) { return Object.prototype.hasOwnProperty.call(D, n) ? D[n] : undefined; }
  function tr(s, usePatterns) {
    if (!D || s == null) return s;
    var str = String(s); var n = norm(str);
    if (!n || !VI_RE.test(n)) return str;
    var out = lookup(n);
    if (out === undefined && usePatterns !== false) {
      for (var i = 0; i < PATS.length; i++) {
        var m = n.match(PATS[i][0]);
        if (m) {
          out = PATS[i][1].replace(/\{(\d+)\}/g, function (_, idx) {
            var cap = m[+idx + 1]; if (cap === undefined) return '';
            var t = lookup(norm(cap)); return t === undefined ? cap : t;
          });
          break;
        }
      }
    }
    if (out === undefined) return str;
    return str.match(/^\s*/)[0] + out + str.match(/\s*$/)[0];
  }
  window.tr = tr;
  window.CRM_LANG = LANG;
  if (!D) { window.addEventListener('DOMContentLoaded', mountSwitcher); return; }

  var SKIP = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, CODE: 1, PRE: 1 };
  function blocked(el) { return el && el.closest && el.closest('[data-no-i18n]'); }
  function trText(node) {
    var v = node.nodeValue;
    if (!v || !VI_RE.test(v)) return;
    var p = node.parentNode;
    if (p && (SKIP[p.nodeName] || blocked(p))) return;
    var r = tr(v);
    if (r !== v) node.nodeValue = r;
  }
  function trAttrs(el) {
    ['placeholder', 'title'].forEach(function (a) {
      var v = el.getAttribute && el.getAttribute(a);
      if (v && VI_RE.test(v)) { var r = tr(v); if (r !== v) el.setAttribute(a, r); }
    });
  }
  function walk(node) {
    if (node.nodeType === 3) { trText(node); return; }
    if (node.nodeType !== 1 || SKIP[node.nodeName] || node.hasAttribute('data-no-i18n')) return;
    trAttrs(node);
    for (var c = node.firstChild; c; c = c.nextSibling) walk(c);
  }
  new MutationObserver(function (records) {
    records.forEach(function (r) {
      if (r.type === 'characterData') trText(r.target);
      else if (r.type === 'attributes') { if (!blocked(r.target)) trAttrs(r.target); }
      else r.addedNodes.forEach(function (n) { if (!(n.parentNode && blocked(n.parentNode))) walk(n); });
    });
  }).observe(document.documentElement, { childList: true, subtree: true, characterData: true,
                                          attributes: true, attributeFilter: ['placeholder', 'title'] });
  ['alert', 'confirm'].forEach(function (fn) {
    var orig = window[fn].bind(window);
    window[fn] = function (msg) { return orig(tr(msg)); };
  });
  var origPrompt = window.prompt.bind(window);
  window.prompt = function (msg, def) { return origPrompt(tr(msg), def); };
  document.documentElement.lang = LANG === 'pt' ? 'pt-BR' : LANG;
  window.addEventListener('DOMContentLoaded', function () { walk(document.documentElement); document.title = tr(document.title); mountSwitcher(); });

  function mountSwitcher() {
    if (document.querySelector('.crm-lang-box')) return;
    var slots = document.querySelectorAll('[data-lang-slot]');
    function make(fixed) {
      var box = document.createElement('div');
      box.className = 'crm-lang-box';
      box.setAttribute('data-no-i18n', '');
      box.title = 'Language / Ngôn ngữ';
      box.style.cssText = (fixed ? 'position:fixed;right:14px;top:14px;z-index:2147483000;' : '') +
        'background:#fff;border:2px solid #6366f1;border-radius:10px;padding:5px 10px;font-size:15px;font-weight:600;' +
        'color:#0f172a;box-shadow:0 2px 10px rgba(0,0,0,.25);display:inline-flex;align-items:center;gap:6px';
      var sel = document.createElement('select');
      sel.style.cssText = 'border:0;background:transparent;font-size:15px;font-weight:600;color:#0f172a;outline:none;cursor:pointer';
      Object.keys(LANGS).forEach(function (code) {
        var o = document.createElement('option'); o.value = code; o.textContent = LANGS[code];
        if (code === LANG) o.selected = true; sel.appendChild(o);
      });
      sel.onchange = function () { try { localStorage.setItem(KEY, sel.value); } catch (e) {} location.reload(); };
      var ico = document.createElement('span'); ico.textContent = '🌐'; ico.style.fontSize = '18px';
      box.appendChild(ico);
      box.appendChild(sel);
      return box;
    }
    if (slots.length) { for (var i = 0; i < slots.length; i++) slots[i].appendChild(make(false)); }
    else document.body.appendChild(make(true));
  }
})();
"""


def load_dicts() -> dict[str, dict[str, str]]:
    dicts: dict[str, dict[str, str]] = {}
    for code in LANGS:
        if code == "vi":
            continue
        path = I18N_DIR / f"{code}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        clean: dict[str, str] = {}
        for k, v in data.items():
            if not v:
                continue
            if sorted(re.findall(r"\{\d+\}", k)) != sorted(re.findall(r"\{\d+\}", v)):
                raise SystemExit(f"[{code}] số chỗ trống {{n}} không khớp: {k!r} -> {v!r}")
            clean[k] = v
        dicts[code] = clean
    return dicts


def build() -> None:
    dicts = load_dicts()
    js = RUNTIME.replace("__LANGS__", json.dumps(LANGS, ensure_ascii=False))
    js = js.replace("__DICT__", json.dumps(dicts, ensure_ascii=False, separators=(",", ":")))
    # Bọc raw để Jinja không xử lý nội dung khi include vào template.
    OUT.write_text("{% raw %}" + js.strip() + "\n{% endraw %}\n", encoding="utf-8")
    sizes = ", ".join(f"{k}={len(v)}" for k, v in dicts.items())
    print(f"Đã tạo {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB; {sizes})")


def check() -> int:
    dicts = load_dicts()
    keys = extract()
    missing = 0
    for code, d in dicts.items():
        miss = [k for k in keys if k not in d]
        missing += len(miss)
        print(f"[{code}] thiếu {len(miss)} / {len(keys)}")
        for k in miss:
            print("   ", k)
    return 1 if missing else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if "--check" in sys.argv:
        raise SystemExit(check())
    build()
