# 講解影片（口播）模式：一支主講片段 → 自動剪掉空拍（沒人講話的段落）→ 保留原聲的 CapCut 草稿
# 跟實穿快剪（engine.py）分開：不跟音樂拍子、不靜音、不挑段，長度照講話

import os
import re
import tempfile
import subprocess

import pycapcut as cc
from pycapcut import TextStyle, ClipSettings, TextBackground, SEC

try:
    from . import generator as g
    from . import vision
except ImportError:
    import generator as g
    import vision


def _log(cb, msg):
    if cb:
        try:
            cb(msg)
        except Exception:
            pass


def _levels(path, hop=0.02, start=None, end=None):
    """音軌 → 每 hop 秒一個 dBFS 音量（16kHz 單聲道 PCM 用 numpy 算），回傳 (levels ndarray, hop, duration)
    start/end 給了就只讀那一段（整場直播切款用）"""
    import numpy as np
    pre = []
    if start is not None:
        pre += ["-ss", f"{max(0.0, float(start)):.3f}"]
        if end is not None:
            pre += ["-t", f"{max(0.1, float(end) - float(start)):.3f}"]
    r = subprocess.run([vision._ffmpeg(), "-hide_banner"] + pre + ["-i", path, "-vn", "-ac", "1", "-ar", "16000",
                        "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                       capture_output=True, timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    pcm = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if pcm.size == 0:
        return None, hop, 0.0
    n = int(16000 * hop)
    k = pcm.size // n
    frames = pcm[: k * n].reshape(k, n)
    rms = np.sqrt((frames ** 2).mean(1)) + 1e-7
    return 20 * np.log10(rms), hop, pcm.size / 16000.0


def detect_speech(path, noise_db=None, min_silence=0.45, pad=0.12, min_keep=0.4, start=None, end=None):
    """找空拍：門檻用這支影片自己的底噪算（底噪 +10dB，介於 -48～-26dB），不用人選收音環境。
    回傳 (keep_ranges[(start,end)], silences[(start,end)], duration, threshold_db)，單位秒
    start/end：只看原片的這一段（回傳的時間仍是原片時間，duration 是 end）"""
    import numpy as np
    if start is not None:
        lv, hop, duration = _levels(path, start=start, end=end)
        off = float(start)
    else:
        lv, hop, duration = _levels(path)
        off = 0.0
    if lv is None or duration <= 0:
        return [], [], duration, noise_db or -35.0
    if noise_db is None:
        floor = float(np.percentile(lv, 8))          # 最安靜的 8%：底噪
        loud = float(np.percentile(lv, 90))          # 講話時的音量
        noise_db = max(-48.0, min(-26.0, floor + max(10.0, (loud - floor) * 0.35)))
    quiet = lv < noise_db
    # 連續安靜 ≥ min_silence 才算空拍
    silences = []
    i, n = 0, len(quiet)
    need = int(round(min_silence / hop))
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        if j - i >= need:
            silences.append((i * hop, j * hop))
        i = j
    # 空拍前後各留 pad，剩下的就是要保留的段
    keep, t = [], 0.0
    for s, e in silences:
        ks, ke = t, s + pad
        if ke - ks >= min_keep:
            keep.append((max(0.0, ks), min(duration, ke)))
        t = max(t, e - pad)
    if duration - t >= min_keep:
        keep.append((t, duration))
    # 整支都沒偵測到聲音（例如沒收音）→ 整支保留
    # 幾乎整支都被判成空拍（沒收到音、或根本沒講話）→ 整支保留，不要剪成碎片
    if duration > 0 and (not keep or sum(b - a for a, b in keep) < 0.2 * duration):
        keep, silences = [(0.0, duration)], []
    if off:
        keep = [(a + off, b + off) for a, b in keep]
        silences = [(a + off, b + off) for a, b in silences]
        duration = duration + off
    return keep, silences, duration, noise_db


FILLERS = {"嗯", "啊", "呃", "欸", "那個", "就是", "然後", "等一下", "等等", "重來", "再來", "再來一次", "再一次", "不對", "重講", "重新", "好", "OK", "ok", "齁", "喔"}
RETAKE_CUES = ("重來", "再來一次", "再一次", "重講", "不對", "等一下", "重新", "NG", "ng", "卡")
# 直播時對小幫手／觀眾講的話（不是介紹內容）→ 整句剪掉
ASIDE_STRONG = ("小幫手", "幫我po", "幫我PO", "幫我Po", "幫我貼", "幫我放", "幫我key", "幫我打", "留言區", "直播間", "加入直播")
ASIDE_SOFT = ("聽得到嗎", "看得到嗎", "聲音有沒有", "有沒有聲音", "麥克風", "等我一下", "剛進來的", "歡迎", "幫我拿", "幫我看")


def _clean(t):
    return re.sub(r"[\s，。、！？!?.,…~～「」『』（）()\-—:：;；\"'“”]", "", t or "")


def _strip_fillers(c):
    """去掉句尾／句首的語助詞（講壞的那次常以「嗯」「那個」收尾）"""
    changed = True
    while changed and c:
        changed = False
        for f in sorted(FILLERS, key=len, reverse=True):
            if c.endswith(f) and len(c) > len(f):
                c, changed = c[:-len(f)], True
            if c.startswith(f) and len(c) > len(f):
                c, changed = c[len(f):], True
    return c


def _similar(a, b):
    import difflib
    a, b = _strip_fillers(_clean(a)), _strip_fillers(_clean(b))
    if not a or not b:
        return 0.0
    # 講到一半重講：前一次（去掉語助詞後）是後一次的開頭
    if len(a) >= 4 and b.startswith(a):
        return 1.0
    if len(a) >= 4 and (a in b or b in a):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def extract_audio_b64(path, kbps=48):
    """口播音軌 → 16kHz 單聲道 mp3 → base64（傳雲端做語音轉字）"""
    import base64
    r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
                        "-b:a", f"{kbps}k", "-f", "mp3", "-"],
                       capture_output=True, timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError("抽不出音軌")
    return base64.b64encode(r.stdout).decode("ascii")


OPENING_DETAIL = ["釦子", "鈕扣", "扣子", "細節", "質感", "布料", "材質", "車線", "蕾絲", "領口", "袖口", "口袋", "拉鍊", "近看", "摸起來", "厚度", "刺繡", "花邊", "綁帶", "繫帶", "腰帶", "鬆緊", "袖子", "壓扣", "壓釦", "暗扣", "暗釦", "鈕釦", "內裡", "裡布", "縫線", "走線", "標籤", "吊牌", "織帶"]
OPENING_OK = ["這件", "這款", "這一件", "今天", "介紹", "版型", "整體", "整件", "我個人", "我自己", "我們的", "新品", "外套", "上衣", "褲", "裙", "洋裝", "背心", "襯衫", "毛衣", "針織", "大衣", "套裝"]


def _ranges_from_flags(sentences):
    """依每句的 keep 旗標算出要剪掉的原片時間範圍（連前後空檔一起剪，不留碎片）"""
    drop, i, n = [], 0, len(sentences)
    while i < n:
        if sentences[i]["keep"]:
            i += 1
            continue
        j = i
        while j + 1 < n and not sentences[j + 1]["keep"]:
            j += 1
        a0 = sentences[i - 1]["end"] if i > 0 else 0.0
        b0 = sentences[j + 1]["start"] if j + 1 < n else sentences[j]["end"] + 0.5
        drop.append((max(sentences[i]["start"] - 0.3, a0 + 0.1) if i > 0 else 0.0, max(sentences[j]["end"], b0 - 0.1)))
        i = j + 1
    return drop


def enforce_opening(sentences, look=4):
    """開頭不能先講細節：前幾句（look 句內）如果先講釦子／袖子這種細節、後面才有整體介紹的句子，把前面的細節句剪掉。
    回傳剪掉幾句"""
    kept = [x for x in sentences if x.get("keep", True)]
    if len(kept) < 2:
        return 0
    def is_detail(t):
        return any(w in t for w in OPENING_DETAIL) and not any(w in t for w in ("版型", "整體", "整件"))
    def is_overview(t):
        return (not is_detail(t)) and any(w in t for w in OPENING_OK)
    first_ok = next((i for i, x in enumerate(kept[:look + 1]) if is_overview(x["text"])), None)
    if first_ok is None or first_ok == 0:
        return 0
    n = 0
    for x in kept[:first_ok]:
        if is_detail(x["text"]) or len(_clean(x["text"])) <= 6:   # 開頭的細節句、以及卡在前面的短句（OK那／好）一起拿掉
            x["keep"], x["reason"] = False, "開頭細節"
            n += 1
    return n


def plan_sentences(segments, keep, retakes=True):
    """逐句標記：留／剪（空拍、語助詞、重講的前一次）。segments: [{start,end,text}]；keep: 空拍剪完的保留段
    回傳 (sentences[{start,end,text,keep,reason}], drop_ranges[(s,e)])"""
    sents = []
    for sg in segments:
        t = (sg.get("text") or "").strip()
        if not t:
            continue
        sents.append({"start": float(sg["start"]), "end": float(sg["end"]), "text": t, "keep": True, "reason": ""})
    # 1. 只有語助詞／口令的句子
    for s in sents:
        c = _clean(s["text"])
        if c and (c in FILLERS or all(ch in "嗯啊呃欸喔齁哦" for ch in c)):
            s["keep"], s["reason"] = False, "語助詞"
    # 1b. 對小幫手／觀眾講的話（直播旁白）
    for s in sents:
        if not s["keep"]:
            continue
        t = s["text"]
        if any(c in t for c in ASIDE_STRONG) or (len(_clean(t)) <= 20 and any(c in t for c in ASIDE_SOFT)):
            s["keep"], s["reason"] = False, "旁白"
    if retakes:
        # 2. 喊「重來／不對」→ 這句和前一句（講壞的那次）都剪
        for i, s in enumerate(sents):
            if not s["keep"]:
                continue
            c = _clean(s["text"])
            if len(c) <= 8 and any(cue in c for cue in RETAKE_CUES):
                s["keep"], s["reason"] = False, "口令"
                j = i - 1
                while j >= 0 and not sents[j]["keep"]:
                    j -= 1
                if j >= 0:
                    sents[j]["keep"], sents[j]["reason"] = False, "重講前一次"
        # 3. 相鄰（中間最多隔一句）內容重複 → 留後面那次
        n = len(sents)
        for i in range(n):
            if not sents[i]["keep"]:
                continue
            for j in range(i + 1, min(n, i + 3)):
                if not sents[j]["keep"]:
                    continue
                if _similar(sents[i]["text"], sents[j]["text"]) >= 0.6:
                    sents[i]["keep"], sents[i]["reason"] = False, "重講前一次"
                    break
    # 要剪的句子：連同前後的空檔一起剪（從上一句留下的結尾，剪到下一句留下的開頭），不留碎片
    drop = []
    i, n = 0, len(sents)
    while i < n:
        if sents[i]["keep"]:
            i += 1
            continue
        j = i
        while j + 1 < n and not sents[j + 1]["keep"]:
            j += 1
        a = sents[i - 1]["end"] if i > 0 else 0.0
        b = sents[j + 1]["start"] if j + 1 < n else sents[j]["end"] + 0.5
        # 留一點呼吸：上一句尾巴後 0.1s 開始剪，到下一句開頭前 0.1s
        drop.append((max(sents[i]["start"] - 0.3, a + 0.1) if i > 0 else 0.0, max(sents[j]["end"], b - 0.1)))
        i = j + 1
    return sents, drop


def subtract(keep, drop):
    """保留段扣掉要剪的句子時間"""
    out = []
    for a, b in keep:
        pieces = [(a, b)]
        for ds, de in drop:
            nxt = []
            for pa, pb in pieces:
                if de <= pa or ds >= pb:
                    nxt.append((pa, pb))
                    continue
                if ds > pa:
                    nxt.append((pa, ds))
                if de < pb:
                    nxt.append((de, pb))
            pieces = nxt
        out.extend([(x, y) for x, y in pieces if y - x >= 0.25])
    return out


TAGS = ["近拍", "背面", "全身", "另一色", "下身", "細節"]
TAG_WORDS = {
    "近拍": ["釦子", "鈕扣", "扣子", "細節", "質感", "布料", "材質", "車線", "蕾絲", "領口", "袖口", "口袋", "拉鍊", "近看", "摸起來", "厚度", "刺繡", "花邊", "綁帶", "繫帶", "腰帶", "鬆緊"],
    "細節": ["釦子", "鈕扣", "細節", "質感", "布料", "材質", "領口", "袖口", "口袋", "拉鍊", "近看", "摸起來", "厚度", "刺繡", "花邊", "腰帶", "鬆緊"],
    "背面": ["背面", "後面", "轉過來", "轉一圈", "背後", "後背", "背影", "後面的"],
    "全身": ["比例", "全身", "整體", "版型", "長度", "下擺", "整件", "身形", "顯瘦", "遮肉"],
    "另一色": ["另一色", "另外一色", "另一個顏色", "另外一個顏色", "還有一色", "兩色", "三色", "顏色", "米白", "黑色", "白色", "灰色", "卡其", "杏色", "奶茶", "粉色", "藍色", "紅色", "咖啡", "深色", "淺色"],
    "下身": ["下身", "褲子", "褲", "裙子", "裙", "搭配", "搭", "下半身", "長裙", "寬褲"],
}


def _font(size):
    from PIL import ImageFont
    cands = [r"C:\Windows\Fonts\msjhbd.ttc", r"C:\Windows\Fonts\msjh.ttc", "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"]
    for c in cands:
        if os.path.exists(c):
            try:
                return ImageFont.truetype(c, size)
            except Exception:
                pass
    return ImageFont.load_default()


def make_product_card(img_path, name, price, out_path, w=420, h=None):
    """白底商品卡 PNG：圖（3:4）＋品名兩行＋價格。給 CapCut 當圖片素材疊左上角"""
    from PIL import Image, ImageDraw
    pad = 18
    iw, ih = w - pad * 2, int((w - pad * 2) * 4 / 3)
    h = h or (pad + ih + 14 + 38 * 2 + 10 + 44 + pad)
    card = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    d = ImageDraw.Draw(card)
    try:
        im = Image.open(img_path).convert("RGB")
        r = max(iw / im.width, ih / im.height)
        im = im.resize((max(1, int(im.width * r)), max(1, int(im.height * r))))
        x0, y0 = (im.width - iw) // 2, (im.height - ih) // 2
        im = im.crop((x0, y0, x0 + iw, y0 + ih))
        card.paste(im, (pad, pad))
    except Exception:
        d.rectangle((pad, pad, pad + iw, pad + ih), fill=(235, 235, 235))
    f1, f2 = _font(30), _font(34)
    # 品名最多兩行
    lines, cur = [], ""
    for ch in name:
        if d.textlength(cur + ch, font=f1) > iw:
            lines.append(cur)
            cur = ch
            if len(lines) == 2:
                break
        else:
            cur += ch
    if len(lines) < 2 and cur:
        lines.append(cur)
    if len(lines) == 2 and d.textlength(lines[1], font=f1) > iw - 30:
        lines[1] = lines[1][:-1] + "…"
    y = pad + ih + 14
    for ln in lines:
        d.text((pad, y), ln, fill=(30, 30, 30), font=f1)
        y += 38
    if price:
        d.text((pad, h - pad - 44), f"${int(price):,}", fill=(20, 20, 20), font=f2)
    card.save(out_path)
    return out_path


def _match_tag(text, tags_available):
    """句子對到哪個穿插標籤（優先比較長／專一的字）"""
    for tag in ("背面", "另一色", "下身", "近拍", "細節", "全身"):
        if tag not in tags_available:
            continue
        for w in TAG_WORDS.get(tag, []):
            if w in text:
                return tag
    return None


def plan_brolls(brolls, sentences, keep, min_gap=4.0, each=2.4):
    """穿插畫面要插在輸出時間軸的哪裡。brolls: [{path, dur, tag}]；sentences: 轉字句（原片時間）；keep: 保留段
    回傳 [{"at": 輸出秒, "dur", "path", "tag", "why"}]；每支最多用一次、彼此至少隔 min_gap 秒、不放在最前 1.5 秒"""
    # 原片時間 → 輸出時間
    def to_out(t):
        acc = 0.0
        for a, b in keep:
            if t < a:
                return acc
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return acc
    total = sum(b - a for a, b in keep)
    pool = [dict(x) for x in brolls if x.get("path")]
    used, plan, last_at = set(), [], -99.0
    if sentences:
        for sn in sentences:
            if not sn.get("keep", True):
                continue
            tags_left = {x.get("tag") or "細節" for i, x in enumerate(pool) if i not in used}
            tag = _match_tag(sn.get("text", ""), tags_left)
            if not tag:
                continue
            idx = next((i for i, x in enumerate(pool) if i not in used and (x.get("tag") or "細節") == tag), None)
            if idx is None:
                continue
            at = to_out(sn["start"]) + 0.3
            if at < 1.5 or at - last_at < min_gap:
                continue
            du = min(each, float(pool[idx].get("dur") or each), max(0.8, to_out(sn["end"]) - at))
            if du < 0.8 or at + du > total - 0.5:
                continue
            plan.append({"at": round(at, 2), "dur": round(du, 2), "path": pool[idx]["path"], "tag": tag, "why": sn.get("text", "")[:20]})
            used.add(idx)
            last_at = at
    # 沒對到的：平均分散在沒放的位置（第一支以後、最後 3 秒以前）
    rest = [i for i in range(len(pool)) if i not in used]
    if rest and total > 10:
        slots = len(rest)
        for k, i in enumerate(rest):
            at = total * (k + 1) / (slots + 1)
            # 避開已排的
            if any(abs(at - q["at"]) < min_gap for q in plan):
                at += min_gap
            if at < 1.5 or at + each > total - 1.0:
                continue
            plan.append({"at": round(at, 2), "dur": round(min(each, float(pool[i].get("dur") or each)), 2), "path": pool[i]["path"], "tag": pool[i].get("tag") or "細節", "why": "平均分配"})
    plan.sort(key=lambda q: q["at"])
    return plan


FONT_HUNINN = os.path.join(g.HERE, "fonts", "jf-openhuninn-2.1.ttf")
FONT_NOTO_BOLD = os.path.join(g.HERE, "fonts", "NotoSansTC-Bold.otf")
# 每支講解影片固定的主標（照 Vivian 在 CapCut 調的：思源黑體粗、15、黃字、字距 -2、行距 -1、高度 210%、黑描邊 4、位置 X46 Y1443）
TALK_TITLE = "☆新品直播精華☆"
TALK_TITLE_STYLE = {"size": 15.0, "color": (1.0, 0.93, 0.25), "letter_spacing": -2, "line_spacing": -1,
                    "scale_x": 1.0, "scale_y": 2.1, "transform_x": 46 / 1080, "transform_y": 1443 / 1920, "border": 4}
TALK_NAME_Y = -1502 / 1920     # 商品名稱（Vivian 在 CapCut 調的：Y -1502、字級 15×33%、字距 2）
TALK_SITE_Y = -1652 / 1920     # 網址（Y -1652、字級 4、字距 2）

SUB_STYLES = {
    # 名稱: (字色 RGB 0~1, 底色 hex 或 None, 底透明度, 字型檔 或 None, 描邊)
    "white_black": {"label": "白字黑底", "color": (1.0, 1.0, 1.0), "bg": "#000000", "alpha": 0.72, "font": None, "border": False},
    "huninn_orange": {"label": "粉圓體 橘底", "color": (1.0, 1.0, 1.0), "bg": "#E49700", "alpha": 1.0, "font": FONT_HUNINN, "border": False},
    "huninn_white": {"label": "粉圓體 白底黑字", "color": (0.1, 0.1, 0.1), "bg": "#FFFFFF", "alpha": 1.0, "font": FONT_HUNINN, "border": False},
    "huninn_outline": {"label": "粉圓體 描邊無底", "color": (1.0, 1.0, 1.0), "bg": None, "alpha": 0, "font": FONT_HUNINN, "border": True},
}


# 斷句用：這些詞通常是一個片語的開頭，在它「前面」斷
_LEAD = ("然後", "所以", "但是", "可是", "因為", "如果", "可以", "就是", "這個", "那個", "這件", "這款", "我們", "你們", "大家", "其實", "而且",
         "還有", "或是", "或者", "比較", "非常", "不過", "另外", "像是", "例如", "建議", "推薦", "搭配", "穿起來", "我覺得", "我會", "你會", "你可以",
         "今天", "現在", "假設", "基本上", "給大家", "整體", "上身", "下身", "袖子", "領口", "腰", "版型", "尺寸", "尺碼", "顏色", "材質", "布料", "長度")
_LEAD1 = "我你他她它這那"
# 這些字常是句尾，在它「後面」斷
_TAIL = "了嗎吧喔呢啊耶齁哦嘛囉"
_PUNC = "，。、！？!?；;：:…,."


_jieba = None


def _word_bounds(text):
    """jieba 斷詞 → 詞邊界的字索引集合（在這些位置斷才不會把一個詞切成兩半）"""
    global _jieba
    try:
        if _jieba is None:
            import jieba
            jieba.setLogLevel(60)
            big = os.path.join(g.HERE, "dict.txt.big")   # 繁體詞典（預設詞典是簡體導向，「這邊然後」會切錯）
            if os.path.exists(big):
                jieba.set_dictionary(big)
            try:
                jieba.dt.tmp_dir = tempfile.gettempdir()
            except Exception:
                pass
            for w in ("釦子", "牛仔褲", "小幫手", "短版", "長版", "顯瘦", "修身", "寬鬆", "酒紅色", "卡其色", "米白色", "實穿", "版型", "尺碼"):
                jieba.add_word(w)
            _jieba = jieba
        b, pos = set(), 0
        for w in _jieba.lcut(text):
            pos += len(w)
            b.add(pos)
        return b
    except Exception:
        return None


def _break_score(text, k, gaps=None, bounds=None):
    """在第 k 個字後面斷的分數（越高越適合）。gaps[k]：第 k 個字後的停頓秒數（有逐字時間才有）；bounds：詞邊界"""
    if k <= 0 or k >= len(text):
        return -99
    sc = 0.0
    if bounds is not None:
        sc += 3 if k in bounds else -10     # 不要把一個詞切成兩半
    if text[k - 1] in _PUNC:
        sc += 12
    if gaps:
        g = gaps[k - 1] if k - 1 < len(gaps) else 0
        if g >= 0.6:
            sc += 10
        elif g >= 0.3:
            sc += 6
        elif g >= 0.15:
            sc += 2
    rest = text[k:]
    if any(rest.startswith(w) for w in _LEAD):
        sc += 5
    elif rest[0] in _LEAD1:
        sc += 2
    if text[k - 1] in _TAIL:
        sc += 3
    # 不要把「不／很／太／也／都／就／會／是／在／跟／和／的」留在上一張結尾（它們黏著後面的字）
    if text[k - 1] in "不很太也都就會是在跟和把被讓給到有沒要想穿選買拿摸很超蠻滿個件雙條款種些點":
        sc -= 10
    if text[k].isdigit():
        sc -= 8
    # 連接詞要帶著後面的話一起走，不要掛在上一張結尾
    if any(text[:k].endswith(w) for w in ("然後", "所以", "但是", "可是", "因為", "如果", "而且", "還有", "或是", "可以", "就是", "比較", "非常", "其實", "不過")):
        sc -= 8
    # 英數跟後面的單位（F號、M碼、165公分）不拆
    if text[k - 1].isascii() and text[k - 1].isalnum() and (text[k].isascii() and text[k].isalnum() or text[k] in "號碼件公吋"):
        sc -= 12
    return sc


_BAD_START = ("起來", "一下", "的話", "出來", "進去", "一點", "一些", "以後", "之後", "之前", "而已", "起來很", "得到", "不到")


def _split_text(text, max_chars, gaps=None):
    """把一段文字切成每張 ≤ max_chars 的字幕。動態規劃挑一組斷點：斷點分數高、張數少、每張長度平均"""
    text = text.strip()
    n = len(text)
    if n <= max_chars:
        return [text]
    PIECE_PEN = 10.0
    NEG = -1e9
    bounds = _word_bounds(text)
    dp = [NEG] * (n + 1)
    prev = [-1] * (n + 1)
    dp[0] = 0.0
    for i in range(1, n + 1):
        for j in range(max(0, i - max_chars), i):
            if dp[j] <= NEG / 2:
                continue
            ln = i - j
            if ln < 2 and i != n:
                continue
            sc = dp[j] - PIECE_PEN - 0.02 * ln * ln - (3.0 * (5 - ln) if ln < 5 else 0)
            if i < n:
                sc += _break_score(text, i, gaps, bounds)
                rest = text[i:]
                if rest[0] in "是的了嗎吧呢啊也都就會在跟和" or any(rest.startswith(w) for w in _BAD_START):
                    sc -= 8
            if sc > dp[i]:
                dp[i], prev[i] = sc, j
    cuts, i = [], n
    while i > 0:
        cuts.append(i)
        i = prev[i]
    cuts = sorted(cuts)
    out, a = [], 0
    for c in cuts:
        out.append(text[a:c])
        a = c
    return [x for x in out if x]


def split_subtitles(sentences, max_chars=13, words=None):
    """每句切成不超過 max_chars 字的字幕。有逐字時間（words: [{w,s,e}]）就依停頓斷句、用真實時間；沒有就按字數比例分
    回傳 [{start,end,text}]"""
    out = []
    # whisper 的分段常切在半句；相鄰、中間沒停頓（< 0.35 秒）的句子先併成一段再重新斷
    groups = []
    for sn in sentences:
        if not sn.get("keep", True) or not (sn.get("text") or "").strip():
            continue
        if groups and float(sn["start"]) - groups[-1]["end"] < 0.35 and not re.search(r"[。！？!?]$", groups[-1]["text"]):
            groups[-1]["end"] = float(sn["end"])
            groups[-1]["text"] += sn["text"].strip()
        else:
            groups.append({"start": float(sn["start"]), "end": float(sn["end"]), "text": sn["text"].strip()})
    for sn in groups:
        text = sn["text"]
        s0, e0 = float(sn["start"]), float(sn["end"])
        ws = [w for w in (words or []) if w.get("s") is not None and s0 - 0.05 <= float(w["s"]) < e0 + 0.05 and (w.get("w") or "").strip()]
        gaps, chars, times = None, None, None
        if ws:
            # 逐字：把 whisper 的 word 展開成每個字的 (字, 開始, 結束)，停頓 = 下一個字的開始 − 這個字的結束
            chars, times = [], []
            for w in ws:
                t = re.sub(r"\s", "", w["w"])
                if not t:
                    continue
                a, b = float(w["s"]), float(w["e"])
                for i, ch in enumerate(t):
                    chars.append(ch)
                    times.append((a + (b - a) * i / len(t), a + (b - a) * (i + 1) / len(t)))
            joined = "".join(chars)
            # 逐字文字跟句子文字對得上才用（whisper 兩邊偶爾不一致）
            if joined and _clean(joined) == _clean(text):
                text = joined
                gaps = [max(0.0, times[i + 1][0] - times[i][1]) if i + 1 < len(times) else 0.0 for i in range(len(times))]
            else:
                chars, times = None, None
        pieces = _split_text(text, max_chars, gaps)
        # 去掉每張頭尾的標點
        cleaned = [re.sub(r"^[" + re.escape(_PUNC) + r"\s]+|[" + re.escape(_PUNC) + r"\s]+$", "", p) for p in pieces]
        if times and len(text) == len(times):
            pos = 0
            for raw, c in zip(pieces, cleaned):
                a, b = times[pos][0], times[pos + len(raw) - 1][1]
                pos += len(raw)
                if c:
                    out.append({"start": round(a, 2), "end": round(b, 2), "text": c})
        else:
            total = sum(len(c) for c in cleaned) or 1
            t, dur = s0, e0 - s0
            for c in cleaned:
                if not c:
                    continue
                d = dur * len(c) / total
                out.append({"start": round(t, 2), "end": round(t + d, 2), "text": c})
                t += d
    # 相鄰字幕之間的小空隙補滿（不要閃），空隙 > 0.6 秒就留白
    for i in range(len(out) - 1):
        if 0 < out[i + 1]["start"] - out[i]["end"] <= 0.6:
            out[i]["end"] = out[i + 1]["start"]
    return out


def _frame_at(path, t, width=320):
    import numpy as np
    r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-ss", f"{max(0.0, t):.2f}", "-i", path, "-frames:v", "1",
                        "-vf", f"scale={width}:-2", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                       capture_output=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    raw = r.stdout
    if not raw or len(raw) % (width * 3):
        return None
    h = len(raw) // (width * 3)
    return np.frombuffer(raw, dtype=np.uint8).reshape(1, h, width, 3)


def person_at(path, t):
    """某秒的人物位置 {cx, top, bottom}（0~1），沒人或偵測未啟用回傳 None"""
    try:
        fr = _frame_at(path, t)
        if fr is None:
            return None
        ps = vision.detect_people(fr)
        return ps[0] if ps and ps[0] else None
    except Exception:
        return None


def zoom_settings(scale, person, focus="chest"):
    """推近：以人物胸口（或臉）為中心放大，邊緣不露黑。回傳 ClipSettings"""
    cx = 0.5
    cy = 0.5
    if person:
        cx = float(person.get("cx", 0.5))
        top, bottom = float(person.get("top", 0.2)), float(person.get("bottom", 0.9))
        cy = top + (bottom - top) * (0.30 if focus == "chest" else 0.12)
    # CapCut 位移單位：半個畫面 = 1。以目標點為錨放大（目標點留在原來的螢幕位置，不會左右跳）→ 位移 = -(p)*(scale-1)
    px, py = (cx - 0.5) * 2, -(cy - 0.5) * 2
    lim = max(0.0, scale - 1.0)
    tx = max(-lim, min(lim, -px * (scale - 1.0)))
    ty = max(-lim, min(lim, -py * (scale - 1.0)))
    return ClipSettings(scale_x=scale, scale_y=scale, transform_x=round(tx, 3), transform_y=round(ty, 3))


def plan_zooms(keep, sentences, overlays, main_path):
    """每段的鏡位：講到細節（釦子、材質…）、至少 2 秒、人沒在走動、又沒有穿插畫面 → 推近 1.6；其餘不變焦
    回傳 [(a, b, scale, focus)]，會把 keep 段在細節句處切開"""
    detail_words = TAG_WORDS["近拍"]
    # 細節句（原片時間）
    details = []
    for sn in sentences:
        if not sn.get("keep", True):
            continue
        if any(w in sn.get("text", "") for w in detail_words):
            details.append((float(sn["start"]), float(sn["end"])))
    # 穿插蓋住的輸出時間 → 不推近（避免疊在一起）；把穿插時間換回原片時間近似：直接用輸出時間比對
    def to_out(t):
        acc = 0.0
        for a, b in keep:
            if t < a:
                return acc
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return acc
    covered = [(o["at"], o["at"] + o["dur"]) for o in (overlays or [])]
    # 每個保留段：找出落在裡面、沒被穿插蓋到、至少 1 秒的細節句 → 切成獨立的推近段
    pieces = []
    last_zoom_end = [None]
    for a, b in keep:
        marks = []   # (s, e) 推近區間
        for ds, de in details:
            s0, e0 = max(a, ds + 0.1), min(b, de)
            if e0 - s0 < 2.0:                      # 太短的推近看起來像閃一下
                continue
            os_, oe = to_out(s0), to_out(e0)
            if any(not (oe <= cs or os_ >= ce) for cs, ce in covered):
                continue
            if marks and s0 < marks[-1][1] + 4.0:  # 推近之間至少隔 4 秒
                continue
            if last_zoom_end[0] is not None and to_out(s0) < last_zoom_end[0] + 4.0:
                continue
            # 人在走動（位置或大小變化大）就不推近，鏡頭會跟著跳
            if main_path:
                p1, p2 = person_at(main_path, s0 + 0.2), person_at(main_path, e0 - 0.2)
                if p1 and p2:
                    h1, h2 = p1.get("bottom", 0.9) - p1.get("top", 0.2), p2.get("bottom", 0.9) - p2.get("top", 0.2)
                    if abs(p1.get("cx", 0.5) - p2.get("cx", 0.5)) > 0.12 or (h1 and abs(h2 - h1) / h1 > 0.2):
                        continue
                elif p1 is None or p2 is None:
                    continue
            marks.append((s0, e0))
            last_zoom_end[0] = to_out(e0)
        t = a
        for s0, e0 in marks:
            if s0 - t >= 0.6:
                pieces.append([t, s0, None, "face"])
            else:
                s0 = t          # 太短的碎片併進推近段，不要閃一下
            pieces.append([s0, e0, 1.6, "chest"])
            t = e0
        if b - t >= 0.6:
            pieces.append([t, b, None, "face"])
        elif b - t > 0 and pieces and pieces[-1][1] == t:
            pieces[-1][1] = b   # 尾巴的碎片併進前一段
    # 其餘段不變焦（每刀拉大拉小看起來不順）
    for pc in pieces:
        if pc[2] is None:
            pc[2] = 1.0
    return [tuple(p) for p in pieces]


def style_subtitles(draft_name, style_key):
    """字幕軌套樣式（字型檔、字色、底色）。用 CapCut 存過的文字模板當底，本機字型才會被正確載入"""
    import copy
    import json
    st = SUB_STYLES.get(style_key) or SUB_STYLES["white_black"]
    path = os.path.join(g.DRAFT_FOLDER, draft_name, "draft_content.json")
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    ids = {sg["material_id"] for t in d["tracks"] if t["type"] == "text" and t.get("name") == "字幕" for sg in t["segments"]}
    if not ids:
        return
    tpl = None
    fp = st["font"] if (st["font"] and os.path.exists(st["font"])) else None
    if st["font"] and not fp:
        print(f"[talk] 字幕字型檔不在：{st['font']}")
    if not os.path.exists(g.LAYOUT_TEXT_TEMPLATE):
        print(f"[talk] 文字模板不在：{g.LAYOUT_TEXT_TEMPLATE}")
    if fp and os.path.exists(g.LAYOUT_TEXT_TEMPLATE):
        with open(g.LAYOUT_TEXT_TEMPLATE, encoding="utf-8") as f:
            tpl = json.load(f)
    texts = d["materials"]["texts"]
    for i, mat in enumerate(texts):
        if mat["id"] not in ids:
            continue
        content = json.loads(mat["content"])
        text = content["text"]
        n16 = len(text.encode("utf-16-le")) // 2
        st0 = content["styles"][0]
        fill = {"alpha": 1.0, "content": {"render_type": "solid", "solid": {"alpha": 1.0, "color": list(st["color"])}}}
        if tpl is not None:
            new = copy.deepcopy(tpl)
            keep = {k: mat.get(k) for k in ("id", "letter_spacing", "line_spacing", "alignment", "typesetting",
                                            "background_style", "background_color", "background_alpha", "background_round_radius",
                                            "background_height", "background_width", "background_horizontal_offset", "background_vertical_offset")}
            new["font_size"] = float(st0.get("size", 10.0))
            new["content"] = json.dumps({"text": text, "styles": [{"fill": fill, "font": {"path": fp, "id": ""}, "size": st0.get("size", 10.0),
                                                                      "bold": True, "range": [0, n16]}]}, ensure_ascii=False)
            new.update({k: v for k, v in keep.items() if v is not None})
            new["font_path"] = fp
            mat = new
            texts[i] = new
        else:
            st0["fill"] = fill
            mat["content"] = json.dumps(content, ensure_ascii=False)
        if st["bg"]:
            mat.update({"background_style": 1, "background_color": st["bg"], "background_alpha": float(st["alpha"]),
                        "background_round_radius": 0.0, "background_height": 0.2, "background_width": 0.14})
        else:
            mat.update({"background_style": 0, "background_alpha": 0.0})
        if st["border"]:
            mat.update({"border_width": 0.08, "border_color": "#000000", "border_alpha": 1.0})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


def style_title(draft_name):
    """主標套思源黑體粗（本機字型檔，用 CapCut 存過的文字模板當底）；同時把商品名稱／網址放到講解模式的位置。回傳備註"""
    import copy
    import json
    notes = []
    fp = FONT_NOTO_BOLD if os.path.exists(FONT_NOTO_BOLD) else None
    has_tpl = os.path.exists(g.LAYOUT_TEXT_TEMPLATE)
    if not fp:
        notes.append(f"主標字型檔不在：{FONT_NOTO_BOLD}")
    if not has_tpl:
        notes.append(f"文字模板不在：{g.LAYOUT_TEXT_TEMPLATE}")
    path = os.path.join(g.DRAFT_FOLDER, draft_name, "draft_content.json")
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    ids = {sg["material_id"] for t in d["tracks"] if t["type"] == "text" and t.get("name") == "主標" for sg in t["segments"]}
    tpl = None
    if fp and has_tpl:
        with open(g.LAYOUT_TEXT_TEMPLATE, encoding="utf-8") as f:
            tpl = json.load(f)
    texts = d["materials"]["texts"]
    for i, mat in enumerate(texts):
        if mat["id"] not in ids or tpl is None:
            continue
        content = json.loads(mat["content"])
        st0 = content["styles"][0]
        text = content["text"]
        n16 = len(text.encode("utf-16-le")) // 2
        new = copy.deepcopy(tpl)
        keep = {k: mat.get(k) for k in ("id", "letter_spacing", "line_spacing", "alignment", "typesetting", "border_width", "border_color", "border_alpha")}
        style = {"fill": st0.get("fill"), "font": {"path": fp, "id": ""}, "size": st0.get("size"), "bold": True, "range": [0, n16]}
        if st0.get("strokes"):
            style["strokes"] = st0["strokes"]
        new["font_size"] = float(st0.get("size", 15.0))
        new["content"] = json.dumps({"text": text, "styles": [style]}, ensure_ascii=False)
        new.update({k: v for k, v in keep.items() if v is not None})
        new["font_path"] = fp
        new["has_shadow"] = False
        if st0.get("strokes"):
            new.update({"border_width": float(st0["strokes"][0].get("width", 0.008)), "border_color": "#000000", "border_alpha": 1.0,
                        "check_flag": int(mat.get("check_flag", 7)) | 8})
        texts[i] = new
    # 商品名稱／網址：預設組會把位置改掉，講解模式照 Vivian 調的位置放
    for t in d["tracks"]:
        if t["type"] != "text":
            continue
        y = {"商品名稱": TALK_NAME_Y, "網址": TALK_SITE_Y}.get(t.get("name"))
        if y is None:
            continue
        for sg in t["segments"]:
            sg["clip"]["transform"] = {"x": 0.0, "y": y}
            if t.get("name") == "商品名稱":
                sg["clip"]["scale"] = {"x": 0.33, "y": 0.33}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    return notes


def build_talk_draft(spec, models, log=None, progress=None, transcribe=None, lookup=None, condense=None):
    """spec: {name, clips:[{path, model, size_text}], options:{noise_db, min_silence, pad, beauty}, extras}"""
    opt = spec.get("options") or {}
    name = (spec.get("name") or "未命名").strip()
    clips = [c for c in (spec.get("clips") or []) if c.get("path") and os.path.exists(c.get("path"))]
    if not clips:
        return {"ok": False, "error": "沒有主講片段"}
    main = clips[0]
    full = main["path"]
    beauty_on = bool(opt.get("beauty", True))
    noise_db = opt.get("noise_db")          # 不給就自動（依這支的底噪）
    min_silence = float(opt.get("min_silence", 0.45))
    pad = float(opt.get("pad", 0.12))

    # 整場直播切出來的一款：只處理 range 這一段，逐字稿用分析好的那份
    rng = main.get("range") or spec.get("range")
    r0 = r1 = None
    if rng and len(rng) == 2 and float(rng[1]) > float(rng[0]):
        r0, r1 = float(rng[0]), float(rng[1])
    pre_tx = spec.get("transcript") or None

    _log(log, "掃描空拍…")
    keep, silences, duration, noise_db = detect_speech(full, noise_db=noise_db, min_silence=min_silence, pad=pad, start=r0, end=r1)
    _log(log, f"門檻 {noise_db:.0f} dB（自動）")
    if duration <= 0:
        return {"ok": False, "error": "讀不到影片長度"}
    sentences = []
    stt_words = []
    want_stt = bool(opt.get("retakes", True)) and callable(transcribe)
    if pre_tx and pre_tx.get("segments"):
        segs_in = [x for x in pre_tx["segments"] if (r0 is None or float(x["end"]) > r0) and (r1 is None or float(x["start"]) < r1)]
        stt_words = [w for w in (pre_tx.get("words") or []) if (r0 is None or float(w["s"]) >= r0 - 0.5) and (r1 is None or float(w["s"]) <= r1 + 0.5)]
        sentences, drop = plan_sentences(segs_in, keep, retakes=True)
        cut_n = sum(1 for x in sentences if not x["keep"])
        _log(log, f"{len(sentences)} 句（用直播逐字稿），剪掉 {cut_n} 句（重講／語助詞／旁白）")
        keep = subtract(keep, drop)
        want_stt = False
    if want_stt:
        _log(log, "語音轉字…")
        try:
            r = transcribe(extract_audio_b64(full))
            if not r or not r.get("ok"):
                raise RuntimeError((r or {}).get("error") or "雲端沒有回應")
            stt_words = r.get("words") or []
            sentences, drop = plan_sentences(r.get("segments") or [], keep, retakes=True)
            cut_n = sum(1 for x in sentences if not x["keep"])
            _log(log, f"{len(sentences)} 句，剪掉 {cut_n} 句（重講／語助詞）")
            keep = subtract(keep, drop)
        except Exception as e:
            _log(log, f"語音轉字失敗，只剪空拍：{e}")
            sentences = []
    # ---- AI 精簡到目標長度（直播講太細時用）----
    target = int(opt.get("target") or 0)
    base_name = name
    if target and sentences and callable(condense):
        kept_s = [x for x in sentences if x.get("keep", True)]
        cur_len = sum(b - a for a, b in keep)
        if cur_len > target * 1.05:
            _log(log, f"精簡到 {target} 秒內…")
            try:
                r = condense([{"text": x["text"], "dur": round(x["end"] - x["start"], 1)} for x in kept_s], target, base_name)
                idx = set((r or {}).get("keep") or [])
                if idx:
                    for i, x in enumerate(kept_s):
                        if i not in idx:
                            x["keep"], x["reason"] = False, "精簡"
                    keep = subtract(keep, _ranges_from_flags(sentences))
                    _log(log, f"留 {len(idx)} 句 → {sum(b - a for a, b in keep):.1f}s")
                else:
                    _log(log, "精簡沒有結果，照原長")
            except Exception as e:
                _log(log, f"精簡失敗，照原長：{e}")
    # 開頭規則：不能一開始就講細節（先講整體／這件是什麼，細節往後）
    if sentences:
        n_open = enforce_opening(sentences)
        if n_open:
            keep = subtract(keep, _ranges_from_flags(sentences))
            _log(log, f"開頭先講細節，剪掉前面 {n_open} 句")
    # 預覽頁改過的保留段（手動加回／刪掉）
    manual = spec.get("keep")
    if manual:
        keep = [(float(a), float(b)) for a, b in manual if float(b) > float(a)]
    src_len = duration - (r0 or 0.0)
    cut_total = src_len - sum(b - a for a, b in keep)
    _log(log, f"原長 {src_len:.1f}s，空拍 {len(silences)} 處，剪掉 {cut_total:.1f}s → {sum(b - a for a, b in keep):.1f}s")

    draft_folder = cc.DraftFolder(g.DRAFT_FOLDER)
    base_name = name
    n = 2
    while os.path.exists(os.path.join(g.DRAFT_FOLDER, name)):
        name = f"{base_name} -{n}"
        n += 1
    if name != base_name:
        _log(log, f"同名草稿已存在，這支叫「{name}」")
    script = draft_folder.create_draft(name, g.WIDTH, g.HEIGHT, allow_replace=False)
    script.add_track(cc.TrackType.video, "影片")
    script.add_track(cc.TrackType.text, "MODEL卡", relative_index=1)
    script.add_track(cc.TrackType.text, "商品名稱", relative_index=2)
    script.add_track(cc.TrackType.text, "網址", relative_index=3)
    script.add_track(cc.TrackType.text, "主標", relative_index=6)

    g.MODEL_BY_PATH.clear()
    model_name = (main.get("model") or "").strip()
    model = models.get(model_name.upper()) if model_name else None
    g.MODEL_BY_PATH[full] = model_name.upper() if (model and beauty_on and not main.get("multi")) else ""

    # ---- 穿插畫面先規劃（推近要避開它）----
    brolls = []
    for c in clips[1:]:
        try:
            du = float(c.get("duration") or 0) or 0.0
        except Exception:
            du = 0.0
        brolls.append({"path": c["path"], "dur": du or 2.4, "tag": (c.get("tag") or ("近拍" if c.get("closeup") else "全身"))})
    overlays = plan_brolls(brolls, [x for x in sentences if x.get("keep", True)], keep) if brolls else []

    # ---- 主講畫面：細節句推近、其餘每刀 1.0／1.12 交替 ----
    mat = cc.VideoMaterial(full)
    cursor = 0
    out_segments = []
    pieces = plan_zooms(keep, sentences, overlays, full) if sentences else [(a, b, 1.0, "face") for (a, b) in keep]
    person_cache = {}
    for a, b, scale, focus in pieces:
        st, du = int(a * SEC), int((b - a) * SEC)
        du = min(du, int(mat.duration) - st)
        if du <= 0:
            continue
        cs = None
        if scale and scale > 1.001:
            # 同一個保留段裡的每一刀都用同一個錨點（段中間偵測一次），前後刀才不會互相偏移
            key = next((i for i, (ka, kb) in enumerate(keep) if ka - 0.01 <= a <= kb + 0.01), round(a))
            if key not in person_cache:
                ka, kb = keep[key] if isinstance(key, int) and key < len(keep) else (a, b)
                person_cache[key] = person_at(full, (ka + kb) / 2)
            cs = zoom_settings(scale, person_cache[key], focus)
        seg = cc.VideoSegment(mat, cc.Timerange(cursor, du), source_timerange=cc.Timerange(st, du), volume=1.0, clip_settings=cs)
        script.add_segment(seg, "影片")
        out_segments.append({"path": full, "name": os.path.basename(full), "closeup": False, "multi": False,
                             "model": model_name, "start": round(a, 2), "dur": round((b - a), 2), "how": "口播",
                             "talk": True, "card": "", "tx": round(float(cs.transform_x), 3) if cs else 0, "scale": float(scale or 1.0),
                             "zoom": "推近" if (scale or 1.0) >= 1.5 else "", "stabilized": False})
        cursor += du
    if cursor <= 0:
        return {"ok": False, "error": "剪完沒有剩下任何段落，請調低門檻"}
    _log(log, f"鏡位：推近 {sum(1 for p in pieces if p[2] and p[2] >= 1.5)} 段，{len(pieces)} 段")

    if brolls:
        if overlays:
            script.add_track(cc.TrackType.video, "穿插", relative_index=1)
            for ov in overlays:
                try:
                    bm = cc.VideoMaterial(ov["path"])
                    du = min(int(ov["dur"] * SEC), int(bm.duration))
                    # 從這支穿插片段的 1/4 處取，避開開頭手晃
                    st = min(int(bm.duration * 0.25), max(0, int(bm.duration) - du))
                    script.add_segment(cc.VideoSegment(bm, cc.Timerange(int(ov["at"] * SEC), du), source_timerange=cc.Timerange(st, du), volume=0.0), "穿插")
                except Exception as e:
                    _log(log, f"穿插片段放不進去（{os.path.basename(ov['path'])}）：{e}")
            _log(log, f"穿插 {len(overlays)} 處：" + "、".join(f"{o['tag']}@{o['at']}s" for o in overlays))
        else:
            _log(log, "穿插片段沒有對到講話內容，這次沒放")

    # ---- 商品卡（左上）：主商品＋搭配商品，圖與價格從後台 ----
    cards = []
    if opt.get("cards", True) and callable(lookup):
        try:
            import hashlib
            import urllib.request
            cache_dir = os.path.join(g.DRAFT_FOLDER, "..", "_vv_cards")
            cache_dir = os.path.abspath(cache_dir)
            os.makedirs(cache_dir, exist_ok=True)
            items = [{"name": base_name}] + [{"name": e.get("name", "")} for e in (spec.get("extras") or []) if e.get("name")]
            for it in items[:3]:
                q = lookup(it["name"]) or {}
                hit = next((x for x in q.get("items", []) if x.get("exact") and x.get("thumb")), None) or next((x for x in q.get("items", []) if x.get("exact")), None)
                if not hit:
                    continue
                key = hashlib.md5((hit.get("thumb") or it["name"]).encode("utf-8")).hexdigest()[:12]
                img = os.path.join(cache_dir, key + ".jpg")
                if hit.get("thumb") and not os.path.exists(img):
                    urllib.request.urlretrieve(hit["thumb"], img)
                png = os.path.join(cache_dir, key + "_card.png")
                make_product_card(img if os.path.exists(img) else "", it["name"], hit.get("price") or 0, png)
                cards.append({"png": png, "name": it["name"], "price": hit.get("price") or 0})
        except Exception as e:
            _log(log, f"商品卡略過：{e}")
    if cards:
        for i, cd in enumerate(cards):
            try:
                tr = "商品卡" if i == 0 else f"商品卡{i + 1}"
                script.add_track(cc.TrackType.video, tr, relative_index=2 + i)
                pm = cc.VideoMaterial(cd["png"])
                # 卡片寬約畫面 22%，貼左上，第二張往下疊
                seg = cc.VideoSegment(pm, cc.Timerange(0, cursor), source_timerange=cc.Timerange(0, cursor), volume=0.0,
                                      clip_settings=ClipSettings(scale_x=0.22, scale_y=0.22, transform_x=-0.74, transform_y=0.46 - i * 0.30))
                script.add_segment(seg, tr)
            except Exception as e:
                _log(log, f"商品卡放不進去：{e}")
        _log(log, f"商品卡 {len(cards)} 張")

    # ---- 字幕（預設關）----
    if opt.get("subtitles") and sentences:
        script.add_track(cc.TrackType.text, "字幕", relative_index=4)
        acc = 0.0
        chunks = split_subtitles(sentences, max_chars=13, words=stt_words)
        for a, b in keep:
            for sn in chunks:
                s0, s1 = max(sn["start"], a), min(sn["end"], b)
                if s1 - s0 < 0.3:
                    continue
                t0 = acc + (s0 - a)
                script.add_segment(cc.TextSegment(sn["text"], cc.Timerange(int(t0 * SEC), int((s1 - s0) * SEC)),
                                                  style=TextStyle(size=10.0, bold=True, color=(1.0, 1.0, 1.0), align=1),
                                                  background=TextBackground(color="#000000", alpha=0.72, height=0.2, width=0.12),
                                                  clip_settings=ClipSettings(transform_y=-0.66)), "字幕")
            acc += b - a

    _log(log, "加入字卡…")
    card_text = ""
    if main.get("multi") and opt.get("modelcard"):
        # 多人主講：不放 MODEL 卡，放一行 ALL SIZES（跟實穿快剪的多人段一樣）
        script.add_track(cc.TrackType.text, "多人標示", relative_index=5)
        script.add_segment(cc.TextSegment("ALL SIZES", cc.Timerange(0, cursor),
                                          style=TextStyle(size=6.0, bold=True, color=(1.0, 1.0, 1.0), align=1, letter_spacing=4),
                                          clip_settings=ClipSettings(transform_y=g.CARD_Y)), "多人標示")
    elif model and opt.get("modelcard"):
        size_text = (main.get("size_text") or "").strip()
        card_text = (main.get("card_text") or "").strip() or g.card_text(model, size_text, g.FIT_DEFAULT)
        script.add_segment(cc.TextSegment(card_text, cc.Timerange(0, cursor),
                                          style=TextStyle(size=5.5, bold=True, color=(0.0, 0.0, 0.0), align=1, line_spacing=2),
                                          background=TextBackground(color="#FFFFFF", alpha=1.0, height=0.25, width=0.35),
                                          clip_settings=ClipSettings(transform_y=g.CARD_Y)), "MODEL卡")
        for s in out_segments:
            s["card"] = card_text
    ts = TALK_TITLE_STYLE
    title_text = (opt.get("title") or "").strip() or TALK_TITLE
    script.add_segment(cc.TextSegment(title_text, cc.Timerange(0, cursor),
                                      style=TextStyle(size=ts["size"], bold=True, color=ts["color"], align=1,
                                                      letter_spacing=ts["letter_spacing"], line_spacing=ts["line_spacing"]),
                                      border=cc.TextBorder(color=(0.0, 0.0, 0.0), width=ts["border"]),
                                      clip_settings=ClipSettings(scale_x=ts["scale_x"], scale_y=ts["scale_y"],
                                                                 transform_x=ts["transform_x"], transform_y=ts["transform_y"])), "主標")
    script.add_segment(cc.TextSegment(base_name, cc.Timerange(0, cursor),
                                      style=TextStyle(size=15.0, bold=True, color=(1.0, 1.0, 1.0), align=1, letter_spacing=2),
                                      clip_settings=ClipSettings(scale_x=0.33, scale_y=0.33, transform_y=TALK_NAME_Y)), "商品名稱")
    script.add_segment(cc.TextSegment(g.SITE_TEXT, cc.Timerange(0, cursor),
                                      style=TextStyle(size=4.0, bold=True, align=1, letter_spacing=2),
                                      clip_settings=ClipSettings(transform_y=TALK_SITE_Y)), "網址")

    _log(log, "儲存草稿…")
    script.save()
    _log(log, "套用文字預設組與潤飾…")
    post = []
    try:
        post = g.apply_presets(name)
    except Exception as e:
        post = [f"套用預設組失敗：{type(e).__name__}: {e}"]
    try:
        post += (style_title(name) or [])
    except Exception as e:
        post.append(f"主標字型失敗：{type(e).__name__}: {e}")
    if opt.get("subtitles") and sentences:
        try:
            style_subtitles(name, opt.get("sub_style") or "huninn_orange")
        except Exception as e:
            _log(log, f"字幕樣式失敗：{e}")
    for x in post:
        _log(log, x)
    if progress:
        try:
            progress(1, 1, "完成")
        except Exception:
            pass
    return {"ok": True, "name": base_name, "draft_name": name, "layout": "", "total_sec": round(cursor / SEC, 1),
            "segments": out_segments, "notes": [str(x) for x in post], "skipped": 0,
            "bpm": None, "music_start": None, "opening": "", "opening_end": 0, "mode": "talk",
            "talk": {"duration": round(duration, 1), "cut": round(cut_total, 1), "silences": len(silences),
                     "keep": [[round(a, 2), round(b, 2)] for a, b in keep],
                     "sentences": sentences, "overlays": overlays, "target": target,
                     "cards": [{"name": c["name"], "price": c["price"]} for c in cards],
                     "noise_db": noise_db, "min_silence": min_silence},
            "draft_path": os.path.join(g.DRAFT_FOLDER, name)}
