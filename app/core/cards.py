# -*- coding: utf-8 -*-
# 字卡版型：影片後段的 MODEL 卡／商品資訊／短語／網址排版（照設計稿「實穿 Reels 字卡編排 mockup」）
# 每一層畫成一張 1080×1920 透明 PNG，引擎各自放一軌（進 CapCut 每層都能拖）
#
# 座標以設計稿的 405×720 為單位，乘 K 變成 1080×1920
# 層：model（每段跟著模特換、會左右閃人）、tag（短語）、info（品名／顏色／尺碼）、url（網址）

import math
import os
import re
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
MW, MH = 405, 720
K = W / MW
INK = "#1f1f1f"
WHITE = "#ffffff"
SITE = "WWW.VVDOUBLE.COM"

# IG 安全區（設計稿單位）：上 94、下 158、右側 56（下半部）
SAFE_TOP, SAFE_BOTTOM, SAFE_RIGHT = 94, 158, 56
URL_BOTTOM = 32   # 網址：照她以前成品的位置，置中貼近底部（約 CapCut y=-0.9）

LAYOUTS = [
    {"id": "01", "name": "標籤貼紙"},
    {"id": "02", "name": "細字幕條"},
    {"id": "03", "name": "大尺碼數字"},
    {"id": "04", "name": "括號註記"},
    {"id": "08", "name": "一行資訊"},
    {"id": "09", "name": "底線名字"},
    {"id": "16", "name": "打字機"},
    {"id": "17", "name": "引號尺碼"},
]
TAGS = ["精選單品", "HOT ITEMS", "BEST SELLER", "100% 實穿無修圖", "實品零想像"]

# 顏色名稱 → 色票（找不到的用灰色，介面上會提醒改）
COLOR_HEX = {
    "黑": "#1c1c1c", "白": "#f4f4f2", "米白": "#f1e9df", "米": "#efe3cf", "杏": "#e8d3b9", "奶茶": "#cfb49a",
    "卡其": "#b9a27a", "駝": "#c4a27a", "焦糖": "#b07a4e", "咖啡": "#6b4a32", "咖": "#6b4a32", "深咖": "#4a3224",
    "可可": "#5a3e32", "摩卡": "#8a6a55", "灰": "#9a9a9a", "深灰": "#5c5c5c", "淺灰": "#c8c8c8", "炭灰": "#444444",
    "藍": "#3f5f9a", "深藍": "#223a66", "淺藍": "#a9c3e3", "丹寧": "#4f6d9a", "牛仔": "#4f6d9a", "水藍": "#9fc5e8",
    "藏青": "#1f2d4e", "海軍藍": "#1f2d4e", "綠": "#4f7a4f", "墨綠": "#2f4f3f", "軍綠": "#6b6e3d", "橄欖": "#7a7a3a",
    "抹茶": "#a9b98a", "薄荷": "#bfe3d0", "粉": "#f1b8c4", "淺粉": "#f6d2da", "桃": "#f0a0a0", "紅": "#b2383c",
    "酒紅": "#722f37", "磚紅": "#a0523d", "橘": "#e08a3c", "黃": "#e8c547", "鵝黃": "#f3e4a0", "芥末": "#c9a227",
    "紫": "#7a5a9a", "薰衣草": "#c4b1e0", "紫羅蘭": "#8f6ab8", "酒紅色": "#722f37", "裸": "#e6cdbb", "膚": "#e6cdbb",
    "銀": "#c9c9c9", "金": "#c9a84c", "花": "#d8a9b8", "條紋": "#dddddd", "格紋": "#bfae9b",
}


def color_hex(name):
    n = re.sub(r"色$", "", (name or "").strip())
    if n in COLOR_HEX:
        return COLOR_HEX[n]
    for k in sorted(COLOR_HEX, key=len, reverse=True):
        if k and k in n:
            return COLOR_HEX[k]
    return ""


# ---------------- 字型 ----------------
def _font_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    base = getattr(sys, "_MEIPASS", None)
    for d in ([os.path.join(base, "core", "fonts")] if base else []) + [os.path.join(here, "fonts")]:
        if os.path.isdir(d):
            return d
    return os.path.join(here, "fonts")


FONT_FILES = {
    ("inter", 400): "Inter-Regular.ttf", ("inter", 500): "Inter-Medium.ttf", ("inter", 600): "Inter-SemiBold.otf",
    ("noto", 400): "NotoSansTC-Regular.ttf", ("noto", 600): "NotoSansTC-Bold.otf",
    ("serif", 600): "NotoSerifTC-SemiBold.ttf",
    ("corm-i", 500): "Cormorant-MediumItalic.ttf", ("corm-i", 600): "Cormorant-SemiBoldItalic.ttf",
    ("corm", 600): "Cormorant-SemiBold.ttf",
    ("mono", 400): "JetBrainsMono-Regular.ttf", ("mono", 700): "JetBrainsMono-Bold.ttf",
}
_FONT_CACHE = {}


def _font(fam, weight, px):
    """px＝設計稿像素；回傳畫布尺寸的字型"""
    if fam == "noto":
        weight = 600 if weight >= 500 else 400
    elif fam == "inter":
        weight = 600 if weight >= 600 else (500 if weight >= 500 else 400)
    elif fam == "corm-i":
        weight = 600 if weight >= 600 else 500
    elif fam in ("corm", "serif"):
        weight = 600
    elif fam == "mono":
        weight = 700 if weight >= 600 else 400
    size = max(1, int(round(px * K)))
    key = (fam, weight, size)
    if key not in _FONT_CACHE:
        p = os.path.join(_font_dir(), FONT_FILES[(fam, weight)])
        try:
            _FONT_CACHE[key] = ImageFont.truetype(p, size)
        except Exception:
            _FONT_CACHE[key] = ImageFont.load_default()
    return _FONT_CACHE[key]


def _is_cjk(ch):
    o = ord(ch)
    return o >= 0x2E80 or ch in "《》「」『』（）、，。；：！？・"


# ---------------- 畫布 ----------------
class Layer:
    """一層：文字（可帶陰影）＋實心形狀，全部畫在 1080×1920 透明底上"""

    def __init__(self):
        self.im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)
        self.shadow = Image.new("L", (W, H), 0)      # 要加陰影的文字先畫進這張遮罩
        self.sd = ImageDraw.Draw(self.shadow)
        self.used = False

    # --- 量測 ---
    @staticmethod
    def _runs(text, fam, weight, px):
        """把字串拆成 (字, 字型)：中文用 Noto 黑體，襯線體（Cormorant）旁的中文用宋體；其他用指定字型"""
        out = []
        serif = fam in ("corm", "corm-i")
        prev = ""
        for ch in text:
            cjk = _is_cjk(ch)
            if serif and prev and " " not in (prev, ch) and cjk != _is_cjk(prev):
                out.append((" ", _font(fam, weight, px * 0.5)))   # 中英交界留一點空隙
            f = _font("serif" if serif else "noto", weight, px) if (fam != "noto" and cjk) else _font(fam, weight, px)
            out.append((ch, f))
            prev = ch
        return out

    def width(self, text, fam="inter", weight=400, px=10, ls=0):
        runs = self._runs(text, fam, weight, px)
        w = 0.0
        for i, (ch, f) in enumerate(runs):
            w += f.getlength(ch)
            if i < len(runs) - 1:
                w += ls * K
        return w / K   # 設計稿單位

    @staticmethod
    def _metrics(fam, weight, px):
        f = _font(fam, weight, px)
        a, d = f.getmetrics()
        return a / K, d / K

    def text(self, x, y, text, fam="inter", weight=400, px=10, color=INK, ls=0, shadow=False, anchor="l",
             lh=None, baseline=None):
        """在設計稿座標 (x, y) 畫一行字。y 是行框頂端；lh 行高（設計稿 px，預設 1.25×字級）。
        anchor: l 左對齊 / r 以 x 為右邊 / c 以 x 為中心。回傳 (寬, 行高)"""
        runs = self._runs(text, fam, weight, px)
        wpx = self.width(text, fam, weight, px, ls)
        lh = lh if lh is not None else px * 1.25
        asc, desc = self._metrics(fam, weight, px)
        # 行框內垂直置中（照 CSS line-height 的做法）
        base = y + (lh - (asc + desc)) / 2 + asc if baseline is None else baseline
        if anchor == "r":
            x = x - wpx
        elif anchor == "c":
            x = x - wpx / 2
        cx = x * K
        by = base * K
        for i, (ch, f) in enumerate(runs):
            self.d.text((cx, by), ch, font=f, fill=color, anchor="ls")
            if shadow:
                self.sd.text((cx, by), ch, font=f, fill=255, anchor="ls")
            cx += f.getlength(ch) + ls * K
        self.used = True
        return wpx, lh

    def rich(self, x, y, parts, lh=None, shadow=False, anchor="l", gap=0):
        """同一行多段不同字型：parts=[(text, dict(fam,weight,px,color,ls)), ...]，共用同一條基線（照最大字級）"""
        total = sum(self.width(t, s.get("fam", "inter"), s.get("weight", 400), s.get("px", 10), s.get("ls", 0)) for t, s in parts)
        total += gap * (len(parts) - 1)
        if anchor == "r":
            x = x - total
        elif anchor == "c":
            x = x - total / 2
        big = max(parts, key=lambda p: p[1].get("px", 10))[1]
        asc, desc = self._metrics(big.get("fam", "inter"), big.get("weight", 400), big.get("px", 10))
        lh = lh if lh is not None else big.get("px", 10) * 1.25
        base = y + (lh - (asc + desc)) / 2 + asc
        cx = x
        for t, s in parts:
            w, _ = self.text(cx, y, t, s.get("fam", "inter"), s.get("weight", 400), s.get("px", 10), s.get("color", INK),
                             s.get("ls", 0), shadow, "l", lh, baseline=base)
            cx += w + gap
        return total, lh

    def rect(self, x0, y0, x1, y1, fill, radius=0, outline=None, width=1):
        box = [x0 * K, y0 * K, x1 * K, y1 * K]
        if radius:
            self.d.rounded_rectangle(box, radius=radius * K, fill=fill, outline=outline, width=max(1, int(round(width * K))))
        else:
            self.d.rectangle(box, fill=fill, outline=outline, width=max(1, int(round(width * K))))
        self.used = True

    def rrect_sides(self, x0, y0, x1, y1, fill, radius, left=True, right=True):
        """只圓某一側的矩形"""
        box = [x0 * K, y0 * K, x1 * K, y1 * K]
        self.d.rounded_rectangle(box, radius=radius * K, fill=fill,
                                 corners=(left, right, right, left))
        self.used = True

    def circle(self, cx, cy, r, fill, outline=None, width=1):
        self.d.ellipse([(cx - r) * K, (cy - r) * K, (cx + r) * K, (cy + r) * K], fill=fill, outline=outline,
                       width=max(1, int(round(width * K))))
        self.used = True

    def pill(self, x, y, text, bg=None, fg=INK, border=None, radius=3, pad=(2, 7), px=8, ls=1.5, anchor="l",
             fam="inter", weight=400):
        """標籤：bg 實心或 border 外框；回傳 (寬, 高)"""
        tw = self.width(text, fam, weight, px, ls)
        asc, desc = self._metrics(fam, weight, px)
        lh = px * 1.25
        w, h = tw + pad[1] * 2, lh + pad[0] * 2
        if anchor == "r":
            x = x - w
        elif anchor == "c":
            x = x - w / 2
        if bg:
            self.rect(x, y, x + w, y + h, bg, radius=min(radius, h / 2))
        if border:
            self.rect(x, y, x + w, y + h, None, radius=min(radius, h / 2), outline=border, width=1)
        self.text(x + pad[1], y + pad[0], text, fam, weight, px, fg, ls, False, "l", lh)
        return w, h

    def outline_text(self, x, y, text, fam, weight, px, color, stroke=1.5, ls=0, lh=None):
        """空心字（-webkit-text-stroke）"""
        runs = self._runs(text, fam, weight, px)
        lh = lh if lh is not None else px * 1.25
        asc, desc = self._metrics(fam, weight, px)
        base = y + (lh - (asc + desc)) / 2 + asc
        cx = x * K
        for ch, f in runs:
            self.d.text((cx, base * K), ch, font=f, fill=(0, 0, 0, 0), anchor="ls",
                        stroke_width=max(1, int(round(stroke * K))), stroke_fill=color)
            cx += f.getlength(ch) + ls * K
        self.used = True
        return self.width(text, fam, weight, px, ls), lh

    def finish(self):
        """陰影合成（text-shadow 0 1px 2px rgba(0,0,0,.45)）後回傳 RGBA"""
        if False and self.shadow.getbbox():
            sh = self.shadow.filter(ImageFilter.GaussianBlur(2 * K / 2))
            sh = sh.point(lambda v: int(v * 0.45))
            shadow_img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            shadow_img.putalpha(sh)
            dx, dy = 0, int(round(1 * K))
            moved = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            moved.paste(shadow_img, (dx, dy))
            out = Image.alpha_composite(moved, self.im)
            return out
        return self.im


def wrap(layer, text, fam, weight, px, max_w, ls=0):
    """中文逐字、英文逐詞換行"""
    lines, cur = [], ""
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9'’.\-]*\s*|\s+|.", text)
    for t in tokens:
        if layer.width(cur + t, fam, weight, px, ls) <= max_w or not cur:
            cur += t
        else:
            lines.append(cur.rstrip())
            cur = t.lstrip()
    if cur:
        lines.append(cur.rstrip())
    return lines or [""]


# ---------------- 資料整理 ----------------
SIZE_ORDER = ["XS", "S", "M", "L", "XL", "2L", "3L", "4L", "5L", "6L", "7L", "8L", "F"]


def size_range(specs):
    """['L','XL','2L',...] → 'L – 6L'；單一或 F 就照原字"""
    ss = [str(s).strip().upper().replace("XXL", "2L") for s in (specs or []) if str(s).strip()]
    ss = [s for s in ss if s]
    if not ss:
        return ""
    known = [s for s in ss if s in SIZE_ORDER]
    if len(known) >= 2:
        known.sort(key=SIZE_ORDER.index)
        return f"{known[0]} – {known[-1]}" if known[0] != known[-1] else known[0]
    return " / ".join(dict.fromkeys(ss))


def model_text(model):
    """'154cm · 92kg'"""
    parts = []
    if model.get("身高"):
        parts.append(f"{model['身高']}cm")
    if model.get("體重"):
        parts.append(f"{model['體重']}kg")
    return " · ".join(parts)


def size_label(size_text):
    """'著2L 舒適' / '上身F 下身M' → 顯示用尺碼 '2L'"""
    s = (size_text or "").strip()
    s = re.sub(r"^著", "", s)
    m = re.match(r"^([0-9]?X{0,3}[SMLF]|\d+L|F|FREE)\b", s.upper())
    if m:
        return m.group(1)
    return s.split()[0] if s else ""


def norm(d):
    """把引擎給的資料補齊預設值"""
    d = dict(d or {})
    d.setdefault("product", "")
    d.setdefault("colors", [])          # [{"name","hex"}]
    d.setdefault("size_range", "")
    d.setdefault("tag", TAGS[0])
    d.setdefault("tag2", "")
    d.setdefault("url", SITE)
    d.setdefault("variant", "dark")     # dark＝調整版（模特資訊深色）／white＝全白版
    d.setdefault("side", "left")        # 模特卡在哪一邊（避開人）
    d.setdefault("model", {"名字": "", "身高": "", "體重": ""})
    d.setdefault("size", "")
    return d


def _ink(d):
    return WHITE if d["variant"] == "white" else INK


def _sh(d):
    return False   # 不加陰影：縮圖和 CapCut 裡看起來像黑色細框


def _mx(d, left, w):
    """依 side 鏡射：左邊 left → 右邊時換成 405-left-w"""
    return left if d["side"] == "left" else MW - left - w


def _anchor(d):
    return "l" if d["side"] == "left" else "r"


def _ax(d, left):
    """錨點 x：左邊是 left，右邊是 405-left（配 anchor r）"""
    return left if d["side"] == "left" else MW - left


def _tag_ax(d, right):
    """短語跟模特卡相反邊：預設在 right:24（錨 r），模特卡到右邊時短語到 left:24"""
    return (MW - right, "r") if d["side"] == "left" else (right, "l")


# ---------------- 商品資訊區塊（各版型共用） ----------------
def info_block(L, d, bottom=168, left=24, right=70, lead=None, lead_gap=2, swatches=False, colors_as="names",
               url_inline=True, url_gap=2, center=False, top=None):
    """左下（或置中上方）的品名／顏色／尺碼／網址。lead=最上面的短語 (text, style dict) 或 None"""
    color = WHITE
    maxw = (MW - left - right) if not center else MW - 48
    name_lines = wrap(L, d["product"], "noto", 400, 11, maxw)
    rows = []   # (kind, payload, height)
    if lead:
        t, st = lead
        if st.get("pill"):
            rows.append(("pill", (t, st), 8 * 1.25 + 4 + st.get("mb", lead_gap)))
        else:
            rows.append(("text", (t, st), st.get("px", 8) * 1.25 + st.get("mb", lead_gap)))
    for ln in name_lines:
        rows.append(("name", ln, 11 * 1.5))
    # 顏色＋尺碼列
    rows.append(("meta", None, 9 * 1.25))
    if url_inline and d.get("url"):
        rows.append(("url", d["url"], 9 * 1.25 + url_gap))
    gap = 4
    total = sum(h for _, _, h in rows) + gap * (len(rows) - 1)
    y = (MH - bottom - total) if top is None else top
    x = left
    for kind, payload, h in rows:
        if kind == "pill":
            t, st = payload
            if center:
                L.pill(MW / 2, y, t, bg=st.get("bg", INK), fg=st.get("fg", WHITE), px=8, ls=1.5, anchor="c")
            else:
                L.pill(x, y, t, bg=st.get("bg", INK), fg=st.get("fg", WHITE), px=8, ls=1.5)
        elif kind == "text":
            t, st = payload
            L.text(MW / 2 if center else x, y, t, st.get("fam", "inter"), st.get("weight", 400), st.get("px", 8), color,
                   st.get("ls", 2.5), True, "c" if center else "l")
        elif kind == "name":
            L.text(MW / 2 if center else x, y, payload, "noto", 400, 11, color, 0, True, "c" if center else "l", lh=11 * 1.5)
        elif kind == "meta":
            parts = []
            cols = d.get("colors") or []
            if swatches and cols:
                parts.append(("swatches", cols))
            elif colors_as == "count" and cols:
                parts.append(("text", f"{len(cols)} COLORS"))
            elif colors_as == "names" and cols:
                parts.append(("text", " / ".join(c.get("name", "") for c in cols if c.get("name"))))
            if d.get("size_range"):
                parts.append(("text", f"SIZE {d['size_range']}"))
            # 量總寬
            widths = []
            for kind2, p in parts:
                if kind2 == "swatches":
                    widths.append(len(p) * 8 + (len(p) - 1) * 4)
                else:
                    widths.append(L.width(p, "inter", 400, 9, 1.5))
            dot_w = L.width("·", "inter", 400, 9, 1.5)
            total_w = sum(widths) + (len(parts) - 1) * (dot_w + 16)
            cx = (MW - total_w) / 2 if center else x
            for i, (kind2, p) in enumerate(parts):
                if kind2 == "swatches":
                    cy = y + h / 2
                    sx = cx
                    for c in p:
                        hx = c.get("hex") or "#bbbbbb"
                        lum = _lum(hx)
                        L.circle(sx + 4, cy, 4, hx, outline=("#ffffff99" if lum < 0.35 else "#00000040"), width=1)
                        sx += 12
                else:
                    L.text(cx, y, p, "inter", 400, 9, color, 1.5, True, "l")
                cx += widths[i]
                if i < len(parts) - 1:
                    cx += 8
                    L.text(cx, y, "·", "inter", 400, 9, color, 1.5, True, "l")
                    cx += dot_w + 8
        elif kind == "url":
            L.text(MW / 2 if center else x, y + url_gap, payload, "inter", 400, 9, color, 2.5, True, "c" if center else "l")
        y += h + gap
    return y


def _lum(hx):
    try:
        hx = hx.lstrip("#")
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255
    except Exception:
        return 0.5


def url_center(L, d, bottom=168):
    L.text(MW / 2, MH - bottom - 9 * 1.25, d["url"], "inter", 400, 9, WHITE, 2.5, True, "c")


# ---------------- 各版型 ----------------
def L01(d):
    ink = _ink(d)
    out = {}
    T = Layer()   # 短語（左上）
    tx, ta = (MW - 24, "r") if d["side"] == "left" else (24, "l")   # 短語跟貼紙相反邊
    T.text(tx, 104, d["tag"], "inter", 400, 8, ink, 2.5, _sh(d), ta)
    out["tag"] = T
    M = Layer()   # 貼紙（設計稿在 left:262 top:432，右邊；人在右邊時鏡到左邊）
    m = d["model"]
    name_w = M.width(m.get("名字", ""), "inter", 600, 12)
    hw = model_text(m)
    hw_w = M.width(hw, "inter", 400, 10)
    left_w = max(name_w, hw_w) + 20
    size_w = M.width(d["size"], "inter", 600, 15) + 20
    h = 7 + 12 * 1.25 + 10 * 1.25 + 7
    w = left_w + size_w
    x = 262 if d["side"] == "right" else MW - 262 - w   # 設計稿預設放右邊
    y = 432
    M.rrect_sides(x, y, x + w, y + h, "#ffffff", 8, True, True)
    M.rrect_sides(x + left_w, y, x + w, y + h, INK, 8, False, True)
    M.text(x + 10, y + 7, m.get("名字", ""), "inter", 600, 12, INK)
    M.text(x + 10, y + 7 + 12 * 1.25, hw, "inter", 400, 10, "#555555")
    M.text(x + left_w + 10, y + (h - 15 * 1.25) / 2, d["size"], "inter", 600, 15, WHITE)
    out["model"] = M
    I = Layer()
    info_block(I, d, url_inline=False, bottom=168, swatches=True)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L02(d):
    out = {}
    m = d["model"]
    # 細字幕條：貼左緣（右版貼右緣）
    B = Layer()
    nm = m.get("名字", "")
    hw = model_text(m)
    parts = [(nm, {"fam": "inter", "weight": 600, "px": 11, "color": INK}),
             ("|", None), (hw, {"fam": "inter", "weight": 400, "px": 11, "color": "#444444"}),
             ("|", None), ("WEARING", {"fam": "inter", "weight": 400, "px": 11, "color": "#444444"}),
             (d["size"], {"fam": "inter", "weight": 600, "px": 13, "color": INK, "pre": 5})]
    ws = []
    for t, s in parts:
        ws.append(1 if s is None else B.width(t, s["fam"], s["weight"], s["px"]))
    total = 0
    for (t, s), w in zip(parts, ws):
        total += (20 + 1) if s is None else w + (s.get("pre", 0))
    pad_l, pad_r = 28, 16
    h = 7 + 13 * 1.25 + 7
    bw = total + pad_l + pad_r
    bottom = 176
    y0 = MH - bottom - h
    if d["side"] == "left":
        x0 = -8
        B.rrect_sides(x0, y0, x0 + bw, y0 + h, (255, 255, 255, 235), 6, False, True)
        cx = x0 + pad_l
    else:
        x0 = MW + 8 - bw
        B.rrect_sides(x0, y0, x0 + bw, y0 + h, (255, 255, 255, 235), 6, True, False)
        cx = x0 + pad_r
    asc, desc = Layer._metrics("inter", 600, 13)
    for (t, s), w in zip(parts, ws):
        if s is None:
            B.rect(cx + 10, y0 + (h - 11) / 2, cx + 11, y0 + (h + 11) / 2, "#bbbbbb")
            cx += 21
        else:
            cx += s.get("pre", 0)
            B.text(cx, y0 + 7, t, s["fam"], s["weight"], s["px"], s["color"], 0, False, "l", lh=13 * 1.25)
            cx += w
    out["model"] = B
    T = Layer()
    ax, aa = (24, "l") if d["side"] == "left" else (MW - 24, "r")
    T.pill(ax, MH - 218 - (8 * 1.25 + 4), d["tag"], bg=INK, fg=WHITE, anchor=aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, top=104, center=True, url_inline=False)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L03(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    x = 22
    sw =M.width(d["size"], "inter", 600, 92, -3)
    mx = _mx(d, x, max(sw, 150))
    M.outline_text(mx, 104, d["size"], "inter", 600, 92, ink, stroke=1.5, ls=-3, lh=92 * 0.9)
    yy = 104 + 92 * 0.9 + 8
    line = " · ".join([p for p in [m.get("名字", ""), model_text(m)] if p])
    M.text(mx, yy, line, "inter", 400, 11, ink, 1.5, _sh(d))
    M.text(mx, yy + 11 * 1.25 + 2, "WEARING", "inter", 400, 9, ink, 2, _sh(d))
    out["model"] = M
    T = Layer()
    ax, aa = _tag_ax(d, 24)
    T.pill(ax, 104, d["tag"], border=ink, fg=ink, radius=999, pad=(2, 8), anchor=aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, url_inline=False, bottom=168, lead=(d["tag2"], {"px": 8, "ls": 2.5}) if d["tag2"] else None, colors_as="none")
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L04(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    l1 = f"( {m.get('名字', '')}, {m.get('身高', '')}cm )" if m.get("身高") else f"( {m.get('名字', '')} )"
    w1 = M.width(l1, "corm-i", 500, 26)
    w2 = M.width("wearing — ", "corm-i", 500, 20) + M.width(d["size"], "corm", 600, 20)
    l3 = " · ".join([p for p in [f"{m.get('體重', '')}KG" if m.get("體重") else "", (d["colors"][0]["name"] if d["colors"] else "")] if p])
    w3 = M.width(l3, "inter", 400, 9, 2)
    bw = max(w1, w2, w3)
    x = _mx(d, 26, bw)
    y = 104
    M.text(x, y, l1, "corm-i", 500, 26, ink, 0, _sh(d), lh=26 * 1.1)
    y += 26 * 1.1
    M.rich(x, y, [("wearing — ", {"fam": "corm-i", "weight": 500, "px": 20, "color": ink}),
                  (d["size"], {"fam": "corm", "weight": 600, "px": 20, "color": ink})], lh=20 * 1.2, shadow=_sh(d))
    y += 20 * 1.2 + 6
    M.text(x, y, l3, "inter", 400, 9, ink, 2, _sh(d))
    out["model"] = M
    T = Layer()
    ax, aa = _tag_ax(d, 26)
    T.text(ax, 104, f"[ {d['size_range']} ]" if d["size_range"] else "[ ]", "corm-i", 500, 18, ink, 0, _sh(d), aa)
    T.text(ax, 104 + 18 * 1.25 + 4, d["tag"], "inter", 400, 8, ink, 2.5, _sh(d), aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, url_inline=False, bottom=104, lead=(d["tag2"], {"fam": "corm-i", "weight": 500, "px": 13, "ls": 0}) if d["tag2"] else None, url_gap=44)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L08(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    line = " · ".join([p for p in [m.get("名字", ""), model_text(m)] if p]) + " · WEARING "
    w = M.width(line, "inter", 400, 11, 1) + M.width(d["size"], "inter", 600, 11, 1)
    x = _mx(d, 24, w)
    M.rich(x, 104, [(line, {"fam": "inter", "weight": 400, "px": 11, "color": ink, "ls": 1}),
                    (d["size"], {"fam": "inter", "weight": 600, "px": 11, "color": ink, "ls": 1})], shadow=_sh(d))
    out["model"] = M
    T = Layer()
    ax, aa = _tag_ax(d, 24)
    if d["variant"] == "white":
        T.pill(ax, 104, d["tag"], bg=WHITE, fg=INK, anchor=aa)
    else:
        T.pill(ax, 104, d["tag"], bg=INK, fg=WHITE, anchor=aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, url_inline=False, bottom=204, lead=(d["tag2"], {"px": 10, "ls": 2.5, "mb": 2}) if d["tag2"] else None, colors_as="count")
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L09(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    nm = m.get("名字", "")
    nw = M.width(nm, "inter", 500, 16, 1)
    sw = M.width(d["size"], "inter", 600, 30)
    bw = nw + 10 + sw
    x = _mx(d, 24, bw)
    # 名字＋底線（底線在名字下 3px），尺碼大字底部對齊
    name_h = 16 * 1.25
    size_h = 30 * 0.9
    base_y = 104 + max(name_h + 3 + 1.5, size_h)
    M.text(x, base_y - 1.5 - 3 - name_h, nm, "inter", 500, 16, ink, 1, _sh(d))
    M.rect(x, base_y - 1.5, x + nw, base_y, ink)
    M.text(x + nw + 10, base_y - size_h, d["size"], "inter", 600, 30, ink, 0, _sh(d), lh=size_h)
    M.text(x, 146, model_text(m), "inter", 400, 9, ink, 2, _sh(d))
    out["model"] = M
    T = Layer()
    ax, aa = _tag_ax(d, 24)
    T.pill(ax, 104, d["tag"], border=ink, fg=ink, radius=999, pad=(2, 8), anchor=aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, url_inline=False, bottom=168, lead=(d["tag2"], {"px": 8, "ls": 2.5}) if d["tag2"] else None, swatches=True)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L16(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    rows = [f"model  {m.get('名字', '')}", f"height {m.get('身高', '')}cm" if m.get("身高") else "",
            f"weight {m.get('體重', '')}kg" if m.get("體重") else ""]
    rows = [r for r in rows if r]
    bw = max([M.width(r, "mono", 400, 10, .5) for r in rows] + [M.width("size   ", "mono", 400, 10, .5) + M.width(d["size"], "mono", 700, 10, .5) + 8,
              M.width("// " + d["tag2"], "mono", 400, 9, 1.5)])
    x = _mx(d, 24, bw)
    y = 104
    lh = 10 * 1.7
    for r in rows:
        M.text(x, y, r, "mono", 400, 10, ink, .5, _sh(d), lh=lh)
        y += lh
    w, _ = M.rich(x, y, [("size   ", {"fam": "mono", "weight": 400, "px": 10, "color": ink, "ls": .5}),
                         (d["size"], {"fam": "mono", "weight": 700, "px": 10, "color": ink, "ls": .5})], lh=lh, shadow=_sh(d))
    # 游標
    cy = y + lh / 2
    M.rect(x + w + 2, cy - 5.5 + 1, x + w + 8, cy + 5.5 + 1, ink)
    y += lh + 8
    M.text(x, y, "// " + d["tag2"], "mono", 400, 9, ink, 1.5, _sh(d))
    out["model"] = M
    I = Layer()
    info_block(I, d, url_inline=False, bottom=168, lead=(d["tag2"], {"pill": True, "bg": INK, "fg": WHITE, "mb": 16}) if d["tag2"] else None)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


def L17(d):
    ink = _ink(d)
    out = {}
    M = Layer()
    m = d["model"]
    qw = M.width("“", "corm", 600, 46)
    sw = M.width(d["size"], "corm", 600, 34)
    bw = qw * 2 + sw + 8
    x = _mx(d, 24, bw)
    # 引號 opacity .6
    qc = ink + "99" if ink.startswith("#") and len(ink) == 7 else ink
    y = 104
    M.rich(x, y, [("“", {"fam": "corm", "weight": 600, "px": 46, "color": qc}),
                  (d["size"], {"fam": "corm", "weight": 600, "px": 34, "color": ink}),
                  ("”", {"fam": "corm", "weight": 600, "px": 46, "color": qc})], lh=34, gap=4, shadow=_sh(d))
    line = " · ".join([p for p in [m.get("名字", ""), model_text(m)] if p])
    M.text(_mx(d, 26, M.width(line, "inter", 400, 9, 2)), 150, line, "inter", 400, 9, ink, 2, _sh(d))
    out["model"] = M
    T = Layer()
    ax, aa = _tag_ax(d, 24)
    T.text(ax, 104, d["tag"].lower() if re.fullmatch(r"[A-Za-z0-9 %]+", d["tag"]) else d["tag"], "corm-i", 500, 13, ink, 0, _sh(d), aa)
    out["tag"] = T
    I = Layer()
    info_block(I, d, url_inline=False, bottom=168, lead=(d["tag2"], {"px": 8, "ls": 2.5}) if d["tag2"] else None, swatches=True)
    out["info"] = I
    U = Layer()
    url_center(U, d, bottom=URL_BOTTOM)
    out["url"] = U
    return out


# 第二句短語（商品資訊區上方那行）的預設；介面可自由輸入
TAG2_DEFAULT = {"03": "100% 實穿無修圖", "04": "hot items", "08": "實品零想像", "09": "BEST SELLER", "16": "HOT ITEMS", "17": "精選單品 · 實品零想像"}

BUILDERS = {"01": L01, "02": L02, "03": L03, "04": L04, "08": L08, "09": L09, "16": L16, "17": L17}


def render(layout_id, data, out_dir, prefix="card", layers=None):
    """畫出各層 PNG，回傳 {層名: 檔案路徑}；層名 model / tag / info / url；layers 指定只存哪幾層"""
    d = norm(data)
    d["tag2"] = d.get("tag2") or TAG2_DEFAULT.get(str(layout_id), "")
    fn = BUILDERS.get(str(layout_id))
    if not fn:
        return {}
    built = fn(d)
    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    for name, L in built.items():
        if not L.used or (layers and name not in layers):
            continue
        im = L.finish()
        p = os.path.join(out_dir, f"{prefix}_{layout_id}_{name}.png")
        im.save(p)
        paths[name] = p
    return paths


_PREVIEW_LOCK = __import__("threading").Lock()


def preview(layout_id, data, bg=None, size=(270, 480)):
    """合成預覽圖（給介面縮圖用）：bg 可為 PIL 圖或 None（深灰底）。用一半解析度畫，快 4 倍"""
    global W, H, K
    d = norm(data)
    d["tag2"] = d.get("tag2") or TAG2_DEFAULT.get(str(layout_id), "")
    fn = BUILDERS.get(str(layout_id))
    with _PREVIEW_LOCK:
        W0, H0, K0 = W, H, K
        W, H, K = 540, 960, 540 / MW
        try:
            base = Image.new("RGBA", (W, H), (60, 60, 60, 255))
            if bg is not None:
                b = bg.convert("RGB")
                r = max(W / b.width, H / b.height)
                b = b.resize((int(b.width * r) + 1, int(b.height * r) + 1), Image.BILINEAR)
                base.paste(b, ((W - b.width) // 2, (H - b.height) // 2))
            if fn:
                for name, L in fn(d).items():
                    if L.used:
                        base = Image.alpha_composite(base, L.finish())
        finally:
            W, H, K = W0, H0, K0
    return base.resize(size, Image.BILINEAR)
