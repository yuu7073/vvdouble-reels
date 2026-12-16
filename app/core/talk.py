# 講解影片（口播）模式：一支主講片段 → 自動剪掉空拍（沒人講話的段落）→ 保留原聲的 CapCut 草稿
# 跟實穿快剪（engine.py）分開：不跟音樂拍子、不靜音、不挑段，長度照講話

import os
import re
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


def _levels(path, hop=0.02):
    """音軌 → 每 hop 秒一個 dBFS 音量（16kHz 單聲道 PCM 用 numpy 算），回傳 (levels ndarray, hop, duration)"""
    import numpy as np
    r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-i", path, "-vn", "-ac", "1", "-ar", "16000",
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


def detect_speech(path, noise_db=None, min_silence=0.45, pad=0.12, min_keep=0.4):
    """找空拍：門檻用這支影片自己的底噪算（底噪 +10dB，介於 -48～-26dB），不用人選收音環境。
    回傳 (keep_ranges[(start,end)], silences[(start,end)], duration, threshold_db)，單位秒"""
    import numpy as np
    lv, hop, duration = _levels(path)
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
    return keep, silences, duration, noise_db


FILLERS = {"嗯", "啊", "呃", "欸", "那個", "就是", "然後", "等一下", "等等", "重來", "再來", "再來一次", "再一次", "不對", "重講", "重新", "好", "OK", "ok", "齁", "喔"}
RETAKE_CUES = ("重來", "再來一次", "再一次", "重講", "不對", "等一下", "重新", "NG", "ng", "卡")


def _clean(t):
    return re.sub(r"[\s，。、！？!?.,…~～「」『』（）()\-—:：;；\"'“”]", "", t or "")


def _similar(a, b):
    import difflib
    a, b = _clean(a), _clean(b)
    if not a or not b:
        return 0.0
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


def build_talk_draft(spec, models, log=None, progress=None, transcribe=None):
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

    _log(log, "掃描空拍…")
    keep, silences, duration, noise_db = detect_speech(full, noise_db=noise_db, min_silence=min_silence, pad=pad)
    _log(log, f"門檻 {noise_db:.0f} dB（自動）")
    if duration <= 0:
        return {"ok": False, "error": "讀不到影片長度"}
    sentences = []
    want_stt = bool(opt.get("retakes", True)) and callable(transcribe)
    if want_stt:
        _log(log, "語音轉字…")
        try:
            r = transcribe(extract_audio_b64(full))
            if not r or not r.get("ok"):
                raise RuntimeError((r or {}).get("error") or "雲端沒有回應")
            sentences, drop = plan_sentences(r.get("segments") or [], keep, retakes=True)
            cut_n = sum(1 for x in sentences if not x["keep"])
            _log(log, f"{len(sentences)} 句，剪掉 {cut_n} 句（重講／語助詞）")
            keep = subtract(keep, drop)
        except Exception as e:
            _log(log, f"語音轉字失敗，只剪空拍：{e}")
            sentences = []
    # 預覽頁改過的保留段（手動加回／刪掉）
    manual = spec.get("keep")
    if manual:
        keep = [(float(a), float(b)) for a, b in manual if float(b) > float(a)]
    cut_total = duration - sum(b - a for a, b in keep)
    _log(log, f"原長 {duration:.1f}s，空拍 {len(silences)} 處，剪掉 {cut_total:.1f}s → {sum(b - a for a, b in keep):.1f}s")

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

    g.MODEL_BY_PATH.clear()
    model_name = (main.get("model") or "").strip()
    model = models.get(model_name.upper()) if model_name else None
    g.MODEL_BY_PATH[full] = model_name.upper() if (model and beauty_on) else ""

    mat = cc.VideoMaterial(full)
    cursor = 0
    out_segments = []
    for a, b in keep:
        st, du = int(a * SEC), int((b - a) * SEC)
        du = min(du, int(mat.duration) - st)
        if du <= 0:
            continue
        seg = cc.VideoSegment(mat, cc.Timerange(cursor, du), source_timerange=cc.Timerange(st, du), volume=1.0)
        script.add_segment(seg, "影片")
        out_segments.append({"path": full, "name": os.path.basename(full), "closeup": False, "multi": False,
                             "model": model_name, "start": round(a, 2), "dur": round((b - a), 2), "how": "口播",
                             "talk": True, "card": "", "tx": 0, "scale": 1.0, "stabilized": False})
        cursor += du
    if cursor <= 0:
        return {"ok": False, "error": "剪完沒有剩下任何段落，請調低門檻"}

    _log(log, "加入字卡…")
    card_text = ""
    if model:
        size_text = (main.get("size_text") or "").strip()
        card_text = (main.get("card_text") or "").strip() or g.card_text(model, size_text, g.FIT_DEFAULT)
        script.add_segment(cc.TextSegment(card_text, cc.Timerange(0, cursor),
                                          style=TextStyle(size=5.5, bold=True, color=(0.0, 0.0, 0.0), align=1, line_spacing=2),
                                          background=TextBackground(color="#FFFFFF", alpha=1.0, height=0.25, width=0.35),
                                          clip_settings=ClipSettings(transform_y=g.CARD_Y)), "MODEL卡")
        for s in out_segments:
            s["card"] = card_text
    title_size = min(5.0, 5.0 * 30 / max(len(base_name), 1))
    script.add_segment(cc.TextSegment(base_name, cc.Timerange(0, cursor),
                                      style=TextStyle(size=title_size, color=(0.0, 0.0, 0.0), align=1),
                                      background=TextBackground(color="#FFFFFF", alpha=1.0, height=0.2, width=0.12),
                                      clip_settings=ClipSettings(transform_y=g.TITLE_Y)), "商品名稱")
    script.add_segment(cc.TextSegment(g.SITE_TEXT, cc.Timerange(0, cursor),
                                      style=TextStyle(size=4.0, bold=True, align=1, letter_spacing=2),
                                      clip_settings=ClipSettings(transform_y=g.SITE_Y)), "網址")

    _log(log, "儲存草稿…")
    script.save()
    _log(log, "套用文字預設組與潤飾…")
    post = []
    try:
        post = g.apply_presets(name)
    except Exception as e:
        post = [f"套用預設組失敗：{type(e).__name__}: {e}"]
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
                     "sentences": sentences,
                     "noise_db": noise_db, "min_silence": min_silence},
            "draft_path": os.path.join(g.DRAFT_FOLDER, name)}
