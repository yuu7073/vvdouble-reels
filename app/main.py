# -*- coding: utf-8 -*-
# VV 實穿草稿產生器 — 桌面版（pywebview 視窗 + HTML 介面）

import base64
import csv
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import shutil
import traceback

FROZEN = getattr(sys, "frozen", False)
HERE = getattr(sys, "_MEIPASS", None) if FROZEN else os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else HERE   # 可更新的安裝資料夾
CORE = os.path.join(HERE, "core")
sys.path.insert(0, CORE)
sys.path.insert(0, HERE)
from version import VERSION, REPO  # noqa: E402

# HTTPS 憑證：用 Windows 自己的憑證庫（公司防毒／代理會換憑證，Python 內建的憑證包認不得）
try:
    import truststore  # noqa: E402
    truststore.inject_into_ssl()
except Exception:
    try:
        import ssl, certifi  # noqa: E402
        ssl._create_default_https_context = lambda: ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass

import numpy as np  # noqa: E402

import generator as g  # noqa: E402
import engine  # noqa: E402
import cards  # noqa: E402
try:
    import talk  # noqa: E402
except Exception as _e:
    talk = None
    print(f"talk 載入失敗：{_e}")
try:
    import layouts  # noqa: E402
except Exception:
    layouts = None
VISION_ERROR = ""
try:
    import vision
    try:
        import onnxruntime  # noqa: F401
    except Exception as _e:
        VISION_ERROR = f"onnxruntime 載入失敗：{_e}"
except Exception as _e:
    vision = None
    VISION_ERROR = f"vision 載入失敗：{_e}"
try:
    import face  # noqa: E402
except Exception as _e:
    face = None
    print(f"face 載入失敗：{_e}")

APP_NAME = "VVReels"
DATA_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), APP_NAME)
os.makedirs(DATA_DIR, exist_ok=True)
LOG_FILE = os.path.join(DATA_DIR, "log.txt")
engine.RENDER_DIR = os.path.join(DATA_DIR, "renders")
engine.LAYOUT_CACHE = os.path.join(DATA_DIR, "layout_cache")


class _Tee:
    """把所有輸出同時寫進 log.txt（打包成 exe 後沒有黑色視窗，靠這個回報錯誤）"""

    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()

    def write(self, data):
        try:
            if self.stream:
                self.stream.write(data)
                self.stream.flush()
        except Exception:
            pass
        try:
            with self.lock:
                with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
                    f.write(data)
        except Exception:
            pass

    def flush(self):
        try:
            if self.stream:
                self.stream.flush()
        except Exception:
            pass


def _setup_log():
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2_000_000:
            os.replace(LOG_FILE, LOG_FILE + ".old")
    except Exception:
        pass
    sys.stdout = _Tee(sys.__stdout__)
    sys.stderr = _Tee(sys.__stderr__)
    print(f"\n===== 啟動 {dt.datetime.now().isoformat(timespec='seconds')} 版本 {VERSION} =====")


_setup_log()
g.STYLE_FILE = os.path.join(CORE, "樣式.json")
g.LAYOUT_TEXT_TEMPLATE = os.path.join(CORE, "版型文字模板.json")
# 潤飾.json 需要可寫入：打包版放在使用者資料夾，第一次從安裝包複製
BEAUTY_PATH = os.path.join(CORE, "潤飾.json")
if FROZEN:
    import shutil
    BEAUTY_PATH = os.path.join(DATA_DIR, "潤飾.json")
    try:
        src = os.path.join(CORE, "潤飾.json")
        if os.path.exists(src) and (not os.path.exists(BEAUTY_PATH) or os.path.getmtime(src) > os.path.getmtime(BEAUTY_PATH) + 60):
            shutil.copy2(src, BEAUTY_PATH)
    except Exception:
        traceback.print_exc()
g.BEAUTY_FILE = BEAUTY_PATH
if FROZEN:
    # 舊版主程式檔名是中文，更新後留著會混用，啟動時順手清掉
    try:
        for _old in ("VV實穿草稿產生器.exe", "update.bat"):
            _p = os.path.join(APP_DIR, _old)
            if os.path.exists(_p) and os.path.basename(sys.executable) != _old:
                os.remove(_p)
    except Exception:
        pass
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
SESSION_FILE = os.path.join(DATA_DIR, "session.json")     # 上次關掉時製作頁的內容（商品、影片、設定），下次打開自動帶回
MODELS_FILE = os.path.join(DATA_DIR, "models.json")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
EXT_FILE = os.path.join(DATA_DIR, "external_uploads.json")     # 「上傳其他影片」的紀錄（和草稿紀錄分開）
QUEUE_DIR = os.path.join(DATA_DIR, "upload_queue")             # 放 .json 進來就排隊上傳（直播精華用）
FACES_FILE = os.path.join(DATA_DIR, "faces.json")          # 人臉名單（每位模特多個特徵向量，不是照片）
THUMB_DIR = os.path.join(DATA_DIR, "thumbs")
os.makedirs(THUMB_DIR, exist_ok=True)
MUSIC_INDEX_NAME = "音樂庫索引.json"
BG_INDEX_NAME = "底圖庫索引.json"
BG_SUBDIR = "空景"
OPENING_SUBDIR = "開頭動畫"      # 官網部門\開頭動畫\*.mov（帶透明的開頭動畫）
OPENING_OFF_SUBDIR = "停用"      # 開頭動畫\停用：放進這裡的款不列出、也不再從雲端載回來
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
VIDEO_EXT = (".mp4", ".mov", ".m4v")
AUDIO_EXT = (".mp3", ".m4a", ".wav", ".aac")

# 公司共用音樂庫（Dropbox 團隊資料夾，每台電腦的使用者名稱不同，所以用家目錄組出來）
SHARED_MUSIC = os.path.join(os.path.expanduser("~"), "VV DOUBLE TEAM Dropbox", "「VV DOUBLE TEAM 」團隊資料夾",
                            "官網部門", "剪輯音樂庫")
# 模特的人臉樣本和身高體重是個資，只放公司 Dropbox，不放進程式和公開的 GitHub
PRIVATE_DIR = os.path.join(os.path.dirname(SHARED_MUSIC), "剪輯工具資料")

DEFAULT_SETTINGS = {
    "draft_folder": g.DRAFT_FOLDER,
    "export_folder": "",
    "music_folder": SHARED_MUSIC,
    "max_total": 28,
    "mid_closeup": [1.5, 2.0],
    "person_center": True,
    "stabilize": True,
    "beauty": True,
    "last_model": "",
    "last_size": "",
    "todo_url": "",
    "length_mode": "20",
    "theme": "light",
    "bg_root": "",
    "cloud_url": "https://asia-east1-vvdouble-shopline.cloudfunctions.net/reels",
}
SITE_URL = "https://www.vvdouble.com"
TODO_CACHE = os.path.join(DATA_DIR, "todo_cache.json")
STATUS_NAME = "實穿影片製作狀態.json"
SHEET_CACHE = os.path.join(DATA_DIR, "sheet_cache.json")     # 上架排程試算表：款別、照片、上架日
USES_SUBDIR = "版型使用紀錄"                                  # 官網部門底下，每台電腦各寫一個檔，互不覆蓋
MUSIC_MAX_USES = 5                                            # 用滿就不再自動挑（還是可以手動選）
OPENING_MAX_USES = 3
PUBLISH_HOUR = 18                                             # 定時公開：上架日前一天的幾點


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


_SAVE_LOCK = threading.RLock()


def _save_json(path, data):
    """寫 JSON：先寫 .tmp 再換名；Dropbox 同步中會短暫鎖檔（WinError 5／32），重試幾次，還是不行就直接覆寫"""
    with _SAVE_LOCK:                     # 上傳和製作草稿會同時存紀錄，一次只寫一個
        _save_json_locked(path, data)


def _save_json_locked(path, data):
    for i in range(5):
        try:
            text = json.dumps(data, ensure_ascii=False, indent=1)
            break
        except RuntimeError:             # 另一個執行緒剛好在改這份資料，等一下再轉
            if i == 4:
                raise
            time.sleep(0.05)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    for i in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.3 * (i + 1))
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _probe_duration(path):
    r = _run([_ffmpeg(), "-hide_banner", "-i", path])
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr.decode("utf-8", "ignore"))
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


HEAVY_MBPS = 80          # 超過這個碼率（或 >50fps）的相機檔，CapCut 時間軸會播不動、匯出凍格，先轉成 30fps H.264
TRANSCODE_DIR = os.path.join(DATA_DIR, "transcode")
TRANSCODE_KEEP_DAYS = 14          # 轉檔快取放超過兩週就刪
TRANSCODE_MAX_GB = 6              # 快取總量上限，超過就從最舊的刪
MIN_FREE_GB = 3                   # 產生草稿前至少要有的剩餘空間


def _disk_free_gb(path):
    try:
        return shutil.disk_usage(path).free / 1e9
    except Exception:
        return 999.0


def _dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except Exception:
                pass
    return total


def _prune_transcode(force_all=False):
    """清轉檔快取：太舊的、超過總量的、沒轉完的 .part；回傳刪掉幾 MB"""
    if not os.path.isdir(TRANSCODE_DIR):
        return 0
    now = time.time()
    files = []
    for f in os.listdir(TRANSCODE_DIR):
        fp = os.path.join(TRANSCODE_DIR, f)
        try:
            st = os.stat(fp)
        except Exception:
            continue
        files.append((fp, st.st_mtime, st.st_size))
    freed = 0
    keep = []
    for fp, mt, sz in files:
        if force_all or fp.endswith(".part.mp4") or now - mt > TRANSCODE_KEEP_DAYS * 86400:
            try:
                os.remove(fp); freed += sz
            except Exception:
                pass
        else:
            keep.append((fp, mt, sz))
    keep.sort(key=lambda x: x[1])
    total = sum(sz for _, _, sz in keep)
    while keep and total > TRANSCODE_MAX_GB * 1e9:
        fp, _, sz = keep.pop(0)
        try:
            os.remove(fp); freed += sz; total -= sz
        except Exception:
            pass
    return freed // 1_000_000


def _probe_info(path):
    """回傳 (秒數, fps, Mbps)"""
    r = _run([_ffmpeg(), "-hide_banner", "-i", path])
    err = r.stderr.decode("utf-8", "ignore")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 0.0
    f = re.search(r"(\d+(?:\.\d+)?)\s*fps", err)
    fps = float(f.group(1)) if f else 30.0
    try:
        mbps = os.path.getsize(path) * 8 / max(0.1, dur) / 1e6
    except Exception:
        mbps = 0.0
    return dur, fps, mbps


# ---------- 每人一組帳號（Firebase Authentication）----------
# 登入後把 refresh token 存在本機（Windows 用 DPAPI 加密，只有這台電腦這個使用者解得開），之後自動換短效 id token 呼叫雲端
AUTH_FILE = os.path.join(DATA_DIR, "auth.bin")
FIREBASE_INIT_URL = "https://vvdouble-shopline.web.app/__/firebase/init.json"      # 公開的 web 設定（apiKey 設計上就是公開的）
_fb_cfg = {}
_auth = {"refresh": "", "email": "", "id_token": "", "exp": 0}


def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        return data
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    inp = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inp), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI 失敗")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _auth_load():
    try:
        raw = _dpapi(open(AUTH_FILE, "rb").read(), False)
        d = json.loads(raw.decode("utf-8"))
        _auth.update({"refresh": d.get("refresh", ""), "email": d.get("email", ""), "id_token": "", "exp": 0})
    except Exception:
        pass


def _auth_save():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not _auth["refresh"]:
        try:
            os.remove(AUTH_FILE)
        except Exception:
            pass
        return
    raw = json.dumps({"refresh": _auth["refresh"], "email": _auth["email"]}).encode("utf-8")
    with open(AUTH_FILE, "wb") as f:
        f.write(_dpapi(raw, True))


def _fb_api_key():
    import urllib.request
    if not _fb_cfg:
        with urllib.request.urlopen(FIREBASE_INIT_URL, timeout=15) as r:
            _fb_cfg.update(json.loads(r.read().decode("utf-8")))
    return _fb_cfg["apiKey"]


def _fb_post(url, payload):
    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        nice = {"INVALID_PASSWORD": "密碼錯誤", "EMAIL_NOT_FOUND": "沒有這個帳號", "INVALID_LOGIN_CREDENTIALS": "信箱或密碼錯誤",
                "USER_DISABLED": "這個帳號已停用", "TOO_MANY_ATTEMPTS_TRY_LATER": "錯太多次，請稍後再試", "TOKEN_EXPIRED": "登入已過期，請重新登入"}
        raise RuntimeError(nice.get(msg.split(" ")[0], msg or f"HTTP {e.code}"))


def _auth_login(email, password):
    j = _fb_post(f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={_fb_api_key()}",
                 {"email": email, "password": password, "returnSecureToken": True})
    _auth.update({"refresh": j["refreshToken"], "email": j.get("email", email), "id_token": j["idToken"], "exp": time.time() + int(j.get("expiresIn", 3600)) - 60})
    _auth_save()


def _auth_token():
    """回傳有效的 id token；沒登入回 None"""
    if not _auth["refresh"]:
        return None
    if _auth["id_token"] and time.time() < _auth["exp"]:
        return _auth["id_token"]
    try:
        j = _fb_post(f"https://securetoken.googleapis.com/v1/token?key={_fb_api_key()}", {"grant_type": "refresh_token", "refresh_token": _auth["refresh"]})
    except RuntimeError:
        _auth.update({"refresh": "", "id_token": "", "exp": 0}); _auth_save()
        return None
    _auth.update({"id_token": j["id_token"], "exp": time.time() + int(j.get("expires_in", 3600)) - 60, "refresh": j.get("refresh_token", _auth["refresh"])})
    return _auth["id_token"]


def _auth_logout():
    _auth.update({"refresh": "", "email": "", "id_token": "", "exp": 0})
    _auth_save()


_auth_load()


def _maybe_transcode(path, emit=None):
    """太重的檔轉成輕量版（1080p 以內、30fps、H.264 CRF18、保留旋轉與聲音）；回傳要用的路徑與說明"""
    dur, fps, mbps = _probe_info(path)
    if mbps <= HEAVY_MBPS and fps <= 50:
        return path, ""
    os.makedirs(TRANSCODE_DIR, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    out = os.path.join(TRANSCODE_DIR, f"{stem}_{_file_key(path)[:8]}.mp4")
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out, f"已用轉檔版（原檔 {mbps:.0f}Mbps/{fps:.0f}fps）"
    if emit:
        emit("analyzing", {"i": 0, "n": 1, "name": f"{os.path.basename(path)} 太重，轉檔中…（{mbps:.0f}Mbps/{fps:.0f}fps）"})
    cmd = [_ffmpeg(), "-y", "-v", "error", "-i", path,
           "-vf", "scale='min(1080,iw)':-2:flags=lanczos,fps=30",
           "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
           "-c:a", "aac", "-b:a", "128k", out + ".part.mp4"]
    r = _run(cmd, timeout=1800)
    if r.returncode != 0 or not os.path.exists(out + ".part.mp4"):
        return path, "轉檔失敗，使用原檔"
    os.replace(out + ".part.mp4", out)
    return out, f"已轉檔（原檔 {mbps:.0f}Mbps/{fps:.0f}fps）"


def _to_rfc3339(local_str):
    """'2026-11-02T22:00'（本機／台灣時間）→ '2026-11-02T14:00:00Z'"""
    d = dt.datetime.fromisoformat(local_str)
    if d.tzinfo is None:
        d = d.astimezone()          # 當成本機時區
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_key(path):
    st = os.stat(path)
    return hashlib.md5(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode("utf-8")).hexdigest()


def _thumb(path, t, key):
    out = os.path.join(THUMB_DIR, key + ".jpg")
    if not os.path.exists(out):
        _run([_ffmpeg(), "-hide_banner", "-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
              "-vf", "scale=-2:360", "-q:v", "5", out])
    if os.path.exists(out):
        with open(out, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode("ascii")
    return ""


def _thumb_strip(path, dur, key, n=6):
    """滑過看片段用：抽 n 張小圖橫向拼成一張（每格 160×284）。只解關鍵影格，4K 大檔也只要一兩秒"""
    out = os.path.join(THUMB_DIR, key + "_strip2.jpg")
    if not os.path.exists(out):
        dur = max(0.5, float(dur or 0))
        # 關鍵影格少（手機長 GOP）時 fps 會不足 n 張 → tile 補黑格；tpad 用最後一格補滿
        vf = (f"fps={n}/{dur:.3f}:round=up,tpad=stop_mode=clone:stop={n},"
              f"scale=160:284:force_original_aspect_ratio=increase,crop=160:284,setsar=1,tile={n}x1")
        _run([_ffmpeg(), "-hide_banner", "-y", "-skip_frame", "nokey", "-i", path, "-vf", vf,
              "-frames:v", "1", "-q:v", "6", out], timeout=120)
        # 關鍵影格太少（整條都是同一格）→ 改完整解碼一次（先縮小再取，4K 也只要幾秒）
        try:
            from PIL import Image, ImageChops
            im = Image.open(out).convert("L")
            tiles = [im.crop((i * 160, 0, (i + 1) * 160, 284)) for i in range(n)]
            same = all(ImageChops.difference(tiles[0], t).getbbox() is None for t in tiles[1:])
            if same and dur > 3:
                vf2 = (f"scale=160:284:force_original_aspect_ratio=increase,crop=160:284,setsar=1,"
                       f"fps={n}/{dur:.3f}:round=up,tpad=stop_mode=clone:stop={n},tile={n}x1")
                _run([_ffmpeg(), "-hide_banner", "-y", "-i", path, "-vf", vf2, "-frames:v", "1", "-q:v", "6", out], timeout=180)
        except Exception:
            pass
    if os.path.exists(out):
        with open(out, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode("ascii")
    return ""


def _has_person(path, duration):
    """快速看 5 格有沒有人；偵測不到 → 當近拍。回傳 (有人, 多人)：2 格以上看到 2 個人就算多人合照（站太近重疊時可能數不到，介面可手動改）"""
    if vision is None or not vision.available():
        return None, False
    found = 0
    multi = 0
    for frac in (0.15, 0.35, 0.5, 0.65, 0.85):
        t = max(0.0, duration * frac)
        r = _run([_ffmpeg(), "-hide_banner", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                  "-vf", "scale=320:-2", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"])
        raw = r.stdout
        if not raw or len(raw) % (320 * 3):
            continue
        h = len(raw) // (320 * 3)
        img = np.frombuffer(raw, dtype=np.uint8).reshape(h, 320, 3)
        try:
            people = vision.detect_people(np.stack([img]))
        except Exception:
            people = None
        if people and people[0] is not None:
            found += 1
            if people[0].get("count", 1) >= 2:
                multi += 1
    return found >= 1, multi >= 2


class Api:
    """注意：公開屬性只能放簡單資料（dict/list/str），pywebview 啟動時會遞迴掃描所有公開屬性。"""
    def __init__(self):
        self._window = None
        self.settings = {**DEFAULT_SETTINGS, **_load_json(SETTINGS_FILE, {})}
        self.models = _load_json(MODELS_FILE, None)
        if not self.models:                    # 新電腦：從公司 Dropbox 帶入（上次 Dropbox 還沒同步好也會再試）
            self.models = self._migrate_models_csv()
        self.history = _load_json(HISTORY_FILE, [])
        self._faces = None
        self._face_cache = {}          # 影片路徑 → 這次讀入時算好的臉部特徵（產生草稿後用來學習）
        self._face_learning = ""       # 背景學習進度文字
        if face is not None and face.available():
            try:
                self._faces = face.Gallery(FACES_FILE)
                seed = _load_json(os.path.join(PRIVATE_DIR, "faces_seed.json"), {}).get("people", {})
                for name, vs in seed.items():          # 共用樣本：只在這台還沒有這個人的樣本時補進去
                    if vs and not self._faces.data.get(name):
                        self._faces.add(name, vs, check=False)
                self._faces.save()
                if not face._load():
                    print(f"人臉模型載入失敗：{face.LOAD_ERROR}")
            except Exception as e:
                print(f"人臉名單載入失敗：{e}")
                self._faces = None
        self._busy = False             # 製作草稿／直播切款
        self._pub_jobs = []            # 上傳排隊：[{id, name, ...}]，第一個是正在傳的；和製作互不影響
        self._pub_lock = threading.Lock()
        self.ext = _load_json(EXT_FILE, [])
        self._ext_picked = set()       # 只有用選檔視窗選過的檔案，介面才能要求上傳
        for x in self.ext:             # 上次傳到一半就關掉：不自動重傳，避免重複上架
            if x.get("state") == "uploading":
                x.update(state="failed", error="上次上傳中途關掉了，請先到 YouTube 確認沒有重複，再重傳")
        self._sheet_busy = False
        self._events = []
        self._lock = threading.Lock()

    # ---------- 基本 ----------
    def _js(self, code):
        if self._window:
            try:
                self._window.evaluate_js(code)
            except Exception:
                pass

    def _emit(self, event, payload):
        with self._lock:
            self._events.append({"event": event, "payload": payload})
            if len(self._events) > 500:
                self._events = self._events[-500:]
        try:
            print(f"[{event}] {json.dumps(payload, ensure_ascii=False)[:160]}")
        except Exception:
            pass

    def poll_events(self):
        """介面每半秒來拿一次事件（不依賴後端推送）"""
        with self._lock:
            ev, self._events = self._events, []
        return {"events": ev, "busy": self._busy, "uploads": self._uploads()}

    def _migrate_models_csv(self):
        models = []
        for cand in (os.path.join(PRIVATE_DIR, "模特資料.csv"), os.path.join(HERE, "模特資料.csv")):
            if os.path.exists(cand):
                for enc in ("utf-8-sig", "cp950"):
                    try:
                        with open(cand, encoding=enc, newline="") as f:
                            for r in csv.DictReader(f):
                                r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
                                if r.get("名字"):
                                    models.append({"name": r["名字"], "height": re.sub(r"\D", "", r.get("身高", "")),
                                                   "weight": re.sub(r"\D", "", r.get("體重", ""))})
                        break
                    except UnicodeDecodeError:
                        continue
                break
        if models:                              # 找不到檔案就不存空名單，下次開啟再試
            _save_json(MODELS_FILE, models)
        return models

    def _models_map(self):
        return {m["name"].upper(): {"名字": m["name"], "身高": m.get("height", ""), "體重": m.get("weight", "")}
                for m in self.models if m.get("name")}

    def _beauty_names(self, force=False):
        if not force and getattr(self, "_beauty_cache", None) is not None:
            return self._beauty_cache
        try:
            g.DRAFT_FOLDER = self.settings["draft_folder"]
            self._beauty_cache = sorted(g.load_beauty().keys())
        except Exception:
            self._beauty_cache = []
        return self._beauty_cache

    def get_state(self):
        g.DRAFT_FOLDER = self.settings["draft_folder"]
        return {
            "settings": self.settings,
            "models": self.models,
            "beauty": self._beauty_names(),
            "history": self.history[-50:],
            "music": self.music_list(),
            "capcut_running": g.capcut_running(),
            "draft_folder_ok": os.path.isdir(self.settings["draft_folder"]),
            "vision_ok": bool(vision and vision.available()),
            "face_ok": self._faces is not None,
            "face_counts": self._faces.counts() if self._faces else {},
            "face_learning": self._face_learning,
            "face_error": (getattr(face, "LOAD_ERROR", "") if face else "face 模組缺少") if self._faces else "",
            "vision_error": VISION_ERROR or ("" if (vision and vision.available()) else getattr(vision, "LOAD_ERROR", "模型或套件缺少")),
            "version": VERSION,
            "auth": self.auth_state(),
            "disk": {"free_gb": round(_disk_free_gb(DATA_DIR), 1), "transcode_mb": _dir_size(TRANSCODE_DIR) // 1_000_000 if os.path.isdir(TRANSCODE_DIR) else 0},
            # 版型（LOOKBOOK／相機／郵票…）已停用，改用開頭動畫；設定 show_layouts=true 可叫回來
            "layouts": layouts.list_layouts() if (layouts and self.settings.get("show_layouts")) else [],
            "openings": self.opening_list(),
            "uses": self.layout_uses(),
            "cards": {"layouts": cards.LAYOUTS, "tags": cards.TAGS, "tag2": cards.TAG2_DEFAULT},
            "frozen": FROZEN,
            "log_file": LOG_FILE,
        }

    def capcut_running(self):
        return g.capcut_running()

    def ui_ready(self):
        """介面初始化完成後才把視窗顯示出來（載入中拖曳視窗會卡死）"""
        self._show_window()
        return True

    def _show_window(self):
        if getattr(self, "_shown", False) or not self._window:
            return
        self._shown = True
        try:
            self._window.show()
        except Exception:
            pass

    def session_save(self, data):
        """製作頁內容本機暫存（每次變動都存，關掉再開會回來）"""
        try:
            _save_json(SESSION_FILE, {"ts": dt.datetime.now().timestamp(), "products": data.get("products") or [], "cur": int(data.get("cur") or 0)})
        except Exception as e:
            print(f"session_save 失敗：{e}")
        return True

    def session_load(self):
        """讀回上次的製作頁內容；影片檔已經不存在的段落自動略過，沒有影片的商品也略過"""
        s = _load_json(SESSION_FILE, None)
        if not s:
            return None
        products = []
        for p in s.get("products") or []:
            clips = []
            for c in p.get("clips") or []:
                if not c.get("path"):
                    continue
                if not os.path.exists(c["path"]) and c.get("source") and os.path.exists(c["source"]):
                    c = dict(c, path=c["source"])        # 轉檔快取被清掉：先指回原檔，產生前會再轉
                if os.path.exists(c["path"]):
                    clips.append(c)
            if not clips and not (p.get("name") or "").strip():
                continue
            p = dict(p, clips=clips)
            if p.get("music") and not os.path.exists((p["music"] or {}).get("path", "")):
                p["music"] = None
            if p.get("background") and not os.path.exists(p["background"]):
                p["background"] = ""
            products.append(p)
        if not products:
            return None
        return {"products": products, "cur": min(int(s.get("cur") or 0), len(products) - 1), "ts": s.get("ts")}

    def session_clear(self):
        try:
            if os.path.exists(SESSION_FILE):
                os.remove(SESSION_FILE)
        except Exception:
            pass
        return True

    def save_settings(self, patch):
        self.settings.update(patch or {})
        _save_json(SETTINGS_FILE, self.settings)
        return self.settings

    def choose_folder(self, title=""):
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        return r[0] if r else None

    def open_path(self, path):
        try:
            os.startfile(path)
            return True
        except Exception:
            return False

    def open_capcut(self):
        for cand in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "CapCut", "Apps", "CapCut.exe"),):
            if os.path.exists(cand):
                subprocess.Popen([cand])
                return True
        return False

    # ---------- 片段 ----------
    def choose_videos(self):
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                           file_types=("影片 (*.mp4;*.mov;*.m4v)", "所有檔案 (*.*)"))
        return self.add_paths(list(r or []))

    def add_paths(self, paths):
        """分析影片：長度、縮圖、有沒有人；資料夾會展開"""
        files = []
        for p in paths or []:
            if os.path.isdir(p):
                for f in sorted(os.listdir(p)):
                    fp = os.path.join(p, f)
                    if f.lower().endswith(VIDEO_EXT):
                        files.append(fp)
                    elif f.lower().endswith(AUDIO_EXT):
                        files.append(fp)
            elif p.lower().endswith(VIDEO_EXT + AUDIO_EXT):
                files.append(p)
        out = {"clips": [], "music": []}
        total = len(files)
        for i, fp in enumerate(files):
            self._emit("analyzing", {"i": i, "n": total, "name": os.path.basename(fp)})
            if fp.lower().endswith(AUDIO_EXT):
                out["music"].append({"path": fp, "name": os.path.basename(fp)})
                continue
            try:
                src = fp
                fp, note = _maybe_transcode(fp, self._emit)
                if note:
                    print(f"{os.path.basename(src)}：{note}")
                dur = _probe_duration(fp)
                key = _file_key(fp)
                thumb = _thumb(fp, min(1.0, dur / 2), key)
                try:
                    strip = _thumb_strip(fp, dur, key)
                except Exception:
                    strip = ""
                person, multi = _has_person(fp, dur)
                who, who_score, guess = "", 0.0, ""
                # person 可能是 None（人物偵測未啟用）：這時仍跑人臉辨識，只有明確判成近拍／多人才略過
                if self._faces and person is not False and not multi:
                    try:
                        embs = face.clip_embeddings(fp)
                        ranked = self._faces.scores(embs) if embs else []
                        if not embs:
                            _fr = face._decode_sampled(fp, n=3)
                            print(f"人臉診斷 {os.path.basename(src)}：取幀 {0 if _fr is None else len(_fr)} 格"
                                  f"{'' if _fr is None else ' ' + 'x'.join(map(str, _fr.shape[1:3]))}；ffmpeg={vision._ffmpeg() if vision else '?'}")
                        if embs:
                            self._face_cache[fp] = embs
                            who, who_score = self._faces.identify(embs)
                            if who and who.upper() not in {(m.get("name") or "").upper() for m in self.models}:
                                who = ""        # 名單裡有、但模特資料已刪掉的人：不自動填
                        # 診斷：抓到幾格臉、前兩名分數（黑色視窗與卡片提示都看得到）
                        guess = "、".join(f"{n} {sc:.2f}" for sc, n in ranked[:2])
                        if not embs:
                            guess = ("模型載入失敗：" + face.LOAD_ERROR) if face.LOAD_ERROR else "沒抓到臉"
                        print(f"人臉 {os.path.basename(src)}：{len(embs)} 格有臉；{guess} → {who or '未達門檻'}")
                    except Exception as e:
                        print(f"人臉辨識失敗 {os.path.basename(src)}：{e}")
                out["clips"].append({
                    "id": key, "path": fp, "source": src, "name": os.path.basename(src), "duration": round(dur, 1),
                    "thumb": thumb, "strip": strip, "closeup": (person is False), "multi": bool(multi), "person": person,
                    "transcoded": bool(note), "face": who or "", "face_score": round(float(who_score or 0), 2), "face_guess": guess,
                })
            except Exception as e:
                out["clips"].append({"id": _file_key(fp), "path": fp, "name": os.path.basename(fp),
                                     "duration": 0, "thumb": "", "closeup": False, "error": str(e)})
        self._emit("analyzing", {"i": total, "n": total, "name": ""})
        return out

    # ---------- 音樂試聽：能量曲線、拍點、建議起點 ----------
    def music_info(self, path):
        if not path or not os.path.exists(path):
            return {"ok": False, "error": "找不到音樂檔"}
        key = os.path.basename(path)
        meta = dict(self._music_index().get(key, {}))
        if not meta.get("wave") or not meta.get("bpm"):
            try:
                beats, bpm = g.detect_beats(path)
                if beats:
                    si, _ = g.music_start_index(beats, path, 20)
                    wave, dur = g.energy_curve(path)
                    meta.update({"bpm": round(bpm), "start": round(beats[si], 1), "wave": wave, "duration": dur, "beat0": round(beats[0], 3)})
                    idx = self._music_index()
                    idx.setdefault(key, {}).update({k: meta[k] for k in ("bpm", "start", "wave", "duration", "beat0")})
                    self._music_save(idx)
            except Exception as e:
                return {"ok": False, "error": str(e)}
        from urllib.parse import quote
        return {"ok": True, "bpm": meta.get("bpm"), "start": meta.get("start"), "wave": meta.get("wave") or [],
                "duration": meta.get("duration") or 0, "beat0": meta.get("beat0") or 0, "url": "/media?p=" + quote(path)}

    # ---------- 節奏預覽（和產生時同一套 planner） ----------
    def plan_preview(self, spec):
        import planner as P
        clips = [c for c in (spec.get("clips") or []) if c.get("path")]
        closes = [c for c in clips if c.get("closeup")]
        multis = [c for c in clips if c.get("multi") and not c.get("closeup")]
        models = [c for c in clips if not c.get("closeup") and not c.get("multi")]
        groups, order = {}, []
        for c in models:
            k = (c.get("model") or "").upper()
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(c)
        groups = [(k, groups[k]) for k in order]
        lay = layouts.LAYOUTS.get(spec.get("layout") or "") if layouts else None
        pattern = lay["pattern"].split(",") if lay else None
        bpm = None
        mp = (spec.get("music") or {}).get("path")
        if mp:
            meta = self._music_index().get(os.path.basename(mp), {})
            bpm = meta.get("bpm")
        beat_len = 60.0 / float(bpm) if bpm else 0.5
        out = {"bpm": bpm, "modes": {}}
        for mode in ("20", "25", "fit"):
            try:
                r = P.build_sequence(groups, closes, pattern, mode, beat_len, spec.get("layout") or "", multis=multis)
            except Exception as e:
                out["modes"][mode] = {"error": str(e)}
                continue
            seq = []
            for kind, c, nb in r["seq"]:
                sec = P.LAYOUT_SEC if kind == "layout" else round(nb * beat_len, 2)
                seq.append({"kind": kind, "name": (c or {}).get("name") or os.path.basename((c or {}).get("path", "")) if c else "版型",
                            "model": (c or {}).get("model", "") if c else "", "beats": nb, "sec": sec})
            out["modes"][mode] = {"seq": seq, "n_m": r["n_m"], "n_d": r["n_d"], "total": r["total"],
                                  "skipped": [x.get("name") or os.path.basename(x.get("path", "")) for x in r["skipped"]]}
        return out

    # ---------- 產生 ----------
    def clear_transcode(self):
        """設定頁「清理」：把轉檔快取全部刪掉（下次用到會再轉）"""
        mb = _prune_transcode(force_all=True)
        return {"ok": True, "freed_mb": mb, "free_gb": round(_disk_free_gb(DATA_DIR), 1)}

    def generate(self, jobs):
        """jobs = [spec, ...]；在背景執行，進度用事件回報"""
        if self._busy:
            return {"ok": False, "error": "還在產生中"}
        if g.capcut_running():
            return {"ok": False, "error": "CapCut 還開著，請先完全關閉"}
        # 磁碟快滿會在轉檔／寫草稿時 Errno 28，先擋下來講清楚
        _prune_transcode()
        for label, path in (("C 槽", DATA_DIR), ("草稿資料夾", self.settings.get("draft_folder") or DATA_DIR)):
            free = _disk_free_gb(path)
            if free < MIN_FREE_GB:
                return {"ok": False, "error": f"磁碟空間不足：{label}只剩 {free:.1f} GB（至少要 {MIN_FREE_GB} GB）。請清理硬碟（CapCut 舊草稿、下載資料夾、資源回收桶）後再試"}
        self._busy = True
        threading.Thread(target=self._generate_worker, args=(jobs,), daemon=True).start()
        return {"ok": True}

    def _generate_worker(self, jobs):
        # 卡住時每 30 秒把所有執行緒在哪一行印到黑色視窗，方便除錯
        try:
            import faulthandler
            faulthandler.dump_traceback_later(30, repeat=True)
        except Exception:
            pass
        g.DRAFT_FOLDER = self.settings["draft_folder"]
        g.BEAUTY_FILE = BEAUTY_PATH
        g.STYLE_FILE = os.path.join(CORE, "樣式.json")
        models = self._models_map()
        results = []
        try:
            for ji, spec in enumerate(jobs):
                name = spec.get("name") or f"草稿{ji + 1}"
                # 太重的相機檔（舊的工作階段帶回來、或轉檔失敗的）在產生前再轉一次；轉過的直接用快取
                for c in spec.get("clips") or []:
                    try:
                        # 轉檔快取被清掉（放超過兩週／超過容量／按過清除）→ 回到原始檔重新轉，不要直接報找不到
                        if c.get("path") and not os.path.exists(c["path"]) and c.get("source") and os.path.exists(c["source"]):
                            self._emit("log", {"job": ji, "msg": f"{os.path.basename(c.get('source', ''))}：轉檔版已被清掉，從原檔重新轉"})
                            c["path"] = c["source"]
                        p2, note = _maybe_transcode(c.get("path", ""), lambda ev, p: self._emit("log", {"job": ji, "msg": p.get("name", "")}))
                        if p2 != c.get("path"):
                            self._emit("log", {"job": ji, "msg": f"{os.path.basename(c.get('path', ''))}：{note}"})
                            c["path"] = p2
                    except Exception as e:
                        self._emit("log", {"job": ji, "msg": f"轉檔檢查失敗：{e}"})
                # 需要底圖的版型沒選底圖 → 自動用當期「形象擺拍」（從影片所在的 Dropbox 檔期資料夾找，找不到就最新檔期）
                try:
                    lay = layouts.LAYOUTS.get(spec.get("layout") or "") if layouts else None
                    needs = bool(lay and any(r.get("role") == "P" for r in lay.get("regions", [])))
                    if needs and not (spec.get("background") or "").strip():
                        first = next((c.get("path") for c in spec.get("clips") or [] if c.get("path")), "")
                        pool, period = self._period_bg_pool(os.path.dirname(first) if first else (self._bg_root() or ""))
                        if pool:
                            spec["background"] = pool[0]["path"]
                            self._emit("log", {"job": ji, "msg": f"自動帶底圖：{os.path.basename(period)}／{pool[0]['name']}"})
                        else:
                            self._emit("log", {"job": ji, "msg": "這個版型需要底圖，但找不到當期的形象擺拍／空景"})
                except Exception:
                    traceback.print_exc()
                # 一定要有音樂：沒選就從音樂庫帶用最少、最久沒用的一首（這批不重複）
                try:
                    mp = (spec.get("music") or {}).get("path") if spec.get("music") else None
                    if not mp or not os.path.exists(mp):
                        used = [(j.get("music") or {}).get("path") for j in jobs if j is not spec and j.get("music")]
                        pick = self.music_pick("least_used", exclude=[u for u in used if u])
                        if pick:
                            spec["music"] = {"path": pick["path"], "start": None}
                            self._emit("log", {"job": ji, "msg": f"沒選音樂，自動帶：{pick.get('name') or os.path.basename(pick['path'])}"})
                        else:
                            self._emit("log", {"job": ji, "msg": "沒選音樂，音樂庫也是空的，這支沒配樂"})
                except Exception:
                    traceback.print_exc()
                # 開頭動畫：random → 從開頭動畫庫挑沒用過的（這批不重複）
                try:
                    op = (spec.get("opening") or "").strip()
                    if op == "random":
                        used = [j.get("opening") for j in jobs if j.get("opening") and j.get("opening") != "random"]
                        pick = self.opening_pick(exclude=used)
                        spec["opening"] = pick or ""
                        if pick:
                            self._emit("log", {"job": ji, "msg": f"自動挑開頭動畫：{os.path.splitext(os.path.basename(pick))[0]}"})
                        else:
                            self._emit("log", {"job": ji, "msg": "找不到開頭動畫庫（官網部門\\開頭動畫），這支不疊開頭"})
                    elif op and not os.path.exists(op):
                        self._emit("log", {"job": ji, "msg": f"開頭動畫檔不在了：{os.path.basename(op)}，這支不疊開頭"})
                        spec["opening"] = ""
                except Exception:
                    traceback.print_exc()
                # 字卡版型：random → 這批不重複、用最少的先
                try:
                    cd = spec.get("card") or {}
                    lay = str(cd.get("layout") or "")
                    if lay == "random" or (lay and lay not in cards.BUILDERS):   # 已取消的版型（例如 03）也改成自動挑
                        used = [(j.get("card") or {}).get("layout") for j in jobs if j is not spec]
                        cd["layout"] = self.card_pick(exclude=[u for u in used if u and u != "random"])
                        spec["card"] = cd
                        self._emit("log", {"job": ji, "msg": f"自動挑字卡版型：{cd['layout']} {next((x['name'] for x in cards.LAYOUTS if x['id'] == cd['layout']), '')}"})
                except Exception:
                    traceback.print_exc()
                spec.setdefault("options", {})
                for k in ("max_total", "mid_closeup", "person_center", "stabilize", "beauty", "length_mode"):
                    spec["options"].setdefault(k, self.settings.get(k))
                self._emit("job_start", {"job": ji, "name": name})

                def log(msg, ji=ji):
                    self._emit("log", {"job": ji, "msg": str(msg)})

                def prog(i, n, f, ji=ji):
                    self._emit("progress", {"job": ji, "i": i, "n": n, "name": f})

                try:
                    if spec.get("mode") == "talk":
                        if talk is None:
                            raise RuntimeError("講解模式模組載入失敗")
                        r = talk.build_talk_draft(spec, models, log=log, progress=prog,
                                                  transcribe=lambda b64: self._cloud("transcribe", {"audio": b64}, timeout=240),
                                                  lookup=lambda name: self.find_products(name),
                                                  condense=lambda sents, target, name: self._cloud("condense", {"sentences": sents, "target": target, "name": name}, timeout=120))
                    else:
                        r = engine.build_draft(spec, models, log=log, progress=prog)
                except Exception as e:
                    r = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
                    self._report_error(f"產生草稿：{name}", r["error"], r["trace"])
                r["job"] = ji
                r["name"] = name
                r["music"] = (spec.get("music") or {}).get("path")
                r["colors"] = spec.get("colors") or []
                r["sku"] = spec.get("sku") or ""
                r["extras"] = [{"name": (e.get("name") or "").strip(), "sku": (e.get("sku") or "").strip()}
                               for e in (spec.get("extras") or []) if (e.get("name") or "").strip()]
                r["spec"] = {k: v for k, v in spec.items() if k not in ("sequence", "_replaces", "keep")}      # 預覽頁改順序後重新產生要用
                r["features"] = spec.get("features") or []
                r["background"] = spec.get("background") or ""
                r["opening"] = r.get("opening") or ""
                r["opening_name"] = os.path.splitext(os.path.basename(r["opening"]))[0] if r["opening"] else ""
                r["card"] = r.get("card") or ""
                r["card_name"] = next((x["name"] for x in cards.LAYOUTS if x["id"] == r["card"]), "")
                r["layout"] = spec.get("layout") or ""
                r["layout_name"] = (layouts.LAYOUTS.get(r["layout"], {}).get("name") if (layouts and r["layout"]) else "") or ""
                r["category"] = spec.get("category") or ""
                r["created"] = dt.datetime.now().isoformat(timespec="seconds")
                r["exported"] = False
                r["id"] = hashlib.md5(f"{name}|{r['created']}".encode("utf-8")).hexdigest()[:10]
                results.append(r)
                if r.get("ok"):
                    if spec.get("_replaces"):
                        self.history = [h for h in self.history if h.get("id") != spec["_replaces"]]
                        r["replaces"] = spec["_replaces"]
                    self.history.append({k: v for k, v in r.items() if k not in ("trace",)})
                    _save_json(HISTORY_FILE, self.history)
                    self._face_learn_spec(spec)
                    self._status_set_rec(r, {"name": name, "draft_at": r["created"],
                                                             "draft_by": os.environ.get("COMPUTERNAME", "")})
                    if r.get("music"):
                        self._music_touch(r["music"], bpm=r.get("bpm"), start=r.get("music_start"))
                    self._cloud_event("draft", name, r.get("layout_name") or "標準")
                self._emit("job_done", r)
        finally:
            try:
                import faulthandler
                faulthandler.cancel_dump_traceback_later()
            except Exception:
                pass
            self._busy = False
            self._emit("all_done", {"results": results})

    # ---------- 已匯出 ----------
    def history_delete(self, ids):
        """刪除完成頁的紀錄（只刪 app 內的紀錄，不動 CapCut 草稿、YouTube、商品頁）"""
        ids = set(ids or [])
        if any(self._uploading(i) for i in ids):
            return {"ok": False, "error": "這支正在上傳，傳完再刪"}
        before = len(self.history)
        self.history = [h for h in self.history if h.get("id") not in ids]
        _save_json(HISTORY_FILE, self.history)
        return {"ok": True, "removed": before - len(self.history)}

    def rebind_product(self, hist_id, item):
        """完成頁：草稿選錯商品、影片已剪好 → 把這筆紀錄改綁到另一個商品（名稱／貨號／顏色換掉，成品檔沿用）"""
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        if self._uploading(hist_id):
            return {"ok": False, "error": "這支正在上傳，傳完再改"}
        if rec.get("youtube_id"):
            return {"ok": False, "error": "這支已經上傳 YouTube，請先「撤下」再改綁"}
        new_name = (item or {}).get("name", "").strip()
        if not new_name:
            return {"ok": False, "error": "沒有選商品"}
        old_key = rec.get("sku") or rec.get("name")
        rec["rebound_from"] = rec.get("name")
        rec["name"] = new_name
        rec["sku"] = (item.get("sku") or "").strip()
        rec["colors"] = item.get("colors") or []
        rec["features"] = item.get("features") or []
        rec["category"] = item.get("category") or ""
        _save_json(HISTORY_FILE, self.history)
        # 製作狀態：舊商品的「已產草稿」拿掉（若沒有別筆），新商品記上
        try:
            idx = self._status_index()
            if old_key in idx and not any(h is not rec and (h.get("sku") or h.get("name")) == old_key and h.get("ok") for h in self.history):
                idx.pop(old_key, None)
                _save_json(self._status_path(), idx)
        except Exception:
            traceback.print_exc()
        self._status_set(rec.get("sku") or new_name, {"name": new_name, "draft_at": rec.get("created"),
                                                      "exported_at": rec.get("exported_at"), "export_file": rec.get("export_file")})
        return {"ok": True, "record": rec}

    def pick_export_file(self, hist_id):
        """手動指定這筆的成品檔（改綁商品後檔名對不上時用）"""
        import webview
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                            directory=self.settings.get("export_folder") or "", file_types=("影片 (*.mp4;*.mov)",))
        if not r:
            return {"ok": False, "error": "取消"}
        rec["export_file"] = r[0]
        rec["exported"] = True
        rec["exported_at"] = rec.get("exported_at") or dt.datetime.now().isoformat(timespec="seconds")
        _save_json(HISTORY_FILE, self.history)
        self._status_set_rec(rec, {"name": rec["name"], "exported_at": rec["exported_at"], "export_file": r[0]})
        return {"ok": True, "file": r[0], "record": rec}

    def mark_exported(self, hist_id, exported):
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        found = self._find_export(rec["name"])
        if exported and not found:
            return {"ok": False, "error": "成品資料夾裡沒有這支影片", "export_folder": self.settings.get("export_folder")}
        rec["exported"] = bool(exported)
        rec["export_file"] = found if exported else None
        rec["exported_at"] = dt.datetime.now().isoformat(timespec="seconds") if exported else None
        _save_json(HISTORY_FILE, self.history)
        for key in set(self._rec_keys(rec)) | {rec["name"]}:
            self._status_set(key, {"name": rec["name"], "exported_at": rec["exported_at"], "export_file": rec["export_file"]})
        uses = None
        if exported:
            self._cloud_event("export", rec["name"])
        if rec.get("music"):
            uses = self._music_use(rec["music"], rec["name"], +1 if exported else -1)
        if rec.get("background"):
            self._bg_use(rec["background"], rec["name"], +1 if exported else -1)
        return {"ok": True, "file": found, "music_uses": uses}

    def _find_export(self, name):
        folder = self.settings.get("export_folder")
        if not folder or not os.path.isdir(folder):
            return None
        safe = re.sub(r"[\\/:*?\"<>|]", "", name)
        cands = []
        for f in os.listdir(folder):
            if f.lower().endswith((".mp4", ".mov")) and (safe in f or f.startswith(safe[:12])):
                fp = os.path.join(folder, f)
                cands.append((os.path.getmtime(fp), fp))
        return max(cands)[1] if cands else None

    # ---------- 音樂庫 ----------
    # ---------- 待製作清單（Google 試算表 → Apps Script 網址） ----------
    def _status_path(self):
        """全公司共用的製作狀態檔：放在音樂庫的上一層（官網部門），沒有就放本機"""
        mf = self.settings.get("music_folder") or ""
        parent = os.path.dirname(mf.rstrip("\\/")) if mf else ""
        if parent and os.path.isdir(parent):
            return os.path.join(parent, STATUS_NAME)
        return os.path.join(DATA_DIR, STATUS_NAME)

    def _status_index(self):
        return _load_json(self._status_path(), {}) or {}

    @staticmethod
    def _rec_keys(rec):
        """待製作清單用的鍵：主商品（貨號或品名）＋每件搭配商品"""
        keys = [rec.get("sku") or rec.get("name") or ""]
        for e in rec.get("extras") or []:
            keys.append(e.get("sku") or e.get("name") or "")
        return [k for k in keys if k]

    def _status_set_rec(self, rec, patch):
        for k in self._rec_keys(rec):
            self._status_set(k, patch)

    def _status_set(self, key, patch):
        if not key:
            return
        try:
            idx = self._status_index()
            rec = idx.get(key, {})
            rec.update(patch)
            idx[key] = rec
            _save_json(self._status_path(), idx)
        except Exception:
            traceback.print_exc()

    def todo_status(self):
        """待製作頁切回來時只重讀製作狀態（本機，很快），不用重抓 Shopline"""
        # 共用狀態檔寫不進去時（Dropbox 鎖檔），用本機紀錄補：這台做過的一樣看得到已匯出
        idx = dict(self._status_index())
        for h in self.history:
            if not h.get("ok"):
                continue
            for key in (h.get("sku"), h.get("name")):
                if not key:
                    continue
                rec = dict(idx.get(key, {}))
                rec.setdefault("draft_at", h.get("created"))
                if h.get("exported") and not rec.get("exported_at"):
                    rec["exported_at"] = h.get("exported_at") or h.get("created")
                idx[key] = rec
        return {"ok": True, "status": idx,
                "history_names": [h.get("name") for h in self.history if h.get("ok")],
                "history_skus": [h.get("sku") for h in self.history if h.get("ok") and h.get("sku")]}

    def todo_list(self, force=False, days=90):
        """待製作清單：直接從 Shopline 抓近期商品（依排程上架日分檔期）；沒登入時才退回上架排程試算表"""
        cache = _load_json(TODO_CACHE, None)
        data, err, source = None, "", "shopline"
        fresh = cache and cache.get("source") == "shopline" and cache.get("days") == days and (dt.datetime.now().timestamp() - cache.get("ts", 0) < 300)
        if _auth_token():
            if fresh and not force:
                data = cache.get("data")
            else:
                try:
                    data = self._cloud("upcoming", {"days": days}, timeout=60)
                    if not data.get("ok"):
                        raise RuntimeError(data.get("error") or "雲端沒有回應")
                    _save_json(TODO_CACHE, {"source": "shopline", "days": days, "ts": dt.datetime.now().timestamp(), "data": data})
                except Exception as e:
                    err = f"Shopline 讀取失敗：{type(e).__name__}: {e}"
                    data = cache.get("data") if (cache and cache.get("source") == "shopline") else None
        else:
            err = "設定頁還沒登入"
        if not data:
            url = (self.settings.get("todo_url") or "").strip()
            if url:
                source = "sheet"
                try:
                    import urllib.request
                    req = urllib.request.Request(url, headers={"User-Agent": "VVReels/1.0"})
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    err = ""
                except Exception as e:
                    err = (err + "；" if err else "") + f"排程表讀取失敗：{type(e).__name__}: {e}"
        if not data:
            return {"ok": False, "error": err or "沒有資料", "tabs": [], "status": {}}
        tabs = data.get("tabs", [])
        if source == "sheet":
            # 試算表分頁：只認 YYYY-MMDD（前面可帶 emoji），其餘分頁不列
            kept = []
            for t in tabs:
                m = re.search(r"(20\d{2})-(\d{2})(\d{2})", t.get("tab", ""))
                if not m:
                    continue
                t["year"], t["month"], t["day"], t["code"] = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(2) + m.group(3)
                kept.append(t)
            tabs = sorted(kept, key=lambda t: (t["year"], t["month"], t["day"]), reverse=True)[:12]
        for t in tabs:
            t["ym"] = f"{t.get('year') or ''}-{t.get('month')}"
        self._sheet_attach(tabs)
        self._sheet_sync(force=force)
        cached_at = (cache or {}).get("ts") if (fresh and not force) or (err and source == "shopline") else dt.datetime.now().timestamp()
        return {"ok": True, "tabs": tabs, "status": self.todo_status()["status"], "error": err, "source": source,
                "kind_ok": bool((_load_json(SHEET_CACHE, {}) or {}).get("kind_ok")), "sheet_busy": self._sheet_busy,
                "cached_at": dt.datetime.fromtimestamp(cached_at or dt.datetime.now().timestamp()).strftime("%H:%M"),
                "history_names": [h.get("name") for h in self.history if h.get("ok")],
                "history_skus": [h.get("sku") for h in self.history if h.get("ok") and h.get("sku")]}


    # ---------- 上架排程試算表：款別（形象款／特殊企劃款）、照片、上架日 ----------
    def _sheet_attach(self, tabs):
        """把試算表的款別貼到清單上（貨號優先，沒有再用品名）"""
        c = _load_json(SHEET_CACHE, {}) or {}
        by = c.get("items") or {}
        for t in tabs:
            for it in t.get("items", []):
                x = by.get((it.get("sku") or "").upper()) or by.get(self._norm_name(it.get("name"))) or {}
                it["kind"] = x.get("kind", "")

    def _sheet_sync(self, force=False):
        """背景讀試算表（分頁多時要一分多鐘），讀完通知介面。新版 Apps Script 只回近期檔期，很快"""
        url = (self.settings.get("todo_url") or "").strip()
        c = _load_json(SHEET_CACHE, {}) or {}
        age = time.time() - float(c.get("ts") or 0)
        keep = 600 if c.get("kind_ok") else 6 * 3600        # 舊版 Apps Script 很慢又沒有款別，不要一直抓
        if not url or self._sheet_busy or (age < (60 if force else keep)):
            return
        self._sheet_busy = True

        def work():
            try:
                import urllib.request
                u = url + ("&" if "?" in url else "?") + "mode=extra&days=100"
                with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "VVReels/1.0"}), timeout=240) as r:
                    data = json.loads(r.read().decode("utf-8"))
                items = self._sheet_items(data)
                if items:
                    _save_json(SHEET_CACHE, {"ts": time.time(), "kind_ok": int(data.get("v") or 0) >= 2,
                                             "items": {k: {a: b for a, b in v.items() if a != "img"} for k, v in items.items()}})
                    self._emit("sheet_synced", {})      # 款別先出來，照片在後面慢慢補
                    self._sheet_images(items)
            except Exception as e:
                print(f"[試算表] 讀取失敗：{type(e).__name__}: {e}")
            finally:
                self._sheet_busy = False
                self._emit("sheet_synced", {})
        threading.Thread(target=work, daemon=True).start()

    def _sheet_items(self, data):
        out = {}
        for t in data.get("tabs") or []:
            m = re.search(r"(20\d{2})-(\d{2})(\d{2})(?!\d)", t.get("tab", ""))
            if not m or "清點" in t.get("tab", "") or "副本" in t.get("tab", ""):
                continue
            try:
                day = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            except ValueError:
                continue
            for it in t.get("items") or []:
                rec = {"day": day, "kind": re.sub(r"\s+", "", str(it.get("kind") or ""))[:20], "img": str(it.get("img") or "")}
                for k in {(it.get("sku") or "").strip().upper(), self._norm_name(it.get("name"))}:
                    if not k:
                        continue
                    old = out.get(k)
                    if old is None or old["day"] <= day:       # 延期會出現在兩個分頁：用比較晚的那個
                        out[k] = {**rec, "kind": rec["kind"] or (old or {}).get("kind", "")}
        return out

    def _sheet_img_path(self, key):
        return os.path.join(THUMB_DIR, "sheet_" + hashlib.md5(key.encode("utf-8")).hexdigest()[:16] + ".jpg")

    def _sheet_images(self, items):
        """試算表裡的商品圖：網址很快會失效，讀到就存成縮圖。只接受 Google 的網址"""
        import io
        import urllib.request
        from urllib.parse import urlparse
        from PIL import Image
        from concurrent.futures import ThreadPoolExecutor
        todo = {}                        # 同一張圖有貨號、品名兩個名字，只抓一次；新檔期先抓
        for key, it in sorted(items.items(), key=lambda x: x[1]["day"], reverse=True):
            u = it.get("img") or ""
            p = urlparse(u)
            host = (p.hostname or "").lower()
            if p.scheme == "https" and (host == "docs.google.com" or host.endswith(".googleusercontent.com")) and not os.path.exists(self._sheet_img_path(key)):
                todo.setdefault(u, []).append(self._sheet_img_path(key))

        def grab(job):
            u, outs = job
            try:
                with urllib.request.urlopen(u, timeout=20) as r:
                    im = Image.open(io.BytesIO(r.read(15_000_000))).convert("RGB")
                im.thumbnail((480, 640))
                for out in outs:
                    im.save(out, "JPEG", quality=82)
            except Exception as e:
                print(f"[試算表] 圖片讀取失敗：{type(e).__name__}")
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(grab, todo.items()))

    def _photo_index(self):
        """官網部門\\★檔期\\分類 底下每個資料夾就是一個商品；名稱前面常有 ok、組合價，比對時去掉"""
        now = time.time()
        if getattr(self, "_photo_idx", None) and now - self._photo_idx[0] < 300:
            return self._photo_idx[1]
        root, out = self._bg_root(), []
        try:
            for d in sorted(os.listdir(root), reverse=True) if root else []:
                p = os.path.join(root, d, "分類")
                if not d.startswith("★") or not os.path.isdir(p):
                    continue
                for f in os.listdir(p):
                    fp = os.path.join(p, f)
                    if not f.startswith(".") and os.path.isdir(fp):
                        out.append((self._photo_key(f), fp))
        except Exception as e:
            print(f"[照片] 讀分類資料夾失敗：{e}")
        self._photo_idx = (now, out)
        return out

    def _photo_key(self, s):
        return re.sub(r"[\W_]", "", re.sub(r"《.*?》", "", self._norm_name(s)))

    def _photo_file(self, name):
        q = self._photo_key(name)
        if len(q) < 5:
            return ""
        hits = [fp for k, fp in self._photo_index() if q in k]
        for folder in hits:
            for dp, dns, fns in os.walk(folder):
                dns[:] = sorted(x for x in dns if not x.startswith("."))
                pics = [f for f in sorted(fns) if f.lower().endswith(IMAGE_EXT) and not f.startswith(".")]
                if pics:
                    return os.path.join(dp, pics[0])
        return ""

    def todo_photos(self, items):
        """待製作清單的照片：先用 Dropbox 分類資料夾，沒有再用試算表的圖。回 {貨號或品名: 縮圖}"""
        from PIL import Image, ImageOps
        out = {}
        for it in (items or [])[:12]:
            sku, name = (it.get("sku") or "").strip(), it.get("name") or ""
            key, jpg = sku or name, ""
            try:
                src = self._photo_file(name)
                if src:
                    jpg = os.path.join(THUMB_DIR, "todo_" + hashlib.md5(f"{src}|{os.path.getmtime(src)}".encode("utf-8")).hexdigest()[:16] + ".jpg")
                    if not os.path.exists(jpg):
                        with Image.open(src) as im:
                            im.draft("RGB", (960, 1280))          # JPEG 直接用小尺寸解碼，快很多
                            im = ImageOps.exif_transpose(im).convert("RGB")
                            im.thumbnail((480, 640))
                            im.save(jpg, "JPEG", quality=82)
            except Exception as e:
                print(f"[照片] {name[:20]}：{type(e).__name__}: {e}")
                jpg = ""
            if not jpg or not os.path.exists(jpg):
                jpg = next((p for p in (self._sheet_img_path(k) for k in (sku.upper(), self._norm_name(name)) if k) if os.path.exists(p)), "")
            out[key] = ""
            if jpg:
                with open(jpg, "rb") as f:
                    out[key] = "data:image/jpeg;base64," + base64.b64encode(f.read()).decode("ascii")
        return out

    def publish_default(self, hist_id):
        """定時公開的預設時間：上架日前一天 18:00；已經過了就用下一個 18:00；查不到上架日就留空給人選"""
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"at": "", "day": ""}
        sku, nm = (rec.get("sku") or "").strip().upper(), self._norm_name(rec.get("name"))
        day = ""
        # 官網排的上架日優先（延期的款在試算表會留在兩個分頁），官網清單沒有才看試算表
        for t in ((_load_json(TODO_CACHE, {}) or {}).get("data") or {}).get("tabs", []):
            if any((sku and (i.get("sku") or "").strip().upper() == sku) or self._norm_name(i.get("name")) == nm for i in t.get("items", [])):
                try:
                    day = dt.date(int(t["year"]), int(t["month"]), int(t["day"])).isoformat()
                except Exception:
                    pass
                break
        if not day:
            by = (_load_json(SHEET_CACHE, {}) or {}).get("items") or {}
            day = (by.get(sku) or by.get(nm) or {}).get("day", "")
        if not day:
            return {"at": "", "day": ""}
        return {**self._publish_time(day, dt.datetime.now()), "day": day}

    @staticmethod
    def _publish_time(day, now):
        at = dt.datetime.combine(dt.date.fromisoformat(day) - dt.timedelta(days=1), dt.time(PUBLISH_HOUR))
        late = at <= now + dt.timedelta(minutes=15)
        if late:
            at = dt.datetime.combine(now.date(), dt.time(PUBLISH_HOUR))
            if at <= now + dt.timedelta(minutes=15):
                at += dt.timedelta(days=1)
        return {"at": at.strftime("%Y-%m-%dT%H:%M"), "late": late}

    # ---------- 匯出自動偵測：成品資料夾一出現對應檔案就自動勾「已匯出」 ----------
    def _watch_exports(self):
        seen_size = {}
        while True:
            try:
                time.sleep(5)
                folder = self.settings.get("export_folder")
                if not folder or not os.path.isdir(folder):
                    continue
                latest = {}
                for h in self.history:
                    if h.get("ok") and not h.get("exported"):
                        k = h.get("name")
                        if k and (k not in latest or h.get("created", "") > latest[k].get("created", "")):
                            latest[k] = h
                for name, rec in latest.items():
                    f = self._find_export(name)
                    if not f:
                        continue
                    try:
                        created = dt.datetime.fromisoformat(rec.get("created")).timestamp()
                    except Exception:
                        created = 0
                    if os.path.getmtime(f) < created:
                        continue                      # 更早以前匯出的舊檔，不算
                    size = os.path.getsize(f)
                    if seen_size.get(f) != size:      # CapCut 還在寫檔：等到大小連續兩次一樣
                        seen_size[f] = size
                        continue
                    r = self.mark_exported(rec["id"], True)
                    if r.get("ok"):
                        print(f"[auto_exported] {name} ← {os.path.basename(f)}")
                        self._emit("auto_exported", {"id": rec["id"], "name": name, "file": f})
            except Exception:
                traceback.print_exc()

    # ---------- 錯誤自動回報到雲端（同事那邊出錯不用截圖） ----------
    _err_sent = {}

    def _report_error(self, context, err, trace=""):
        try:
            key = f"{context}|{str(err)[:80]}"
            now = time.time()
            if now - self._err_sent.get(key, 0) < 600:
                return
            self._err_sent[key] = now
            if not _auth_token():
                return
            try:
                with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                    tail = "\n".join(f.read().splitlines()[-80:])
            except Exception:
                tail = ""
            payload = {"version": VERSION, "computer": os.environ.get("COMPUTERNAME", ""), "user": os.environ.get("USERNAME", ""),
                       "context": context, "error": str(err)[:500], "trace": (trace or "")[-3000:], "log": tail[-6000:]}
            threading.Thread(target=lambda: self._cloud("errorReport", payload, timeout=20), daemon=True).start()
        except Exception:
            pass

    def _cloud_event(self, kind, name, extra=""):
        """產草稿／匯出／上傳 回報雲端（每日 LINE 摘要用），背景送、失敗不管"""
        if not _auth_token():
            return
        payload = {"kind": kind, "name": name, "by": os.environ.get("COMPUTERNAME", "") or os.environ.get("USERNAME", ""), "extra": extra}
        threading.Thread(target=lambda: self._safe_cloud("event", payload), daemon=True).start()

    def _safe_cloud(self, action, payload):
        try:
            self._cloud(action, payload, timeout=20)
        except Exception:
            pass

    def line_setup(self, token, secret):
        try:
            return self._cloud("lineSetup", {"lineToken": token or "", "lineSecret": secret or ""}, timeout=20)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def line_ping(self, send=False):
        try:
            return self._cloud("linePing", {"send": bool(send)}, timeout=30)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def line_summary_now(self):
        try:
            return self._cloud("lineSummaryNow", {}, timeout=60)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def error_list(self):
        try:
            return self._cloud("errorList", {}, timeout=20)
        except Exception as e:
            return {"ok": False, "error": str(e), "items": []}

    def error_dismiss(self, eid=""):
        """清除錯誤回報（全公司看到的那份）：給 id 清一筆，不給就全部清掉"""
        try:
            return self._cloud("errorDismiss", {"id": eid or ""}, timeout=20)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- 更新與錯誤回報 ----------
    def check_update(self):
        """到 GitHub Releases 看有沒有新版本"""
        import urllib.request
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/latest",
                                         headers={"User-Agent": "VVReels", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                j = json.loads(resp.read().decode("utf-8"))
            tag = (j.get("tag_name") or "").lstrip("v")
            asset = next((a for a in j.get("assets", []) if "-win-" in a.get("name", "") and a.get("name", "").endswith(".zip")), None)
            setup = next((a for a in j.get("assets", []) if a.get("name", "").endswith(".exe")), None)

            def ver(v):
                return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)
            newer = bool(tag) and ver(tag) > ver(VERSION)
            return {"ok": True, "current": VERSION, "latest": tag, "available": newer,
                    "zip": asset and asset.get("browser_download_url"), "setup": setup and setup.get("browser_download_url"),
                    "notes": (j.get("body") or "")[:600], "can_auto": bool(FROZEN and asset)}
        except Exception as e:
            return {"ok": False, "error": str(e), "current": VERSION}

    def do_update(self, zip_url):
        """下載新版 → 解壓到 _update → 交給 update.bat 在程式關閉後覆蓋並重開"""
        import urllib.request
        import zipfile
        import tempfile
        if not FROZEN:
            return {"ok": False, "error": "開發模式不支援自動更新"}
        if self._busy or self._uploads():
            return {"ok": False, "error": "還在上傳或製作草稿，做完再更新"}
        try:
            self._emit("update_progress", {"msg": "下載中…", "pct": 0})
            tmp = os.path.join(tempfile.gettempdir(), "vvreels_update.zip")
            req = urllib.request.Request(zip_url, headers={"User-Agent": "VVReels"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        self._emit("update_progress", {"msg": f"下載中 {done * 100 // total}%", "pct": done / total})
            upd = os.path.join(APP_DIR, "_update")
            import shutil
            shutil.rmtree(upd, ignore_errors=True)
            os.makedirs(upd, exist_ok=True)
            self._emit("update_progress", {"msg": "解壓縮…", "pct": 1})
            with zipfile.ZipFile(tmp) as z:
                z.extractall(upd)
            # 壓縮檔裡可能多一層資料夾
            inner = [d for d in os.listdir(upd) if os.path.isdir(os.path.join(upd, d))]
            src = os.path.join(upd, inner[0]) if len(inner) == 1 and not os.path.exists(os.path.join(upd, os.path.basename(sys.executable))) else upd
            exe = os.path.basename(sys.executable)
            bat = os.path.join(APP_DIR, "update.bat")
            # 批次檔用系統編碼寫（cmd 不吃 UTF-8），並等舊程式真的結束、覆蓋失敗會重試
            with open(bat, "w", encoding="mbcs", errors="replace") as f:
                f.write("@echo off\r\n")
                f.write(f'cd /d "{APP_DIR}"\r\n')
                f.write("set n=0\r\n")
                f.write(":wait\r\n")
                f.write("set /a n+=1\r\n")
                f.write(f'tasklist /FI "IMAGENAME eq {exe}" 2>nul | find /I "{exe}" >nul\r\n')
                f.write("if not errorlevel 1 ( if %n% LSS 60 ( timeout /t 1 /nobreak >nul & goto wait ) else ( taskkill /F /IM \"" + exe + "\" >nul 2>&1 & timeout /t 2 /nobreak >nul ) )\r\n")
                f.write(f'robocopy "{src}" "{APP_DIR}" /E /R:5 /W:2 /NFL /NDL /NJH /NJS /NP >nul\r\n')
                f.write(f'rmdir /S /Q "{upd}"\r\n')
                f.write(f'start "" "{os.path.join(APP_DIR, exe)}"\r\n')
                f.write('del "%~f0"\r\n')
            subprocess.Popen(["cmd", "/c", bat], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
            self._emit("update_progress", {"msg": "重新啟動中…", "pct": 1})
            threading.Timer(1.0, lambda: os._exit(0)).start()
            return {"ok": True}
        except Exception as e:
            traceback.print_exc()
            return {"ok": False, "error": str(e)}

    def error_report(self):
        """把最近的紀錄複製到剪貼簿，並回傳檔案位置"""
        try:
            with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()[-300:]
        except Exception:
            lines = ["(沒有紀錄檔)"]
        text = "\n".join([f"VV 實穿草稿產生器 {VERSION}  {os.environ.get('COMPUTERNAME', '')}  {dt.datetime.now().isoformat(timespec='seconds')}", ""] + lines)
        ok = False
        try:
            p = subprocess.Popen(["clip"], stdin=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            p.communicate(("\ufeff" + text).encode("utf-16le"))
            ok = p.returncode == 0
        except Exception:
            pass
        return {"ok": ok, "file": LOG_FILE, "lines": len(lines)}

    # ---------- 雲端（Cloud Function：YouTube 授權／AI 標題／商品頁嵌入） ----------
    def _cloud(self, action, payload=None, timeout=60):
        import urllib.request
        import urllib.error
        url = (self.settings.get("cloud_url") or "").strip()
        if not url:
            raise RuntimeError("尚未設定雲端網址")
        tk = _auth_token()
        if not tk:
            raise RuntimeError("尚未登入（設定頁）")
        body = json.dumps(dict(payload or {}, action=action), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "Authorization": "Bearer " + tk})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                j = json.loads(e.read().decode("utf-8"))
                raise RuntimeError(j.get("error") or f"HTTP {e.code}")
            except ValueError:
                raise RuntimeError(f"HTTP {e.code}")

    def auth_state(self):
        return {"logged_in": bool(_auth["refresh"]), "email": _auth["email"]}

    def auth_login(self, email, password):
        try:
            _auth_login((email or "").strip(), password or "")
            me = self._cloud("me", timeout=20)
            return {"ok": True, "user": me.get("user")}
        except Exception as e:
            _auth_logout()
            return {"ok": False, "error": str(e)}

    def auth_logout(self):
        _auth_logout()
        return {"ok": True}

    def cloud_ping(self):
        try:
            return dict(self._cloud("ping", timeout=20), ok=True)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------- 整場直播分析（切款功能第一步：文字稿＋縮圖） ----------
    def live_pick(self):
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False, file_types=("影片 (*.mp4;*.mov;*.mkv;*.ts)",))
        return {"ok": bool(r), "path": r[0] if r else ""}

    def live_analyze(self, path):
        """整場直播 → 每 20 分鐘一段送語音轉字（接回原時間）＋每 15 秒一張縮圖拼成大圖，存到資料夾 live/<檔名>/"""
        if not path or not os.path.isfile(path):
            return {"ok": False, "error": "找不到檔案"}
        out_dir = os.path.join(DATA_DIR, "live", os.path.splitext(os.path.basename(path))[0])
        os.makedirs(out_dir, exist_ok=True)

        def work():
            import base64
            pass
            try:
                dur = _probe_duration(path) or 0
                self._emit("live_progress", {"msg": f"長度 {dur/60:.0f} 分鐘，抽縮圖…", "pct": 0.02})
                # 縮圖：每 15 秒一張 → 8x8 拼圖（一張 = 16 分鐘）
                sheet = os.path.join(out_dir, "sheet_%03d.jpg")
                subprocess.run([vision._ffmpeg(), "-hide_banner", "-y", "-i", path, "-vf", "fps=1/15,scale=180:-2,tile=8x8", "-q:v", "4", sheet],
                               capture_output=True, timeout=3600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                # 文字稿：每 20 分鐘一段
                chunk = 20 * 60
                segs, words = [], []
                n = max(1, int(dur // chunk) + (1 if dur % chunk > 1 else 0))
                for i in range(n):
                    st = i * chunk
                    self._emit("live_progress", {"msg": f"語音轉字 {i+1}/{n}（{st//60:.0f}–{min(dur,(st+chunk))//60:.0f} 分）", "pct": 0.1 + 0.85 * i / n})
                    r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-ss", str(st), "-t", str(chunk), "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", "-f", "mp3", "-"],
                                       capture_output=True, timeout=1200, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if r.returncode != 0 or not r.stdout:
                        raise RuntimeError("抽不出音軌")
                    b64 = base64.b64encode(r.stdout).decode("ascii")
                    j = self._cloud("transcribe", {"audio": b64}, timeout=600)
                    if not j or not j.get("ok"):
                        raise RuntimeError((j or {}).get("error") or "雲端沒有回應")
                    for x in j.get("segments") or []:
                        segs.append({"start": round(x["start"] + st, 2), "end": round(x["end"] + st, 2), "text": x.get("text", "")})
                    for w in j.get("words") or []:
                        words.append({"w": w.get("w", ""), "s": round(float(w.get("s", 0)) + st, 2), "e": round(float(w.get("e", 0)) + st, 2)})
                    _save_json(os.path.join(out_dir, "transcript.json"), {"path": path, "duration": dur, "segments": segs, "words": words, "done_chunks": i + 1, "chunks": n})
                self._emit("live_progress", {"msg": f"完成：{len(segs)} 句、縮圖已存。資料夾：{out_dir}", "pct": 1.0, "done": True, "dir": out_dir})
            except Exception as e:
                self._emit("live_progress", {"msg": f"失敗：{e}", "pct": 1.0, "done": True, "error": str(e)})
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "dir": out_dir}

    # ---------- 整場直播切款 ----------
    @staticmethod
    def _live_lines(segs, t0, t1):
        """逐字稿 → 「分:秒 文字」的行（相鄰短句併成一行，給 AI 讀）"""
        lines, cur = [], None
        for sg in segs:
            if sg["start"] < t0 or sg["start"] >= t1:
                continue
            t = (sg.get("text") or "").strip()
            if not t:
                continue
            if cur and len(cur[1]) < 60 and sg["start"] - cur[2] < 3:
                cur[1] += " " + t
                cur[2] = sg["end"]
            else:
                if cur:
                    lines.append(cur)
                cur = [sg["start"], t, sg["end"]]
        if cur:
            lines.append(cur)
        return "\n".join(f"{int(a // 60)}:{int(a % 60):02d} {t}" for a, t, b in lines)

    def live_split(self, out_dir):
        """分析好的直播 → 每 25 分鐘一段交給 AI 對新品名單切款 → 合併 → segments.json"""
        tx_path = os.path.join(out_dir, "transcript.json")
        if not os.path.isfile(tx_path):
            return {"ok": False, "error": "找不到逐字稿，請先分析整場直播"}

        def work():
            try:
                tx = json.load(open(tx_path, encoding="utf-8"))
                segs = tx.get("segments") or []
                dur = float(tx.get("duration") or (segs[-1]["end"] if segs else 0))
                self._emit("live_progress", {"msg": "抓新品名單…", "pct": 0.02})
                pr = self._cloud("recentProducts", {"days": 21}, timeout=60)
                styles = (pr or {}).get("styles") or []
                names = [x["name"] for x in styles]
                if not names:
                    raise RuntimeError("後台抓不到最近上架的款式")
                win, step = 25 * 60, 22 * 60
                starts = list(range(0, max(1, int(dur)), step))
                raw = []
                prev = ""
                for i, t0 in enumerate(starts):
                    t1 = min(dur, t0 + win)
                    if t1 - t0 < 60 and i > 0:
                        break
                    self._emit("live_progress", {"msg": f"AI 切款 {i+1}/{len(starts)}（{t0//60:.0f}–{t1//60:.0f} 分）", "pct": 0.05 + 0.85 * i / len(starts)})
                    lines = self._live_lines(segs, t0, t1)
                    if not lines.strip():
                        continue
                    r = self._cloud("liveSplit", {"lines": lines, "products": names, "prev": prev}, timeout=300)
                    if not r or not r.get("ok"):
                        raise RuntimeError((r or {}).get("error") or "雲端沒有回應")
                    got = [x for x in (r.get("segments") or []) if x.get("end", 0) > x.get("start", 0)]
                    raw.append((t0, t1, got))
                    last = [x for x in got if x.get("product") not in ("閒聊", "")]
                    prev = f"{last[-1]['product']}（{last[-1].get('note','')}）" if last else ""
                merged = self._live_merge(raw, segs, names)
                _save_json(os.path.join(out_dir, "segments.json"), {"path": tx.get("path"), "duration": dur, "styles": styles, "segments": merged, "raw": raw})
                self._emit("live_progress", {"msg": f"切出 {len(merged)} 段", "pct": 1.0, "done": True, "split": True, "dir": out_dir})
            except Exception as e:
                self._emit("live_progress", {"msg": f"切款失敗：{e}", "pct": 1.0, "done": True, "error": str(e)})
        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    @staticmethod
    def _live_merge(raw, segs, names):
        """各視窗的結果接起來：重疊區以後一個視窗為準；同款相鄰合併；太短的併進鄰近同款或丟掉；邊界對齊到句子"""
        out = []
        for i, (t0, t1, got) in enumerate(raw):
            cut_from = raw[i + 1][0] if i + 1 < len(raw) else None
            for x in sorted(got, key=lambda z: z["start"]):
                a, b = float(x["start"]), float(x["end"])
                if cut_from is not None:
                    if a >= cut_from:
                        continue
                    b = min(b, cut_from)
                if out and a < out[-1]["end"]:
                    a = out[-1]["end"]
                if b - a < 1:
                    continue
                out.append({"product": x.get("product") or "其他", "start": a, "end": b, "colors": x.get("colors") or [], "note": x.get("note") or ""})
        # 同款相鄰（中間只隔閒聊 ≤ 90 秒）合併
        def is_chat(z):
            return z["product"] in ("閒聊", "")
        merged = []
        for z in out:
            if merged and merged[-1]["product"] == z["product"] and z["start"] - merged[-1]["end"] <= 1:
                merged[-1]["end"] = z["end"]
                merged[-1]["colors"] = list(dict.fromkeys(merged[-1]["colors"] + z["colors"]))
                continue
            if len(merged) >= 2 and is_chat(merged[-1]) and merged[-2]["product"] == z["product"] and (merged[-1]["end"] - merged[-1]["start"]) <= 90 and not is_chat(z):
                merged.pop()
                merged[-1]["end"] = z["end"]
                merged[-1]["colors"] = list(dict.fromkeys(merged[-1]["colors"] + z["colors"]))
                continue
            merged.append(dict(z))
        # 去掉閒聊；太短（< 40 秒）的丟掉
        items = [z for z in merged if not is_chat(z) and z["end"] - z["start"] >= 40]
        # 邊界對齊到句子：開頭對到第一句的開始、結尾對到最後一句的結束
        for z in items:
            inside = [sg for sg in segs if sg["end"] > z["start"] - 2 and sg["start"] < z["end"] + 2]
            if inside:
                z["start"] = round(max(0.0, min(sg["start"] for sg in inside if sg["end"] > z["start"] - 2)), 2)
                z["end"] = round(max(sg["end"] for sg in inside if sg["start"] < z["end"] + 2), 2)
            z["known"] = z["product"] in names
            z["dur"] = round(z["end"] - z["start"], 1)
        # 同一款出現第幾次
        seen = {}
        for z in items:
            seen[z["product"]] = seen.get(z["product"], 0) + 1
            z["nth"] = seen[z["product"]]
        for z in items:
            z["times"] = seen[z["product"]]
        return items

    def live_segments(self, out_dir):
        """切款結果（含縮圖）給介面"""
        p = os.path.join(out_dir, "segments.json")
        if not os.path.isfile(p):
            return {"ok": False, "error": "還沒切款"}
        d = json.load(open(p, encoding="utf-8"))
        path = d.get("path") or ""
        for i, z in enumerate(d.get("segments") or []):
            try:
                key = hashlib.md5(f"live|{path}|{z['start']}".encode("utf-8")).hexdigest()
                z["thumb"] = _thumb(path, float(z["start"]) + 5.0, "live_" + key) if os.path.exists(path) else ""
            except Exception:
                z["thumb"] = ""
            z["idx"] = i
        d["missing"] = not os.path.exists(path)
        return {"ok": True, **d}

    def live_make(self, out_dir, items, talk_options):
        """把勾選的段落各做成一支講解草稿。items: [{idx, name}]"""
        p = os.path.join(out_dir, "segments.json")
        tx_path = os.path.join(out_dir, "transcript.json")
        if not (os.path.isfile(p) and os.path.isfile(tx_path)):
            return {"ok": False, "error": "找不到切款資料"}
        d = json.load(open(p, encoding="utf-8"))
        tx = json.load(open(tx_path, encoding="utf-8"))
        path = d.get("path") or ""
        if not os.path.exists(path):
            return {"ok": False, "error": "找不到直播檔，請確認檔案還在原位置"}
        segs_all = d.get("segments") or []
        jobs = []
        for it in items or []:
            try:
                z = segs_all[int(it.get("idx"))]
            except Exception:
                continue
            a, b = float(z["start"]), float(z["end"])
            name = (it.get("name") or z.get("product") or "未命名").strip()
            nth = f" -{z['nth']}" if z.get("times", 1) > 1 else ""
            sub = {"segments": [x for x in tx.get("segments") or [] if x["end"] > a - 1 and x["start"] < b + 1],
                   "words": [w for w in tx.get("words") or [] if a - 1 <= w["s"] <= b + 1]}
            jobs.append({"name": name + nth, "mode": "talk", "clips": [{"path": path, "name": os.path.basename(path), "model": "", "multi": True, "range": [a, b]}],
                         "options": dict(talk_options or {}), "transcript": sub, "extras": []})
        if not jobs:
            return {"ok": False, "error": "沒有勾選任何段落"}
        for j in jobs:
            j["options"].setdefault("modelcard", False)
        return self.generate(jobs)

    def cloud_set_openai(self, key):
        """設定頁：語音轉字（OpenAI）金鑰存到雲端（只有管理者；本機不留）"""
        try:
            self._cloud("ytSetup", {"openaiKey": (key or "").strip()})
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def cloud_setup(self, client_id="", client_secret="", anthropic_key=None, todo_url=None):
        try:
            payload = {"clientId": client_id or "", "clientSecret": client_secret or ""}
            if anthropic_key is not None:
                payload["anthropicKey"] = anthropic_key
            if todo_url is not None:
                payload["todoUrl"] = todo_url
            r = self._cloud("ytSetup", payload)
            return {"ok": True, "authUrl": r.get("authUrl")}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_url(self, url):
        import webbrowser
        webbrowser.open(url)
        return True

    def yt_titles(self, hist_id, extra="", avoid=None):
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        models = sorted({(s.get("model") or "") for s in rec.get("segments", []) if s.get("model")})
        try:
            r = self._cloud("aiTitle", {"name": rec.get("name", ""), "category": rec.get("category", ""), "features": rec.get("features", []),
                                        "colors": rec.get("colors", []), "models": "、".join(models), "extra": extra, "n": 3,
                                        "avoid": [a.split("｜")[0] for a in (avoid or [])][-12:]})
            return {"ok": True, "titles": r.get("titles", []), "ai_error": r.get("ai_error") or ""}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def product_lookup(self, q):
        """製作頁查找商品：Shopline 優先（商品描述裡有模特著用尺碼），排程表快取當備援"""
        q = (q or "").strip()
        if len(q) < 2:
            return {"ok": True, "items": []}
        ql = q.lower().replace(" ", "")
        out, hints, err = [], [], ""
        # ---- Shopline ----
        if _auth_token():
            try:
                r = self._cloud("findProducts", {"name": q}, timeout=20)
                groups = {}
                for it in r.get("items", []):
                    title = it.get("title", "")
                    base, color = title, ""
                    if "-" in title:
                        base, color = title.rsplit("-", 1)
                        base, color = base.strip(), color.strip()
                    g_ = groups.setdefault(base, {"source": "shopline", "name": base, "sku": "", "colors": [], "features": [],
                                                  "category": "", "models": [], "specs": [], "product_ids": [], "statuses": []})
                    if color and color not in g_["colors"]:
                        g_["colors"].append(color)
                    g_["product_ids"].append(it.get("id"))
                    g_["statuses"].append(it.get("status"))
                    for sz in it.get("sizes") or []:
                        if sz not in g_["specs"]:
                            g_["specs"].append(sz)
                    if not g_["models"] and it.get("models"):
                        g_["models"] = [dict(m) for m in it["models"]]
                    if not g_["sku"] and it.get("sku"):
                        # 26AU0406-050-F（顏色-尺碼）→ 26AU0406
                        g_["sku"] = re.sub(r"^([A-Z0-9]{6,10})(?:[-_ ].*)?$", r"\1", it["sku"].strip().upper())
                for g_ in groups.values():
                    if len(g_["specs"]) == 1:
                        for m in g_["models"]:
                            if not m.get("size"):
                                m["size"] = g_["specs"][0]
                    out.append(g_)
            except Exception as e:
                err = str(e)
        else:
            hints.append("Shopline：設定頁還沒登入")
        # ---- 排程表（快取）：補 Shopline 沒有的款，或補模特尺碼 ----
        try:
            cache = _load_json(TODO_CACHE, None) or {}
            for t in (cache.get("data") or {}).get("tabs", []):
                for it in t.get("items", []):
                    hay = (it.get("name", "") + it.get("sku", "")).lower().replace(" ", "")
                    if ql not in hay:
                        continue
                    models = [dict(m) for m in it.get("models", [])]
                    specs = [x for x in it.get("specs", []) if x]
                    if len(specs) == 1:
                        for m in models:
                            if not m.get("size"):
                                m["size"] = specs[0]
                    hit = next((x for x in out if x["name"] == it.get("name")), None)
                    if hit:
                        hit["tab"] = t.get("tab")
                        if not hit.get("sku"):
                            hit["sku"] = it.get("sku", "")
                        if not hit.get("features"):
                            hit["features"] = it.get("features", [])
                        if not hit.get("category"):
                            hit["category"] = it.get("category", "")
                        if not any(m.get("size") for m in hit.get("models", [])) and models:
                            hit["models"] = models
                        continue
                    out.append({"source": "sheet", "tab": t.get("tab"), "name": it.get("name"), "sku": it.get("sku", ""),
                                "colors": it.get("colors", []), "features": it.get("features", []), "specs": specs,
                                "category": it.get("category", ""), "models": models})
            if not cache.get("data") and not (self.settings.get("todo_url") or "").strip():
                hints.append("排程表：設定頁還沒填待製作清單網址")
        except Exception:
            traceback.print_exc()
        if hints and not err:
            err = "；".join(hints)
        return {"ok": True, "items": out[:20], "error": err}

    # ---------- 批次製作 ----------
    _FW = str.maketrans('\\/:*?"<>|', '＼／：＊？＂＜＞｜')

    @staticmethod
    def _norm_name(s):
        import unicodedata
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).lower()

    def make_folders(self, parent, names):
        """待製作頁：把勾選的商品名稱一個一個建成資料夾（Windows 不能用的符號換全形）"""
        made, existed, failed = [], [], []
        for n in names or []:
            safe = (n or "").strip().translate(self._FW).rstrip(". ").strip()
            if not safe:
                continue
            fp = os.path.join(parent, safe)
            try:
                if os.path.isdir(fp):
                    existed.append(safe)
                else:
                    os.makedirs(fp)
                    made.append(safe)
            except Exception as e:
                failed.append(f"{safe}：{e}")
        return {"ok": True, "made": made, "existed": existed, "failed": failed}

    def _match_product(self, folder_name):
        """資料夾名 → 商品（排程表快取精確比對 → 包含比對 → Shopline）"""
        q = self._norm_name(folder_name)
        if not q:
            return None
        cache = _load_json(TODO_CACHE, None) or {}
        items = [it for t in (cache.get("data") or {}).get("tabs", []) for it in t.get("items", [])]

        def pack(it, source):
            models = [dict(m) for m in it.get("models", [])]
            specs = [x for x in it.get("specs", []) if x]
            if len(specs) == 1:
                for m in models:
                    if not m.get("size"):
                        m["size"] = specs[0]
            return {"source": source, "name": it.get("name", ""), "sku": it.get("sku", ""), "colors": it.get("colors", []),
                    "features": it.get("features", []), "category": it.get("category", ""), "specs": specs, "models": models}
        for it in items:
            if self._norm_name(it.get("name")) == q or (it.get("sku") and self._norm_name(it["sku"]) == q):
                return pack(it, "sheet")
        hits = [it for it in items if q in self._norm_name(it.get("name")) or self._norm_name(it.get("name")) in q]
        if len(hits) == 1:
            return pack(hits[0], "sheet~")
        try:
            r = self.product_lookup(folder_name)
            for it in r.get("items", []):
                if self._norm_name(it.get("name")) == q:
                    return dict(it, source="shopline")
            if len(r.get("items", [])) == 1:
                return dict(r["items"][0], source="shopline~")
        except Exception:
            traceback.print_exc()
        return None

    def _period_bg_pool(self, parent):
        """當期底圖池：找到 官網部門\\<檔期>，用裡面的「形象擺拍」（沒有就「空景」），依用過次數排序"""
        root = self._bg_root()
        period = ""
        if root:
            p = os.path.normpath(parent)
            rootn = os.path.normcase(os.path.normpath(root))
            while True:
                up = os.path.dirname(p)
                if not up or up == p:
                    break
                if os.path.normcase(up) == rootn:
                    period = p
                    break
                p = up
            if not period:
                try:
                    for d in sorted(os.listdir(root), reverse=True):
                        if os.path.isdir(os.path.join(root, d, "形象擺拍")) or os.path.isdir(os.path.join(root, d, BG_SUBDIR)):
                            period = os.path.join(root, d)
                            break
                except Exception:
                    pass
        if not period:
            return [], ""
        idx = self._bg_index()
        pool = []
        for sub in ("形象擺拍", BG_SUBDIR):
            folder = os.path.join(period, sub)
            if not os.path.isdir(folder):
                continue
            for dp, dns, fns in os.walk(folder):
                if dp[len(folder):].count(os.sep) >= 2:
                    dns[:] = []
                for f in sorted(fns):
                    if f.lower().endswith(IMAGE_EXT) and not f.startswith("."):
                        fp = os.path.join(dp, f)
                        pool.append({"path": fp, "name": os.path.splitext(f)[0], "group": f"{os.path.basename(period)}/{sub}",
                                     "uses": len(idx.get(self._bg_key(fp), {}).get("uses", []))})
            if pool:
                break
        pool.sort(key=lambda i: i["uses"])
        return pool, period

    def scan_batch(self, parent):
        """製作頁匯入大資料夾：每個子資料夾一個商品（子資料夾再一層也收），配對商品、附當期底圖池"""
        if not parent or not os.path.isdir(parent):
            return {"ok": False, "error": "資料夾不存在"}
        items = []
        try:
            subs = sorted(os.listdir(parent))
        except Exception as e:
            return {"ok": False, "error": str(e)}
        for i, d in enumerate(subs):
            fp = os.path.join(parent, d)
            if not os.path.isdir(fp) or d.startswith(".") or d.startswith("_"):
                continue
            vids = []
            for dp, dns, fns in os.walk(fp):
                if dp[len(fp):].count(os.sep) >= 1:
                    dns[:] = []
                vids += [os.path.join(dp, f) for f in sorted(fns) if f.lower().endswith(VIDEO_EXT) and not f.startswith(".")]
            if not vids:
                continue
            self._emit("analyzing", {"i": i, "n": len(subs), "name": f"配對 {d}"})
            items.append({"folder": fp, "folder_name": d, "videos": vids, "match": self._match_product(d)})
        self._emit("analyzing", {"i": 0, "n": 0, "name": ""})
        pool, period = self._period_bg_pool(parent)
        return {"ok": True, "items": items, "bg_pool": pool, "period": period}

    def _warm_todo(self):
        """開啟時在背景先抓排程表，之後查找才不會等"""
        try:
            if (_auth_token() or self.settings.get("todo_url") or ""):
                self.todo_list()
        except Exception:
            pass

    def find_products(self, name):
        try:
            r = self._cloud("findProducts", {"name": name})
            return {"ok": True, "items": r.get("items", [])}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def find_products_rec(self, hist_id):
        """完成頁上傳框用：主商品＋每件搭配商品各自的同名各色（分組）"""
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        groups = []
        for it in [{"name": rec.get("name", ""), "main": True}] + [{"name": e.get("name", ""), "main": False} for e in (rec.get("extras") or [])]:
            q = self.find_products(it["name"])
            if not q.get("ok"):
                return q
            groups.append({"name": it["name"], "main": it["main"], "items": q.get("items", [])})
        return {"ok": True, "groups": groups}

    def publish(self, hist_id, title, product_ids, options=None):
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        path = rec.get("export_file") or self._find_export(rec["name"])
        if not path or not os.path.exists(path):
            return {"ok": False, "error": "成品資料夾裡沒有這支影片，請先勾「已匯出」"}
        with self._pub_lock:
            if any(j["id"] == hist_id for j in self._pub_jobs):
                return {"ok": False, "error": "這支已經在上傳或排隊中"}
            self._pub_jobs.append({"id": hist_id, "rec": rec, "path": path, "title": title,
                                   "ids": list(product_ids or []), "options": options or {}, "pct": 0, "msg": "排隊中"})
            start = len(self._pub_jobs) == 1
        if start:
            threading.Thread(target=self._publish_worker, daemon=True).start()
        return {"ok": True, "queued": not start}

    # ---------- 上傳其他影片（直播精華等不是這個程式做的影片） ----------
    def ext_list(self):
        return self.ext[-60:][::-1]

    def ext_pick(self):
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False, file_types=("影片 (*.mp4;*.mov;*.m4v)",))
        if not r:
            return {"ok": False, "cancel": True}
        self._ext_picked.add(os.path.normcase(os.path.abspath(r[0])))
        return {"ok": True, "path": r[0], "name": os.path.splitext(os.path.basename(r[0]))[0], "mb": round(os.path.getsize(r[0]) / 1e6)}

    def ext_upload(self, job):
        """介面用：只收剛剛用選檔視窗選的檔案"""
        path = os.path.normcase(os.path.abspath((job or {}).get("path") or ""))
        if path not in self._ext_picked:
            return {"ok": False, "error": "請先按「選影片」"}
        return self._ext_add(job)

    def _ext_add(self, job):
        """檢查後排進同一條上傳佇列。沒寫公開方式一律私人，不會不小心公開"""
        path, title = str(job.get("path") or ""), str(job.get("title") or "").strip()
        privacy, at = str(job.get("privacy") or "private"), str(job.get("publish_at") or "").strip()
        if not path.lower().endswith((".mp4", ".mov", ".m4v")) or not os.path.isfile(path):
            return {"ok": False, "error": "找不到影片檔"}
        if not title:
            return {"ok": False, "error": "請填 YouTube 標題"}
        if len(title) > 100:
            return {"ok": False, "error": f"標題 {len(title)} 個字，YouTube 最多 100 個字"}
        if "<" in title or ">" in title:
            return {"ok": False, "error": "標題不能有 < 或 >"}
        if privacy not in ("public", "private", "unlisted"):
            return {"ok": False, "error": "公開方式不對"}
        if at:
            try:
                if dt.datetime.fromisoformat(_to_rfc3339(at).replace("Z", "+00:00")) <= dt.datetime.now(dt.timezone.utc):
                    return {"ok": False, "error": "定時公開的時間已經過了"}
            except ValueError:
                return {"ok": False, "error": "定時公開的時間格式不對"}
        with self._pub_lock:
            if any(os.path.normcase(j["path"]) == os.path.normcase(path) for j in self._pub_jobs):
                return {"ok": False, "error": "這支已經在上傳或排隊中"}
            import uuid
            rec = {"id": "x" + uuid.uuid4().hex[:10], "external": True, "name": str(job.get("name") or title), "sku": str(job.get("sku") or ""),
                   "title": title, "description": str(job.get("description") or ""), "file": path, "state": "uploading", "error": "",
                   "created": dt.datetime.now().isoformat(timespec="seconds"), "privacy": "private" if at else privacy, "publish_at": at}
            self.ext.append(rec)
            _save_json(EXT_FILE, self.ext)
            self._pub_jobs.append({"id": rec["id"], "rec": rec, "path": path, "title": title, "ids": [],
                                   "options": {"privacy": privacy, "publish_at": at}, "pct": 0, "msg": "排隊中"})
            start = len(self._pub_jobs) == 1
        if start:
            threading.Thread(target=self._publish_worker, daemon=True).start()
        return {"ok": True, "queued": not start, "id": rec["id"]}

    def _queue_scan(self):
        """看一次 upload_queue：每個 .json 是一支影片；先改名再處理，同一份不會傳兩次"""
        os.makedirs(QUEUE_DIR, exist_ok=True)
        for n in sorted(os.listdir(QUEUE_DIR)):
            if not n.lower().endswith(".json"):
                continue
            src = os.path.join(QUEUE_DIR, n)
            taken = src + ".taken"
            os.replace(src, taken)
            try:
                with open(taken, encoding="utf-8-sig") as f:
                    job = json.load(f)
                r = self._ext_add(job) if isinstance(job, dict) else {"ok": False, "error": "格式不對"}
            except Exception as e:
                r = {"ok": False, "error": str(e)}
            _save_json(src + ".result", r)
            print(f"[upload_queue] {n} {json.dumps(r, ensure_ascii=False)}")

    def _queue_watch(self):
        while True:
            try:
                if _auth["refresh"]:
                    self._queue_scan()
            except Exception:
                traceback.print_exc()
            time.sleep(5)

    def _uploads(self):
        with self._pub_lock:
            return [{"id": j["id"], "name": j["rec"].get("name", ""), "pct": j.get("pct") or 0, "msg": j.get("msg") or ""} for j in self._pub_jobs]

    def _uploading(self, hist_id):
        with self._pub_lock:
            return any(j["id"] == hist_id for j in self._pub_jobs)

    def yt_set_status(self, hist_id, privacy="public", publish_at=""):
        """改單支的公開狀態（立即公開／私人／定時公開）"""
        rec = next((h for h in self.history + self.ext if h.get("id") == hist_id), None)
        if not rec or not rec.get("youtube_id"):
            return {"ok": False, "error": "這支還沒上傳 YouTube"}
        try:
            r = self._cloud("ytStatus", {"videoId": rec["youtube_id"], "privacy": privacy,
                                         "publishAt": _to_rfc3339(publish_at) if publish_at else ""}, timeout=30)
            if r.get("ok"):
                rec["privacy"] = "private" if publish_at else privacy
                rec["publish_at"] = publish_at or ""
                self._save_rec(rec)
            return {**r, "record": rec}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def unpublish(self, hist_id):
        """撤下：從商品頁移除嵌入的影片，並刪除 YouTube 影片；成功後這筆紀錄回到「已匯出、未上傳」"""
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec or not rec.get("youtube_id"):
            return {"ok": False, "error": "這筆沒有上傳紀錄"}
        if self._uploading(hist_id):
            return {"ok": False, "error": "這支還在處理中，等它做完再撤下"}
        vid = rec["youtube_id"]
        msgs = []
        try:
            if rec.get("embedded"):
                r = self._cloud("removeVideo", {"productIds": rec["embedded"], "videoId": vid, "by": os.environ.get("COMPUTERNAME", "")})
                bad = [x for x in r.get("results", []) if not x.get("ok")]
                if bad:
                    return {"ok": False, "error": "商品頁移除失敗：" + "；".join(f"{x.get('title') or x.get('id')}：{x.get('error')}" for x in bad)}
                msgs.append(f"已從 {len(rec['embedded'])} 個商品頁移除")
            d = self._cloud("ytDelete", {"videoId": vid})
            if not d.get("ok"):
                rec["embedded"] = []
                _save_json(HISTORY_FILE, self.history)
                return {"ok": False, "error": (d.get("error") or "YouTube 刪除失敗"), "need_auth": bool(d.get("needAuth")), "partial": "；".join(msgs)}
            msgs.append("YouTube 影片已刪除")
        except Exception as e:
            return {"ok": False, "error": str(e)}
        for k in ("youtube_id", "youtube_url", "youtube_title", "embedded"):
            rec.pop(k, None)
        _save_json(HISTORY_FILE, self.history)
        self._status_set_rec(rec, {"youtube": "", "embedded": []})
        return {"ok": True, "msg": "；".join(msgs)}

    def _product_groups(self, rec):
        """[{name, sku, ids:[exact 商品 id…]}]：主商品在前，搭配商品在後（各自用品名去後台找同名各色）"""
        out = []
        for i, it in enumerate([{"name": rec.get("name", ""), "sku": rec.get("sku", "")}] + list(rec.get("extras") or [])):
            ids = []
            try:
                fp = self.find_products(it.get("name", ""))
                ids = [x["id"] for x in fp.get("items", []) if x.get("exact")]
            except Exception:
                pass
            out.append({"name": it.get("name", ""), "sku": it.get("sku", ""), "ids": ids})
        return out

    def _yt_description(self, rec, product_ids):
        """YouTube 說明欄固定格式：品名、商品頁連結（帶 UTM）、品牌一句、官網、標籤；有搭配商品時每件各一行連結"""
        sku = (rec.get("sku") or "").strip()
        utm = f"?utm_source=youtube&utm_medium=shorts&utm_campaign={sku or 'reels'}"
        chosen = [str(x) for x in (product_ids or [])]
        names = [rec.get("name", "")] + [e.get("name", "") for e in (rec.get("extras") or []) if e.get("name")]
        link_lines = []
        if rec.get("extras"):
            for grp in self._product_groups(rec):
                pid = next((i for i in grp["ids"] if str(i) in chosen), (grp["ids"] or [None])[0])
                link = f"https://www.vvdouble.com/products/{pid}" if pid else "https://www.vvdouble.com"
                link_lines.append(f"{grp['name']} → {link}{utm}")
        else:
            pid = (product_ids or [None])[0]
            link = f"https://www.vvdouble.com/products/{pid}" if pid else "https://www.vvdouble.com"
            link_lines.append(f"商品頁 → {link}{utm}")
        lines = ["＋".join(names) if len(names) > 1 else names[0], ""] + link_lines + ["",
                 "VV DOUBLE｜大尺碼不是特例，而是我的日常",
                 "SM–5L6L 全尺碼實穿，棉花糖女孩的日常衣櫃。",
                 "官網 https://www.vvdouble.com", "",
                 "#VVDOUBLE #大尺碼不是特例 #肉肉女孩"]
        return "\n".join(lines)[:4900]

    def _publish_worker(self):
        """一支一支傳，傳完接下一支；失敗的不影響後面"""
        while True:
            with self._pub_lock:
                if not self._pub_jobs:
                    return
                j = self._pub_jobs[0]
            try:
                ok = self._publish_one(j["rec"], j["path"], j["title"], j["ids"], j["options"], job=j)
                if j["rec"].get("external"):
                    j["rec"].update(state="done" if ok else "failed", error="" if ok else (j.get("error") or "上傳失敗"))
                    _save_json(EXT_FILE, self.ext)
            except Exception:
                traceback.print_exc()
            with self._pub_lock:
                self._pub_jobs.pop(0)
                if not self._pub_jobs:
                    return

    def _save_rec(self, rec):
        if rec.get("external"):
            _save_json(EXT_FILE, self.ext)
        else:
            _save_json(HISTORY_FILE, self.history)

    def _publish_one(self, rec, path, title, product_ids, options, job=None):
        """上傳 YouTube（可選 公開／私人／定時公開）＋放到商品頁；回傳成功與否，事件照舊發 pub_progress／pub_done"""
        import urllib.request
        import urllib.error
        hid = rec["id"]
        def emit(step, msg, pct=None):
            if job is not None:
                job["msg"] = msg
                if pct is not None:
                    job["pct"] = pct
            self._emit("pub_progress", {"id": hid, "step": step, "msg": msg, "pct": pct})
        try:
            if not rec.get("youtube_id"):
                emit("auth", "取得 YouTube 授權…")
                tk = self._cloud("ytAccessToken")["access_token"]
                size = os.path.getsize(path)
                meta = {
                    "snippet": {
                        "title": (title or rec["name"])[:100],
                        "description": rec["description"][:4900] if rec.get("external") else self._yt_description(rec, product_ids),
                        "categoryId": "22",
                        "defaultLanguage": "zh-Hant",
                    },
                    "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
                }
                publish_at = (options.get("publish_at") or "").strip()
                privacy = (options.get("privacy") or "public").strip()
                if publish_at:
                    # 定時公開：先設私人，YouTube 到時間自動切公開（要 RFC3339，介面給的是台灣時間）
                    meta["status"]["privacyStatus"] = "private"
                    meta["status"]["publishAt"] = _to_rfc3339(publish_at)
                elif privacy in ("private", "unlisted"):
                    meta["status"]["privacyStatus"] = privacy
                rec["privacy"] = meta["status"]["privacyStatus"]
                rec["publish_at"] = publish_at
                emit("upload", "開始上傳 YouTube…", 0)
                req = urllib.request.Request(
                    "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status&notifySubscribers=false",
                    data=json.dumps(meta, ensure_ascii=False).encode("utf-8"), method="POST",
                    headers={"Authorization": "Bearer " + tk, "Content-Type": "application/json; charset=UTF-8",
                             "X-Upload-Content-Type": "video/*", "X-Upload-Content-Length": str(size)})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    session = resp.headers.get("Location")
                if not session:
                    raise RuntimeError("YouTube 沒有回傳上傳位址")
                chunk = 8 * 1024 * 1024
                sent = 0
                video = None
                with open(path, "rb") as f:
                    while sent < size:
                        data = f.read(chunk)
                        end = sent + len(data) - 1
                        r2 = urllib.request.Request(session, data=data, method="PUT",
                                                    headers={"Authorization": "Bearer " + tk, "Content-Type": "video/*",
                                                             "Content-Length": str(len(data)),
                                                             "Content-Range": f"bytes {sent}-{end}/{size}"})
                        try:
                            with urllib.request.urlopen(r2, timeout=300) as resp:
                                body = resp.read().decode("utf-8", "ignore")
                                if resp.status in (200, 201):
                                    video = json.loads(body)
                        except urllib.error.HTTPError as e:
                            if e.code == 308:
                                pass
                            else:
                                raise RuntimeError(f"上傳失敗 HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:200]}")
                        sent = end + 1
                        emit("upload", f"上傳中 {sent * 100 // size}%", sent / size)
                if not video or not video.get("id"):
                    raise RuntimeError("上傳完成但沒有拿到影片 ID")
                rec["youtube_id"] = video["id"]
                rec["youtube_title"] = meta["snippet"]["title"]
                rec["youtube_url"] = "https://youtu.be/" + video["id"]
                self._save_rec(rec)
                try:
                    self._cloud("ytLog", {"videoId": video["id"], "title": meta["snippet"]["title"], "product": rec["name"],
                                          "sku": rec.get("sku", ""), "by": os.environ.get("COMPUTERNAME", "")})
                except Exception:
                    pass
                emit("upload", "YouTube 上傳完成", 1)
            vid = rec["youtube_id"]
            results = []
            if product_ids:
                emit("embed", f"放到 {len(product_ids)} 個商品頁…")
                r = self._cloud("embedVideo", {"productIds": product_ids, "videoId": vid,
                                               "title": rec.get("youtube_title") or title, "by": os.environ.get("COMPUTERNAME", "")}, timeout=110)
                results = r.get("results", [])
                rec["embedded"] = sorted(set((rec.get("embedded") or []) + [x["id"] for x in results if x.get("ok")]))
                self._save_rec(rec)
            if not rec.get("external"):
                self._status_set_rec(rec, {"youtube": rec["youtube_url"], "embedded": rec.get("embedded", [])})
            self._emit("pub_done", {"id": hid, "ok": True, "youtube_url": rec["youtube_url"], "results": results, "record": rec})
            self._cloud_event("upload", rec.get("name", ""), rec.get("youtube_url", ""))
            return True
        except Exception as e:
            traceback.print_exc()
            if job is not None:
                job["error"] = str(e)
            self._emit("pub_done", {"id": hid, "ok": False, "error": str(e), "record": rec})
            self._report_error(f"上傳：{rec.get('name', '')}", e, traceback.format_exc())
            return False


    # ---------- 底圖庫（官網部門\<拍攝日期>\空景 自動收集） ----------
    def _bg_root(self):
        r = (self.settings.get("bg_root") or "").strip()
        if r and os.path.isdir(r):
            return r
        mf = self.settings.get("music_folder") or ""
        parent = os.path.dirname(mf.rstrip("\\/")) if mf else ""
        return parent if parent and os.path.isdir(parent) else ""

    def _bg_index_path(self):
        root = self._bg_root()
        return os.path.join(root, BG_INDEX_NAME) if root else os.path.join(DATA_DIR, BG_INDEX_NAME)

    def _bg_index(self):
        return _load_json(self._bg_index_path(), {}) or {}

    def _bg_key(self, path):
        root = self._bg_root()
        try:
            return os.path.relpath(path, root).replace("\\", "/") if root else os.path.basename(path)
        except ValueError:
            return os.path.basename(path)

    def _bg_use(self, path, product, delta):
        idx = self._bg_index()
        meta = idx.setdefault(self._bg_key(path), {})
        uses = meta.setdefault("uses", [])
        if delta > 0:
            uses.append({"date": dt.date.today().isoformat(), "product": product})
        else:
            for i in range(len(uses) - 1, -1, -1):
                if uses[i].get("product") == product:
                    uses.pop(i)
                    break
        try:
            _save_json(self._bg_index_path(), idx)
        except Exception:
            pass
        return len(uses)

    def _bg_thumb(self, fp):
        try:
            from PIL import Image, ImageOps
            key = hashlib.md5(f"bg|{fp}|{os.path.getmtime(fp)}".encode("utf-8")).hexdigest()[:16]
            out = os.path.join(THUMB_DIR, key + ".jpg")
            if not os.path.exists(out):
                im = Image.open(fp)
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((240, 240))
                im.save(out, "JPEG", quality=80)
            with open(out, "rb") as f:
                return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode("ascii")
        except Exception:
            return ""

    def bg_list(self, with_thumbs=True):
        """掃 官網部門 底下每個拍攝日期資料夾的「空景」，回傳依資料夾分組的底圖"""
        root = self._bg_root()
        if not root:
            return {"root": "", "groups": [], "total": 0}
        idx = self._bg_index()
        groups = []
        total = 0
        cands = []
        direct = os.path.join(root, BG_SUBDIR)
        if os.path.isdir(direct):
            cands.append(("空景", direct))
        try:
            for d in sorted(os.listdir(root), reverse=True):
                sub = os.path.join(root, d, BG_SUBDIR)
                if os.path.isdir(sub):
                    cands.append((d, sub))
        except Exception:
            pass
        for label, folder in cands:
            items = []
            try:
                files = sorted(os.listdir(folder))
            except Exception:
                continue
            for f in files:
                if not f.lower().endswith(IMAGE_EXT) or f.startswith("."):
                    continue
                fp = os.path.join(folder, f)
                meta = idx.get(self._bg_key(fp), {})
                uses = meta.get("uses", [])
                items.append({"path": fp, "name": os.path.splitext(f)[0], "group": label,
                              "uses": len(uses), "last_use": uses[-1] if uses else None,
                              "style": meta.get("style", ""),
                              "thumb": self._bg_thumb(fp) if with_thumbs else ""})
            if items:
                total += len(items)
                groups.append({"label": label, "folder": folder, "items": items})
        return {"root": root, "groups": groups, "total": total}

    # ---------- 開頭動畫庫（官網部門\開頭動畫\*.mov） ----------
    def _opening_root(self):
        r = (self.settings.get("opening_folder") or "").strip()
        if r and os.path.isdir(r):
            return r
        root = self._bg_root()
        p = os.path.join(root, OPENING_SUBDIR) if root else ""
        return p if p and os.path.isdir(p) else ""

    @staticmethod
    def _opening_disabled(root):
        """停用資料夾裡有 .mov 的款（只看編號，例如 02.mov → "02"）。移回上層就恢復"""
        try:
            files = os.listdir(os.path.join(root, OPENING_OFF_SUBDIR))
        except FileNotFoundError:
            return set()
        return {os.path.splitext(f)[0].lower() for f in files
                if f.lower().endswith(".mov") and not f.lower().endswith("_top.mov")}

    @staticmethod
    def _opening_id(name):
        """檔名 → 款的編號：02.mov／02.webm／02_top.mov 都是 02"""
        stem = os.path.splitext(name)[0].lower()
        return stem[:-4] if stem.endswith("_top") else stem

    def _opening_thumb(self, fp):
        """開頭動畫縮圖：60% 處那一格疊在深灰底上（用 PIL 合成，透明一定看得到字）"""
        try:
            png0 = os.path.splitext(fp)[0] + ".png"
            pm = os.path.getmtime(png0) if os.path.exists(png0) else 0
            key = hashlib.md5(f"op4|{fp}|{os.path.getmtime(fp)}|{pm}".encode("utf-8")).hexdigest()[:16]
            out = os.path.join(THUMB_DIR, key + ".jpg")
            if not os.path.exists(out):
                from PIL import Image
                png = self._opening_frame_file(fp)
                fr = Image.open(png).convert("RGBA")
                bg = Image.new("RGBA", fr.size, (85, 82, 78, 255))
                bg.alpha_composite(fr)
                bg.convert("RGB").save(out, "JPEG", quality=82)
            with open(out, "rb") as f:
                return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode("ascii")
        except Exception:
            return ""

    def _opening_frame_file(self, fp):
        # 庫裡有同名 .png（渲染時就做好的 60% 預覽格，多格類的格子是透明洞）就直接用，不用再從 mov 抽
        png = os.path.splitext(fp)[0] + ".png"
        if os.path.exists(png):
            return png
        key = hashlib.md5(f"opf|{fp}|{os.path.getmtime(fp)}".encode("utf-8")).hexdigest()[:16]
        out = os.path.join(THUMB_DIR, key + ".png")
        if not os.path.exists(out):
            d = _probe_duration(fp) or 5.0
            _run([_ffmpeg(), "-y", "-loglevel", "error", "-ss", f"{d * 0.6:.2f}", "-i", fp,
                  "-vf", "format=rgba,scale=270:480", "-frames:v", "1", out], timeout=60)
        return out

    def _opening_frame(self, fp):
        """開頭動畫 60% 處的透明 PNG（270x480），介面拿來疊在首支影片縮圖上做預覽"""
        try:
            with open(self._opening_frame_file(fp), "rb") as f:
                return "data:image/png;base64," + base64.b64encode(f.read()).decode("ascii")
        except Exception:
            return ""

    def opening_list(self):
        root = self._opening_root()
        sync = dict(getattr(self, "_opening_sync_state", {}) or {})
        if not root:
            return {"root": "", "items": [], "sync": sync}
        items = []
        titles = _load_json(os.path.join(CORE, "開頭標題.json"), {}) or {}
        try:
            # 照編號排（純字串排序會把 131 排在 13 和 14 中間，新版型找不到）
            files = sorted(os.listdir(root), key=lambda f: (0, int(re.match(r"\d+", f).group(0)), f) if re.match(r"\d+", f) else (1, 0, f))
        except Exception:
            files = []
        try:
            off = self._opening_disabled(root)     # 舊版工具可能又把停用的款載回上層，一樣不列
        except Exception as e:
            print(f"[開頭動畫] 讀不到停用資料夾：{e}")
            off = set()
        for f in files:
            if not f.lower().endswith(".mov") or f.startswith(".") or f.lower().endswith("_top.mov"):
                continue
            if self._opening_id(f) in off:
                continue
            fp = os.path.join(root, f)
            name = os.path.splitext(f)[0]
            webm = os.path.join(root, name + ".webm")
            from urllib.parse import quote
            items.append({"path": fp, "name": name, "title": titles.get(name, ""), "thumb": self._opening_thumb(fp),
                          "frame": self._opening_frame(fp),
                          "preview": ("/media?p=" + quote(webm)) if os.path.exists(webm) else ""})
        self._opening_seen = {f for f in files if f.lower().endswith(".mov") and not f.startswith(".")}   # 給 _opening_watch 比對用
        return {"root": root, "items": items, "sync": sync}

    def _opening_sync(self):
        """開頭動畫庫同步：GitHub Release（tag=openings）裡有、Dropbox 開頭動畫資料夾沒有的 .mov 就下載進去
        （資料夾放 官網部門\開頭動畫，一台電腦載過全公司都有）"""
        import urllib.request
        self._opening_sync_state = {"running": True, "done": 0, "total": 0}
        try:
            root = self._opening_root()
            if not root:
                base = self._bg_root()
                if not base:
                    print("[開頭動畫] 找不到 官網部門 資料夾，略過同步")
                    return
                root = os.path.join(base, OPENING_SUBDIR)
                os.makedirs(root, exist_ok=True)
            req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/tags/openings",
                                         headers={"User-Agent": "VVReels", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                j = json.loads(resp.read().decode("utf-8"))
            got = 0
            assets = [a for a in j.get("assets", []) if (a.get("name") or "").lower().endswith((".mov", ".webm", ".json", ".png"))]
            off = self._opening_disabled(root)      # 停用的款不下載（讀不到停用資料夾就整次不載，免得又載回來）
            assets = [a for a in assets if self._opening_id(a["name"]) not in off]
            self._opening_sync_state["total"] = len(assets)
            for a in assets:
                name = a.get("name") or ""
                dst = os.path.join(root, name)
                if os.path.exists(dst) and os.path.getsize(dst) == int(a.get("size") or -1):
                    self._opening_sync_state["done"] += 1
                    continue
                print(f"[開頭動畫] 下載 {name}（{int(a.get('size') or 0) // 1048576} MB）")
                self._emit("opening_sync", dict(self._opening_sync_state, name=name))
                tmp = dst + ".part"
                if os.path.exists(tmp) and time.time() - os.path.getmtime(tmp) < 600:
                    continue        # 別台電腦正在載
                r2 = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "VVReels"})
                with urllib.request.urlopen(r2, timeout=300) as resp, open(tmp, "wb") as f:
                    shutil.copyfileobj(resp, f, 1024 * 256)
                os.replace(tmp, dst)
                got += 1
                self._opening_sync_state["done"] += 1
                self._emit("opening_sync", dict(self._opening_sync_state, name=name))
            print(f"[開頭動畫] 同步完成，新載 {got} 支")
            if got:
                self._emit("openings_changed", {"root": root, "added": got})
        except Exception as e:
            print(f"[開頭動畫] 同步失敗：{type(e).__name__}: {e}")
            traceback.print_exc()
        finally:
            self._opening_sync_state["running"] = False

    def _opening_watch(self):
        """開頭動畫資料夾多了或少了 .mov（不是自己下載的，例如直接放進 Dropbox）→ 通知介面重讀版型庫"""
        try:
            root = self._opening_root()
            if not root:
                return
            names = {f for f in os.listdir(root) if f.lower().endswith(".mov") and not f.startswith(".")}
            last = getattr(self, "_opening_seen", None)
            if last is None:
                self._opening_seen = names
                return
            if names != last:
                added = len(names - last)
                self._opening_seen = names
                print(f"[開頭動畫] 資料夾有變動：+{added} -{len(last - names)}")
                self._emit("openings_changed", {"root": root, "added": added})
        except Exception as e:
            print(f"[開頭動畫] 檢查資料夾失敗：{e}")

    # ---------- 開頭／字卡用過幾次 ----------
    def _uses_dir(self):
        root = self._bg_root()
        return os.path.join(root, USES_SUBDIR) if root else ""

    def _uses_mine(self):
        """這台電腦的次數：直接從完成紀錄算（刪掉的、重做取代掉的草稿不算）"""
        op, cd = {}, {}
        for h in self.history:
            if not h.get("ok"):
                continue
            if h.get("opening"):
                k = os.path.splitext(os.path.basename(h["opening"]))[0]
                op[k] = op.get(k, 0) + 1
            if h.get("card"):
                cd[h["card"]] = cd.get(h["card"], 0) + 1
        return {"openings": op, "cards": cd}

    def layout_uses(self):
        """開頭、字卡各用過幾次＝這台＋其他同事的電腦"""
        mine = self._uses_mine()
        total = {k: dict(v) for k, v in mine.items()}
        me = re.sub(r"[^\w-]", "_", os.environ.get("COMPUTERNAME", "") or "PC") + ".json"
        d = self._uses_dir()
        if d:
            try:
                os.makedirs(d, exist_ok=True)
                if _load_json(os.path.join(d, me), None) != mine:
                    _save_json(os.path.join(d, me), mine)
                for f in os.listdir(d):
                    if not f.lower().endswith(".json") or f == me or f.startswith("."):
                        continue
                    o = _load_json(os.path.join(d, f), {}) or {}
                    for part in ("openings", "cards"):
                        for k, n in (o.get(part) or {}).items():
                            total[part][k] = total[part].get(k, 0) + int(n or 0)
            except Exception as e:
                print(f"[版型次數] 共用紀錄讀寫失敗，先用這台的：{e}")
        return {**total, "opening_max": OPENING_MAX_USES}

    @staticmethod
    def _least(ids, uses, exclude, limit=0):
        """用最少的裡面隨機挑一個；limit＝用滿就不自動挑（全部用滿時還是挑最少的）"""
        import random
        pool = [i for i in ids if i not in exclude] or list(ids)
        if limit:
            pool = [i for i in pool if uses.get(i, 0) < limit] or [i for i in ids if uses.get(i, 0) < limit] or pool
        low = min(uses.get(i, 0) for i in pool)
        return random.choice([i for i in pool if uses.get(i, 0) == low])

    def card_pick(self, exclude=None):
        return self._least([x["id"] for x in cards.LAYOUTS], self.layout_uses()["cards"], set(exclude or []))

    def card_previews(self, data, clip_path="", clip_start=0.0):
        """8 款字卡版型的預覽縮圖（疊在第一支影片的畫面上）；回 {items:[{id,name,thumb}]}"""
        from PIL import Image
        bg = None
        try:
            if clip_path and os.path.exists(clip_path):
                key = hashlib.md5(f"cardbg|{clip_path}|{clip_start}".encode("utf-8")).hexdigest()[:16]
                out = os.path.join(THUMB_DIR, key + ".jpg")
                if not os.path.exists(out):
                    _run([_ffmpeg(), "-hide_banner", "-y", "-ss", f"{float(clip_start or 0):.2f}", "-i", clip_path, "-frames:v", "1",
                          "-vf", "scale=-2:480", "-q:v", "5", out])
                if os.path.exists(out):
                    bg = Image.open(out)
        except Exception:
            bg = None
        d = dict(data or {})
        d.setdefault("model", {"名字": "VVN", "身高": "154", "體重": "92"})
        d.setdefault("size", "2L")
        items = []
        for L in cards.LAYOUTS:
            try:
                im = cards.preview(L["id"], d, bg, size=(270, 480)).convert("RGB")
                import io
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=80)
                items.append({"id": L["id"], "name": L["name"], "thumb": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")})
            except Exception as e:
                items.append({"id": L["id"], "name": L["name"], "thumb": "", "error": str(e)})
        return {"items": items}

    def color_hex(self, names):
        return {n: cards.color_hex(n) for n in (names or [])}

    def size_range(self, specs):
        return cards.size_range(specs)

    def opening_pick(self, exclude=None):
        items = self.opening_list()["items"]
        if not items:
            return None
        stem = {os.path.splitext(os.path.basename(i["path"]))[0]: i["path"] for i in items}
        ex = {os.path.splitext(os.path.basename(p))[0] for p in (exclude or []) if p}
        return stem[self._least(list(stem), self.layout_uses()["openings"], ex, OPENING_MAX_USES)]

    def bg_set_root(self, path):
        self.settings["bg_root"] = path
        _save_json(SETTINGS_FILE, self.settings)
        return self.bg_list()

    def bg_set_style(self, path, style):
        idx = self._bg_index()
        idx.setdefault(self._bg_key(path), {})["style"] = style
        _save_json(self._bg_index_path(), idx)
        return True

    def bg_pick(self, mode="least_used", group=None):
        data = self.bg_list(with_thumbs=False)
        items = [i for g in data["groups"] if (not group or g["label"] == group) for i in g["items"]]
        if not items:
            return None
        import random
        if mode == "random":
            return random.choice(items)["path"]
        items.sort(key=lambda i: (i["uses"], (i["last_use"] or {}).get("date", "")))
        return items[0]["path"]

    def _music_index_path(self):
        folder = self.settings.get("music_folder")
        return os.path.join(folder, MUSIC_INDEX_NAME) if folder else None

    def _music_index(self):
        p = self._music_index_path()
        return _load_json(p, {}) if p else {}

    def _music_save(self, idx):
        p = self._music_index_path()
        if p:
            try:
                _save_json(p, idx)
            except Exception:
                pass

    def music_list(self):
        folder = self.settings.get("music_folder")
        if not folder or not os.path.isdir(folder):
            return {"folder": folder, "tracks": [], "last_added": None}
        idx = self._music_index()
        tracks = []
        newest = 0
        for f in sorted(os.listdir(folder)):
            if not f.lower().endswith(AUDIO_EXT):
                continue
            fp = os.path.join(folder, f)
            key = f
            meta = idx.get(key, {})
            mtime = os.path.getmtime(fp)
            newest = max(newest, mtime)
            uses = meta.get("uses", [])
            tracks.append({
                "key": key, "name": os.path.splitext(f)[0], "path": fp,
                "bpm": meta.get("bpm"), "start": meta.get("start"), "duration": meta.get("duration"),
                "style": meta.get("style", ""),
                "uses": len(uses), "last_use": uses[-1] if uses else None,
                "added": dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"),
            })
        return {"folder": folder, "tracks": tracks, "max_uses": MUSIC_MAX_USES,
                "last_added": dt.datetime.fromtimestamp(newest).strftime("%Y-%m-%d") if newest else None}

    def music_set_folder(self, path):
        if path and os.path.isdir(path):
            self.settings["music_folder"] = path
            _save_json(SETTINGS_FILE, self.settings)
        return self.music_list()

    def music_analyze(self, key=None):
        """算 BPM、自動挑段、長度；key=None 代表全部沒算過的"""
        folder = self.settings.get("music_folder")
        if not folder:
            return self.music_list()
        idx = self._music_index()
        names = [key] if key else [f for f in os.listdir(folder) if f.lower().endswith(AUDIO_EXT) and not idx.get(f, {}).get("bpm")]
        for i, f in enumerate(names):
            fp = os.path.join(folder, f)
            self._emit("music_analyzing", {"i": i, "n": len(names), "name": f})
            try:
                beats, bpm = g.detect_beats(fp)
                meta = idx.setdefault(f, {})
                meta["duration"] = round(_probe_duration(fp), 1)
                if beats:
                    si, _ = g.music_start_index(beats, fp, 20)
                    meta["bpm"] = round(bpm)
                    meta["start"] = round(beats[si], 1)
                    wave, dur = g.energy_curve(fp)
                    if wave:
                        meta["wave"] = wave
                        meta["duration"] = dur
                    meta["beat0"] = round(beats[0], 3)
                else:
                    meta["bpm"] = None
            except Exception:
                idx.setdefault(f, {})["bpm"] = None
            self._music_save(idx)
        self._emit("music_analyzing", {"i": len(names), "n": len(names), "name": ""})
        return self.music_list()

    def music_set_style(self, key, style):
        idx = self._music_index()
        idx.setdefault(key, {})["style"] = style
        self._music_save(idx)
        return True

    def _music_touch(self, path, bpm=None, start=None):
        folder = self.settings.get("music_folder")
        if not folder or not path.startswith(folder):
            return
        idx = self._music_index()
        meta = idx.setdefault(os.path.basename(path), {})
        if bpm and not meta.get("bpm"):
            meta["bpm"] = bpm
        if start is not None and meta.get("start") is None:
            meta["start"] = start
        self._music_save(idx)

    def _music_use(self, path, product, delta):
        folder = self.settings.get("music_folder")
        if not folder or not path.startswith(folder):
            return None
        idx = self._music_index()
        meta = idx.setdefault(os.path.basename(path), {})
        uses = meta.setdefault("uses", [])
        if delta > 0:
            uses.append({"date": dt.date.today().isoformat(), "product": product})
        else:
            for i in range(len(uses) - 1, -1, -1):
                if uses[i].get("product") == product:
                    uses.pop(i)
                    break
        self._music_save(idx)
        return len(uses)

    def music_pick(self, mode="least_used", exclude=None):
        lst = self.music_list()["tracks"]
        ex = set(exclude) if isinstance(exclude, (list, tuple, set)) else ({exclude} if exclude else set())
        if not lst:
            return None
        import random
        # 音樂的次數是匯出時才記；已產草稿還沒匯出的也先算進去，才不會連續幾支都挑到同一首
        pend = {}
        for h in self.history[-60:]:
            if h.get("ok") and h.get("music") and not h.get("exported"):
                k = os.path.basename(h["music"])
                pend[k] = pend.get(k, 0) + 1
        n = lambda t: t["uses"] + pend.get(t["key"], 0)
        # 用滿的不挑；全部用滿就還是從最少的挑，不讓影片沒音樂
        pool = [t for t in lst if t["path"] not in ex and n(t) < MUSIC_MAX_USES] or [t for t in lst if n(t) < MUSIC_MAX_USES] \
            or [t for t in lst if t["path"] not in ex] or lst
        if mode == "random":
            return random.choice(pool)
        random.shuffle(pool)             # 次數和日期都一樣時不要永遠挑同一首
        return min(pool, key=lambda t: (n(t), (t["last_use"] or {}).get("date", "")))

    # ---------- 預覽（完成頁：瀏覽器直接播草稿順序） ----------
    def preview_info(self, hist_id):
        """每段的縮圖／播放網址、開頭動畫 webm、音樂；給完成頁的預覽播放器"""
        from urllib.parse import quote
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec:
            return {"ok": False, "error": "找不到紀錄"}
        segs = []
        for i, sg in enumerate(rec.get("segments") or []):
            p = sg.get("path") or ""
            d = dict(sg)
            d["url"] = ("/media?p=" + quote(p)) if p and os.path.exists(p) else ""
            d["missing"] = not (p and os.path.exists(p))
            d["thumb"] = ""
            segs.append(d)
        # 縮圖平行抓（每段一張，4K 檔一張約 1 秒）
        from concurrent.futures import ThreadPoolExecutor

        def _one(d):
            if not d["url"]:
                return
            try:
                key = hashlib.md5(f"{d['path']}|{d.get('start', 0)}".encode("utf-8")).hexdigest()
                d["thumb"] = _thumb(d["path"], float(d.get("start") or 0) + 0.3, "seg_" + key)
            except Exception:
                d["thumb"] = ""
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(_one, segs))
        op = rec.get("opening") or ""
        webm = os.path.splitext(op)[0] + ".webm" if op else ""
        mus = rec.get("music") or ""
        for d in segs:
            if d.get("card_png") and os.path.exists(d["card_png"]):
                d["card_png_url"] = "/media?p=" + quote(d["card_png"])
        return {"ok": True, "segments": segs, "mode": rec.get("mode") or "reels", "talk": rec.get("talk") or None,
                "card_static_urls": ["/media?p=" + quote(x) for x in (rec.get("card_static") or []) if os.path.exists(x)],
                "opening_url": ("/media?p=" + quote(webm)) if webm and os.path.exists(webm) else "",
                "opening_end": rec.get("opening_end") or 0,
                "music_url": ("/media?p=" + quote(mus)) if mus and os.path.exists(mus) else "",
                "music_start": rec.get("music_start") or 0,
                "name": rec.get("name", ""), "can_regen": bool(rec.get("spec"))}

    def regenerate(self, hist_id, sequence):
        """預覽頁改好的順序／起點／字卡 → 用原本的 spec 重新產生一支新草稿（同名會自動加 -2）；舊紀錄沒匯出、沒上傳就移除"""
        rec = next((h for h in self.history if h.get("id") == hist_id), None)
        if not rec or not rec.get("spec"):
            return {"ok": False, "error": "這筆紀錄沒有保存產生設定（較舊版本做的），請回製作頁重做"}
        spec = dict(rec["spec"])
        if rec.get("mode") == "talk":
            # 講解：預覽頁改過的保留段直接當 keep
            spec["keep"] = [[float(it.get("start") or 0), float(it.get("start") or 0) + float(it.get("dur") or 0)]
                            for it in (sequence or []) if it.get("kind") != "layout" and float(it.get("dur") or 0) > 0]
            spec["name"] = rec.get("name") or spec.get("name")
            if not rec.get("exported") and not rec.get("youtube_id"):
                spec["_replaces"] = hist_id
            return self.generate([spec])
        seq = []
        for it in sequence or []:
            seq.append({"kind": it.get("kind") or "clip", "path": it.get("path") or "", "start": it.get("start"),
                        "beats": it.get("beats"), "card_text": (it.get("card_text") or "").strip()})
        if not any(q["kind"] != "layout" for q in seq):
            return {"ok": False, "error": "沒有片段"}
        spec["sequence"] = seq
        spec["name"] = rec.get("name") or spec.get("name")
        if not rec.get("exported") and not rec.get("youtube_id"):
            spec["_replaces"] = hist_id          # 新草稿成功後才移除舊紀錄
        return self.generate([spec])

    # ---------- 人臉 ----------
    def _face_learn_spec(self, spec):
        """草稿產生成功＝使用者確認過每支片段是誰：把這次讀入時算好的特徵加進名單"""
        if not self._faces:
            return
        try:
            n = 0
            for c in spec.get("clips") or []:
                name = (c.get("model") or "").strip()
                if not name or c.get("closeup") or c.get("multi"):
                    continue
                embs = self._face_cache.pop(c.get("path", ""), None)
                if embs:
                    n += self._faces.add(name, embs)
            if n:
                self._faces.save()
        except Exception as e:
            print(f"人臉學習失敗：{e}")

    def _face_learn_history(self, limit=120):
        """開機背景：從過去的完成紀錄（片段＋模特）補樣本，每支片段只學一次"""
        if not self._faces:
            return
        try:
            seen = set(_load_json(FACES_FILE + ".seen", []))
            todo = []
            for rec in reversed(self.history):
                for sgm in rec.get("segments") or []:
                    p = sgm.get("path") or ""
                    name = (sgm.get("model") or "").strip()
                    if not p or not name or sgm.get("closeup") or sgm.get("multi") or sgm.get("how") == "版型":
                        continue
                    if p in seen or not os.path.exists(p):
                        continue
                    todo.append((p, name))
                    seen.add(p)
                    if len(todo) >= limit:
                        break
                if len(todo) >= limit:
                    break
            counts = {}
            for i, (p, name) in enumerate(todo):
                if (self._faces.counts().get(name, 0)) >= 40:
                    continue
                self._face_learning = f"學習人臉 {i + 1}/{len(todo)}"
                try:
                    embs = face.clip_embeddings(p)
                    counts[name] = counts.get(name, 0) + self._faces.add(name, embs)
                except Exception:
                    pass
                if i % 10 == 9:
                    self._faces.save()
            self._faces.save()
            _save_json(FACES_FILE + ".seen", sorted(seen))
            self._face_learning = ""
            if counts:
                print("人臉學習：" + "、".join(f"{k} +{v}" for k, v in counts.items()))
        except Exception as e:
            self._face_learning = ""
            print(f"人臉背景學習失敗：{e}")

    def face_state(self):
        return {"ok": self._faces is not None, "counts": self._faces.counts() if self._faces else {},
                "learning": self._face_learning,
                "error": "" if self._faces else (getattr(face, "LOAD_ERROR", "") if face else "face 模組缺少")}

    def face_add_photos(self, name):
        """模特資料頁：選幾張這位模特的照片（正面清楚的）加進名單"""
        name = (name or "").strip()
        if not self._faces or not name:
            return {"ok": False, "error": "人臉辨識未啟用或沒有名字"}
        import webview
        r = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True,
                                           file_types=("照片 (*.jpg;*.jpeg;*.png;*.webp)", "所有檔案 (*.*)"))
        paths = list(r or [])
        if not paths:
            return {"ok": False, "cancel": True}
        from PIL import Image, ImageOps
        embs, skipped = [], []
        for p in paths:
            try:
                img = ImageOps.exif_transpose(Image.open(p).convert("RGB"))
                img.thumbnail((1200, 1200))
                fs = face.faces_in(img, min_size=60)
                if not fs:
                    skipped.append(os.path.basename(p))
                    continue
                fs.sort(key=lambda f: (f["box"][2] - f["box"][0]) * (f["box"][3] - f["box"][1]), reverse=True)
                embs.append(fs[0]["emb"])
            except Exception:
                skipped.append(os.path.basename(p))
        n = self._faces.add(name, embs, check=len(self._faces.data.get(name, [])) >= 3)
        self._faces.save()
        return {"ok": True, "added": n, "skipped": skipped, "counts": self._faces.counts()}

    def face_reset(self, name):
        if not self._faces:
            return {"ok": False}
        self._faces.data.pop((name or "").strip(), None)
        self._faces.save()
        return {"ok": True, "counts": self._faces.counts()}

    # ---------- 模特 ----------
    def save_models(self, models):
        self.models = [m for m in (models or []) if (m.get("name") or "").strip()]
        _save_json(MODELS_FILE, self.models)
        return self.models

    def refresh_beauty(self):
        g.DRAFT_FOLDER = self.settings["draft_folder"]
        g.BEAUTY_FILE = BEAUTY_PATH
        return self._beauty_names(force=True)


def _serve(api):
    """本機 HTTP 伺服器：介面所有呼叫走這裡（不經 pywebview 橋接，拖曳視窗時不會卡住）"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ui_dir = os.path.join(HERE, "ui")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/media":
                from urllib.parse import urlparse, parse_qs
                q = parse_qs(urlparse(self.path).query)
                fp = (q.get("p") or [""])[0]
                is_card_png = fp.lower().endswith(".png") and os.path.abspath(fp).startswith(os.path.abspath(os.path.join(engine.RENDER_DIR, "cards")))
                if not fp or not os.path.isfile(fp) or not (fp.lower().endswith(AUDIO_EXT + VIDEO_EXT + (".webm",)) or is_card_png):
                    return self._send(404, b"not found", "text/plain")
                size = os.path.getsize(fp)
                rng = self.headers.get("Range")
                start, end = 0, size - 1
                if rng and rng.startswith("bytes="):
                    a, _, b = rng[6:].partition("-")
                    start = int(a) if a else max(0, size - int(b))
                    end = int(b) if (b and a) else size - 1
                    end = min(end, size - 1)
                ext = os.path.splitext(fp)[1].lower()
                ctype = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".png": "image/png"}.get(ext, "application/octet-stream")
                self.send_response(206 if rng else 200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                with open(fp, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                return
            if path == "/font/huninn":
                fp = os.path.join(HERE, "core", "fonts", "jf-openhuninn-2.1.ttf")
                if not os.path.isfile(fp):
                    return self._send(404, b"not found", "text/plain")
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "font/ttf")
            name = "index.html" if path in ("/", "") else os.path.basename(path)
            fp = os.path.join(ui_dir, name)
            if not os.path.isfile(fp):
                return self._send(404, b"not found", "text/plain")
            ctype = "text/html; charset=utf-8" if name.endswith(".html") else "application/octet-stream"
            with open(fp, "rb") as f:
                self._send(200, f.read(), ctype)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
                name = req.get("name", "")
                fn = getattr(api, name, None) if name and not name.startswith("_") else None
                if fn is None:
                    raise ValueError(f"unknown api: {name}")
                result = fn(*(req.get("args") or []))
                body = json.dumps({"result": result}, ensure_ascii=False).encode("utf-8")
            except Exception as e:
                traceback.print_exc()
                body = json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8")
            self._send(200, body)

    class Srv(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            # 瀏覽器拖影片進度條／切換預覽時會直接斷線，這是正常的，不要把整段 traceback 印進錯誤紀錄
            et = sys.exc_info()[0]
            if et in (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) or (et is OSError and getattr(sys.exc_info()[1], "errno", None) in (22, 32)):
                return
            super().handle_error(request, client_address)

    srv = Srv(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def _single_instance():
    """已經開著一個就不再開第二個（兩個同時跑會互搶 CPU、轉檔、資料夾監看）"""
    try:
        import ctypes
        h = ctypes.windll.kernel32.CreateMutexW(None, False, "VVReels_SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:   # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(None, "實穿草稿產生器已經開著了，請用原本的視窗。", "VV 實穿草稿產生器", 0x40)
            return False
        globals()["_MUTEX"] = h
    except Exception:
        pass
    return True


def main():
    import webview
    if not _single_instance():
        return
    api = Api()
    port = _serve(api)
    print(f"[啟動] 介面位址 http://127.0.0.1:{port}/")
    bg = "#0e1014" if api.settings.get("theme") == "dark" else "#f3f5f9"
    win = webview.create_window("VV 實穿草稿產生器", f"http://127.0.0.1:{port}/", js_api=api, hidden=True,
                                width=1360, height=860, min_size=(1100, 700), background_color=bg)
    api._window = win  # 底線開頭：pywebview 不會去掃描這個物件

    def _on_drop(ev):
        # pywebview 的 DOM 事件：Windows 上只有走這條路才拿得到拖進來的檔案完整路徑（pywebviewFullPath）
        try:
            files = (ev.get("dataTransfer") or {}).get("files") or []
            paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
            if not paths:
                api._emit("drop_nopath", {"n": len(files)})
                return
            api._emit("analyzing", {"i": 0, "n": len(paths), "name": "讀取中…"})
            res = api.add_paths(paths)
            api._emit("dropped", res)
        except Exception as e:
            api._emit("drop_nopath", {"n": 0, "error": str(e)})

    def _hook_drop():
        try:
            win.dom.document.events.drop += _on_drop
        except Exception as e:
            print(f"拖曳掛載失敗：{e}")

    def _on_closing():
        n = len(api._uploads())
        if not n:
            return True
        try:
            import ctypes
            return ctypes.windll.user32.MessageBoxW(None, f"還有 {n} 支影片在上傳或排隊，現在關掉會中斷。\n確定要關閉嗎？", "VV 實穿草稿產生器", 0x4 | 0x30 | 0x100) == 6
        except Exception:
            return True
    win.events.closing += _on_closing

    win.events.loaded += _hook_drop
    threading.Timer(3.0, api._warm_todo).start()
    threading.Thread(target=api._watch_exports, daemon=True).start()
    threading.Thread(target=api._queue_watch, daemon=True).start()
    threading.Thread(target=_prune_transcode, daemon=True).start()     # 開機順便清轉檔快取
    threading.Timer(20.0, api._face_learn_history).start()             # 開機 20 秒後背景從完成紀錄學人臉
    def _opening_sync_loop():
        tick = 0
        while True:
            if tick % 10 == 0:
                api._opening_sync()      # 每 30 分鐘看一次雲端有沒有新的
            api._opening_watch()         # 每 3 分鐘看一次資料夾本身（別台電腦放進 Dropbox 的也要刷新）
            tick += 1
            time.sleep(3 * 60)
    threading.Thread(target=_opening_sync_loop, daemon=True).start()

    def _hook(args):
        traceback.print_exception(args.exc_type, args.exc_value, args.exc_traceback)
        api._report_error("背景執行緒", args.exc_value, "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))
    threading.excepthook = _hook
    # 保險：介面 8 秒內沒回報就直接顯示
    threading.Timer(8.0, api._show_window).start()
    webview.start()


if __name__ == "__main__":
    if os.environ.get("VVREELS_SMOKE"):      # 打包後的匯入檢查（GitHub Actions 用）：所有模組載得起來就寫檔結束
        with open(os.environ["VVREELS_SMOKE"], "w", encoding="utf-8") as _f:
            _f.write(f"smoke ok {VERSION} {REPO}")
        sys.exit(0)
    main()
