# 人臉辨識：YuNet（偵測＋5 點）＋ SFace（128 維特徵），純 numpy + Pillow + onnxruntime，不需要 OpenCV
# 模型來源：OpenCV Zoo（Apache-2.0）face_detection_yunet_2023mar.onnx / face_recognition_sface_2021dec.onnx
# 缺模型檔時所有功能安全退回 None／[]

import json
import os
import threading

import numpy as np

try:
    from . import vision
except ImportError:
    import vision

HERE = vision.HERE
DET_MODEL = os.path.join(HERE, "face_detector.onnx")
REC_MODEL = os.path.join(HERE, "face_recognizer.onnx")

_det = None
_rec = None
_lock = threading.Lock()
LOAD_ERROR = ""

DET_SIZE = 640
STRIDES = (8, 16, 32)
# ArcFace 標準 112×112 五點（右眼、左眼、鼻、右嘴角、左嘴角）
REF_PTS = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                    [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)

SAME_PERSON = 0.363     # SFace 官方 cosine 門檻
AUTO_FILL = 0.45        # 實測：同一人影片對棚拍照 0.50–0.62，不同人最高 0.37（照片對照片的離群值 0.49 靠 TOPK 平均與 MARGIN 擋）
MARGIN = 0.10           # 第一名要領先第二名這麼多才算
TOPK = 2                # 每格跟某人「最像的 2 個樣本」取平均，單一離群樣本不會主導


def available():
    return os.path.exists(DET_MODEL) and os.path.exists(REC_MODEL)


def _load():
    global _det, _rec, LOAD_ERROR
    if _det is not None and _rec is not None:
        return True
    if not available():
        LOAD_ERROR = "缺少人臉模型檔"
        return False
    with _lock:
        if _det is not None and _rec is not None:
            return True
        try:
            import onnxruntime as ort
            ort.set_default_logger_severity(3)
            so = ort.SessionOptions()
            so.intra_op_num_threads = 4
            _det = ort.InferenceSession(DET_MODEL, so, providers=["CPUExecutionProvider"])
            _rec = ort.InferenceSession(REC_MODEL, so, providers=["CPUExecutionProvider"])
            return True
        except Exception as e:
            LOAD_ERROR = str(e)
            return False


def _nms(boxes, scores, thr=0.3):
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(i)
        if order.size == 1:
            break
        xx1 = np.maximum(boxes[i, 0], boxes[order[1:], 0])
        yy1 = np.maximum(boxes[i, 1], boxes[order[1:], 1])
        xx2 = np.minimum(boxes[i, 2], boxes[order[1:], 2])
        yy2 = np.minimum(boxes[i, 3], boxes[order[1:], 3])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        a = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        iou = inter / (a[i] + a[order[1:]] - inter + 1e-9)
        order = order[1:][iou < thr]
    return keep


def detect(img, score_thr=0.7):
    """img: PIL RGB。回傳 [{"box":[x1,y1,x2,y2], "score", "kps": (5,2) ndarray}]，座標為原圖像素"""
    if not _load():
        return []
    from PIL import Image
    w, h = img.size
    s = DET_SIZE / max(w, h)
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    canvas = Image.new("RGB", (DET_SIZE, DET_SIZE), (0, 0, 0))
    canvas.paste(img.resize((nw, nh), Image.BILINEAR), (0, 0))
    # YuNet 用 BGR、0–255、不減均值
    arr = np.asarray(canvas, dtype=np.float32)[:, :, ::-1]
    x = np.ascontiguousarray(arr.transpose(2, 0, 1)[None])
    outs = _det.run(None, {_det.get_inputs()[0].name: x})
    names = [o.name for o in _det.get_outputs()]
    o = dict(zip(names, outs))
    boxes, scores, kpss = [], [], []
    for st in STRIDES:
        cls = o[f"cls_{st}"][0, :, 0]
        obj = o[f"obj_{st}"][0, :, 0]
        bb = o[f"bbox_{st}"][0]
        kp = o[f"kps_{st}"][0]
        g = DET_SIZE // st
        sc = np.sqrt(np.clip(cls, 0, 1) * np.clip(obj, 0, 1))
        idx = np.where(sc > score_thr)[0]
        if not idx.size:
            continue
        rows, cols = idx // g, idx % g
        cx = (cols + bb[idx, 0]) * st
        cy = (rows + bb[idx, 1]) * st
        bw = np.exp(bb[idx, 2]) * st
        bh = np.exp(bb[idx, 3]) * st
        boxes.append(np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1))
        scores.append(sc[idx])
        k = kp[idx].reshape(-1, 5, 2).copy()
        k[:, :, 0] = (cols[:, None] + k[:, :, 0]) * st
        k[:, :, 1] = (rows[:, None] + k[:, :, 1]) * st
        kpss.append(k)
    if not boxes:
        return []
    boxes = np.concatenate(boxes) / s
    scores = np.concatenate(scores)
    kpss = np.concatenate(kpss) / s
    keep = _nms(boxes, scores)
    return [{"box": boxes[i].tolist(), "score": float(scores[i]), "kps": kpss[i]} for i in keep]


def _similarity(src, dst):
    """Umeyama 相似變換（旋轉＋等比縮放＋平移）：src→dst，回傳 2×3 矩陣"""
    src = np.asarray(src, np.float64)
    dst = np.asarray(dst, np.float64)
    ms, md = src.mean(0), dst.mean(0)
    s0, d0 = src - ms, dst - md
    cov = d0.T @ s0 / len(src)
    U, S, Vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        d[-1] = -1
    R = U @ np.diag(d) @ Vt
    var = (s0 ** 2).sum() / len(src)
    scale = (S * d).sum() / var
    t = md - scale * (R @ ms)
    M = np.zeros((2, 3))
    M[:, :2] = scale * R
    M[:, 2] = t
    return M


def align(img, kps):
    """依 5 點把臉對齊成 112×112 PIL RGB"""
    from PIL import Image
    M = _similarity(kps, REF_PTS)
    # PIL 的 transform 需要「輸出→輸入」的反矩陣
    A = np.vstack([M, [0, 0, 1]])
    inv = np.linalg.inv(A)[:2].ravel()
    return img.transform((112, 112), Image.AFFINE, tuple(inv), resample=Image.BILINEAR)


def embed(face112):
    """112×112 PIL RGB → 128 維、已正規化"""
    if not _load():
        return None
    arr = np.asarray(face112, dtype=np.float32)   # RGB、0–255
    x = np.ascontiguousarray(arr.transpose(2, 0, 1)[None])
    v = _rec.run(None, {_rec.get_inputs()[0].name: x})[0][0].astype(np.float32)
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def faces_in(img, min_size=40):
    """一張圖裡的所有臉 → [{"box","score","emb"}]，臉太小的略過"""
    out = []
    for f in detect(img):
        x1, y1, x2, y2 = f["box"]
        if min(x2 - x1, y2 - y1) < min_size:
            continue
        e = embed(align(img, f["kps"]))
        if e is not None:
            out.append({"box": f["box"], "score": f["score"], "emb": e})
    return out


def _duration(path):
    import re
    import subprocess
    try:
        r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-i", path], capture_output=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr.decode("utf-8", "ignore"))
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def _decode_sampled(path, n=10, width=960):
    """平均取 n 個時間點各抓一格（用 -ss 跳著解，4K 檔也只要幾秒），回傳 [k,h,w,3] BGR 或 None"""
    import subprocess
    dur = _duration(path)
    if dur <= 0:
        return None
    ts = [dur * (i + 0.5) / n for i in range(n)]
    frames = []
    for t in ts:
        try:
            # 跟 _has_person 同一種抓法（實測 Windows 上穩定）：固定寬度，高度由資料長度推回來，不靠 showinfo
            r = subprocess.run([vision._ffmpeg(), "-hide_banner", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                                "-vf", f"scale={width}:-2", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                               capture_output=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            continue
        raw = r.stdout
        if not raw or len(raw) % (width * 3):
            continue
        h = len(raw) // (width * 3)
        frames.append(np.frombuffer(raw, dtype=np.uint8).reshape(h, width, 3))
    if not frames:
        return None
    # 不同格尺寸理論上相同；保險起見只留跟第一格一樣大的
    h0, w0 = frames[0].shape[:2]
    return np.stack([f for f in frames if f.shape[:2] == (h0, w0)])


def clip_embeddings(path, n=10, width=960, min_size=22):
    """影片每秒取一格、最多用 n 格（平均分布），每格取最大的一張臉 → 嵌入清單（可能為空）"""
    if not _load():
        return []
    from PIL import Image
    frames = _decode_sampled(path, n=n, width=width)
    if frames is None or len(frames) == 0:
        frames, _ = vision.decode_keyframes(path, width=width)
    if frames is None or len(frames) == 0:
        return []
    if len(frames) > n:
        idx = np.linspace(0, len(frames) - 1, n).round().astype(int)
        frames = [frames[i] for i in idx]
    embs = []
    for fr in frames:
        img = Image.fromarray(np.ascontiguousarray(fr[:, :, ::-1]))   # BGR → RGB
        fs = faces_in(img, min_size=min_size)
        if fs:
            fs.sort(key=lambda f: (f["box"][2] - f["box"][0]) * (f["box"][3] - f["box"][1]), reverse=True)
            embs.append(fs[0]["emb"])
    return embs


# ---------- 名單（每位模特多個嵌入）----------

class Gallery:
    def __init__(self, path):
        self.path = path
        self.data = {}      # name -> [list of 128 floats]
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.data = {k: [list(map(float, e)) for e in v] for k, v in d.get("people", {}).items()}
        except Exception:
            self.data = {}

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"people": {k: [[round(x, 5) for x in e] for e in v] for k, v in self.data.items()}}, f)
        os.replace(tmp, self.path)

    def counts(self):
        return {k: len(v) for k, v in self.data.items()}

    def add(self, name, embs, cap=60, check=True):
        """加樣本。check：已有 3 筆以上時，跟現有樣本都不像（<0.4）的新樣本視為側臉／誤標，不收"""
        if not name or not embs:
            return 0
        cur = self.data.setdefault(name, [])
        added = 0
        for e in embs:
            v = np.asarray(e, np.float32)
            if check and len(cur) >= 3:
                sim = np.asarray(cur, np.float32) @ v
                if np.sort(sim)[-2:].mean() < 0.4:
                    continue
            cur.append([float(x) for x in v])
            added += 1
        if len(cur) > cap:
            # 保留均勻分布的 cap 筆
            idx = np.linspace(0, len(cur) - 1, cap).round().astype(int)
            self.data[name] = [cur[i] for i in idx]
        return added

    def scores(self, embs):
        """多幀嵌入 → [(score, name)] 由高到低。每幀對每人取最像的 TOPK 個樣本平均，再取各幀中位數"""
        if not embs or not self.data:
            return []
        E = np.asarray(embs, np.float32)
        ranked = []
        for name, vs in list(self.data.items()):
            if not vs:
                continue
            V = np.asarray(vs, np.float32)
            sim = E @ V.T                          # (frames, samples)
            k = min(TOPK, sim.shape[1])
            per_frame = np.sort(sim, axis=1)[:, -k:].mean(1)
            ranked.append((float(np.median(per_frame)), name))
        ranked.sort(reverse=True)
        return ranked

    def identify(self, embs, margin=MARGIN):
        """→ (name, score) 或 (None, best_score)。分數夠高、且領先第二名夠多才算認出"""
        ranked = self.scores(embs)
        if not ranked:
            return None, 0.0
        best, name = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else -1.0
        if best >= AUTO_FILL and best - second >= margin:
            return name, best
        return None, best
