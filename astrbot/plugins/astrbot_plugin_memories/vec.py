# 出处：astrbot_plugin_memories（原作者：若剑清，MIT License）
# 本项目在原作者 v0.5.1 的基础上做了修改（记忆注入、日记总结、语言过滤等，详见 THIRD-PARTY.md）。
# 修改者：XiaoJing contributors

"""vec.py —— 本地语义检索（bge-small-zh-v1.5 量化 ONNX + onnxruntime CPU）。

- 装不上依赖 / 模型文件没下载时，`enabled()` 返回 False，调用方自动回落纯 BM25。
- 索引存 `vec_index.npy`（n×512 float32）+ `vec_ids.json`（id 列表），增量更新。
- 全本地，聊天内容不出这台机器（聊天记录不出门的语义检索）。
"""

import json
import os
import threading
import time

import numpy as np

_DATA_DIR = os.path.normpath(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "..",
        "plugin_data",
        "astrbot_plugin_memories",
    )
)
_MODEL_DIR = os.path.join(_DATA_DIR, "bge-small-zh-v1.5")
_MODEL_ONNX = os.path.join(_MODEL_DIR, "model_quantized.onnx")
_TOK_JSON = os.path.join(_MODEL_DIR, "tokenizer.json")
_IDS_PATH = os.path.join(_DATA_DIR, "vec_ids.json")
_IDX_PATH = os.path.join(_DATA_DIR, "vec_index.npy")

_DIM = 512
_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

_lock = threading.Lock()
_sess = None
_tok = None
_matrix = None  # n×512 float32
_ids: list = []
_dirty = False
_flushed_len = 0  # 上次落盘时的行数
_last_flush = 0.0


def enabled() -> bool:
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return os.path.isfile(_MODEL_ONNX) and os.path.isfile(_TOK_JSON)


def _load() -> bool:
    global _sess, _tok
    if _sess is not None:
        return True
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        _sess = ort.InferenceSession(
            _MODEL_ONNX, sess_options=so, providers=["CPUExecutionProvider"]
        )
        _tok = Tokenizer.from_file(_TOK_JSON)
        return True
    except Exception:
        _sess = None
        _tok = None
        return False


def embed(texts) -> "np.ndarray | None":
    if not _load():
        return None
    out = np.zeros((len(texts), _DIM), dtype=np.float32)
    pad_id = 0
    try:
        _p = _tok.token_to_id("[PAD]")
        pad_id = _p if _p is not None else 0
    except Exception:
        pass
    for i, t in enumerate(texts):
        enc = _tok.encode(t if t else " ")
        ids = enc.ids[:_DIM]
        mask = [1] * len(ids)
        while len(ids) < 16:
            ids.append(pad_id)
            mask.append(0)
        tt = [0] * len(ids)
        feed = {
            "input_ids": np.asarray([ids], dtype=np.int64),
            "attention_mask": np.asarray([mask], dtype=np.int64),
            "token_type_ids": np.asarray([tt], dtype=np.int64),
        }
        res = _sess.run(None, feed)
        hs = np.asarray(res[0][0], dtype=np.float32)
        if hs.ndim == 2 and hs.shape[1] == _DIM:
            am = np.asarray(mask, dtype=np.float32)[:, None]
            v = (hs * am).sum(axis=0) / max(1e-9, float(am.sum()))
        else:
            v = hs.flatten()[: _DIM]
        n = float(np.linalg.norm(v))
        if n > 1e-9:
            v = v / n
        out[i] = v
    return out


def query(text: str, k: int = 8, min_sim: float = 0.55):
    if not enabled() or _matrix is None or len(_ids) == 0:
        return []
    v = embed([(_QUERY_PREFIX + (str(text or "")).strip())[:400]])
    if v is None:
        return []
    sims = _matrix @ v[0]
    order = np.argsort(-sims)[: min(k, len(_ids))]
    out = []
    for i in order:
        s = float(sims[i])
        if s < min_sim:
            continue
        out.append((str(_ids[i]), s))
    return out


def _memo_text(row) -> str:
    b = str(row.get("body") or "").strip()
    if b[:2] in ("我：", "她：", "他："):
        b = b[2:].strip()
    return " ".join(b.split())[:180]


_SIGS_PATH = os.path.join(_DATA_DIR, "vec_sigs.json")
_sigs: dict = {}
_loaded = False


def _model_tag() -> str:
    try:
        _st = os.stat(_MODEL_ONNX)
        return "%s:%d:%d" % (os.path.basename(_MODEL_DIR), int(_st.st_mtime), int(_st.st_size))
    except Exception:
        return "model-unknown"


def _sig_of(row) -> str:
    import hashlib
    return hashlib.sha1(_memo_text(row).encode("utf-8")).hexdigest()


def _load_sigs():
    try:
        with open(_SIGS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return True, {}
    except Exception:
        return False, {}
    if not isinstance(data, dict):
        return False, {}
    if str(data.get("model") or "") != _model_tag():
        return False, {}
    sigs = data.get("sigs")
    if not isinstance(sigs, dict):
        return False, {}
    return True, {str(k): str(v) for k, v in sigs.items()}


def _load_index_locked() -> None:
    """首次使用时把 npy / ids / 签名读进内存。索引坏了或模型换了就清空，由调用方重建。"""
    global _matrix, _ids, _sigs, _loaded
    if _loaded:
        return
    ok_sigs, sigs = _load_sigs()
    rebuild = not ok_sigs
    _sigs = sigs
    if _matrix is None:
        m = None
        ids = []
        if os.path.isfile(_IDX_PATH) and not rebuild:
            try:
                ld = np.load(_IDX_PATH)
                if isinstance(ld, np.ndarray) and ld.ndim == 2 and ld.shape[1] == _DIM:
                    with open(_IDS_PATH, "r", encoding="utf-8") as f:
                        stored = json.load(f)
                    if isinstance(stored, list) and len(stored) == ld.shape[0]:
                        m = ld.astype(np.float32, copy=False)
                        ids = [str(x) for x in stored]
            except Exception:
                m = None
        if os.path.isfile(_IDX_PATH) and m is None:
            rebuild = True
        if rebuild:
            _matrix = np.zeros((0, _DIM), dtype=np.float32)
            _ids = []
            _sigs = {}
        else:
            _matrix = m if m is not None else np.zeros((0, _DIM), dtype=np.float32)
            _ids = ids
    if (
        not isinstance(_matrix, np.ndarray)
        or _matrix.ndim != 2
        or _matrix.shape[1] != _DIM
        or _matrix.shape[0] != len(_ids)
    ):
        _matrix = np.zeros((0, _DIM), dtype=np.float32)
        _ids = []
        _sigs = {}
    _loaded = True


def _embed_batched(texts):
    out = []
    for i in range(0, len(texts), 64):
        b = embed(texts[i : i + 64])
        if b is None:
            return None
        out.append(b)
    if not out:
        return None
    return np.concatenate(out, axis=0)


def _flush_locked() -> bool:
    """把内存矩阵、id 列表与内容签名落盘。返回是否成功。"""
    global _dirty, _flushed_len, _last_flush
    try:
        np.save(_IDX_PATH, _matrix)
        with open(_IDS_PATH, "w", encoding="utf-8") as f:
            json.dump(_ids, f)
        with open(_SIGS_PATH, "w", encoding="utf-8") as f:
            json.dump({"model": _model_tag(), "sigs": _sigs}, f)
        _dirty = False
        _flushed_len = len(_ids)
        _last_flush = time.time()
        return True
    except Exception:
        return False


def add_many(rows_iter) -> int:
    """把新行/改过内容的行增量写进内存矩阵，不落盘；真正落盘由 maybe_flush 节流。"""
    global _matrix, _ids, _dirty, _flushed_len, _last_flush, _sigs
    if not enabled() or not _load():
        return 0
    rows = list(rows_iter)
    if not rows:
        return 0
    cur = {}
    for r in rows:
        mid = str(r.get("id") or "")
        if mid and mid not in cur:
            cur[mid] = r
    if not cur:
        return 0
    with _lock:
        _load_index_locked()
        pos = {mid: i for i, mid in enumerate(_ids)}
        need = []
        assign = {}
        for mid, r in cur.items():
            sig = _sig_of(r)
            old = _sigs.get(mid)
            if mid not in pos:
                need.append((mid, r, sig))
            elif old is None:
                # PET3:vecsig —— 缺签名不等于最新：重算向量，成功后才提交签名
                need.append((mid, r, sig))
            elif old != sig:
                need.append((mid, r, sig))
        changed = False
        if assign:
            _sigs.update(assign)
            changed = True
        if not need:
            if changed:
                _dirty = True
            return 0
        batch = _embed_batched([_memo_text(r) for _, r, _ in need])
        if batch is None:
            if changed:
                _dirty = True
            return 0
        new_ids = []
        new_vecs = []
        for (mid, r, sig), vec in zip(need, batch):
            if mid in pos:
                _matrix[pos[mid]] = vec
            else:
                new_ids.append(mid)
                new_vecs.append(vec)
            _sigs[mid] = sig
        if new_ids:
            addm = np.asarray(new_vecs, dtype=np.float32)
            _matrix = np.concatenate([_matrix, addm], axis=0) if _matrix.shape[0] else addm
            _ids.extend(new_ids)
        _dirty = True
        return len(need)


def maybe_flush(force: bool = False) -> bool:
    """PET3:vecflush —— 增量达到 50 行或距上次落盘 ≥300 秒才写整块 npy，否则攒着。

    force=True（维护/关停）时无视节流直接写。"""
    global _dirty
    if not _dirty:
        return True
    with _lock:
        if not _dirty:
            return True
        if not force:
            now = time.time()
            if (now - _last_flush < 300.0) and (len(_ids) - _flushed_len < 50):
                return False
        return _flush_locked()


def ensure_index(rows_iter) -> tuple[int, int]:
    """增量构建向量索引。按 id + 内容签名判断：删除行剔除，改过内容的行重算向量。"""
    global _matrix, _ids, _dirty, _flushed_len, _last_flush, _sigs
    if not enabled() or not _load():
        return 0, 0
    rows = list(rows_iter)
    cur = {}
    for r in rows:
        mid = str(r.get("id") or "")
        if mid and mid not in cur:
            cur[mid] = r
    with _lock:
        _load_index_locked()
        seen = set()
        keep = []
        dropped = False
        for i, mid in enumerate(_ids):
            if mid in seen or mid not in cur:
                dropped = True
                continue
            seen.add(mid)
            old = _sigs.get(mid)
            if old is None or old != _sig_of(cur[mid]):
                # PET3:vecsig —— 缺签名或正文变了：旧向量不可信，剔除后重算
                dropped = True
                continue
            keep.append(i)
        if dropped:
            if keep:
                _matrix = _matrix[keep]
                _ids = [_ids[i] for i in keep]
            else:
                _matrix = np.zeros((0, _DIM), dtype=np.float32)
                _ids = []
            _dirty = True
        for mid in [m for m in _sigs if m not in cur]:
            del _sigs[mid]
            _dirty = True
        pos = {mid: i for i, mid in enumerate(_ids)}
        need = []
        for mid, r in cur.items():
            sig = _sig_of(r)
            if mid in pos:
                # 走到这里签名必然匹配（缺签名行已在上面剔除）
                continue
            need.append((mid, r, sig))
        if need:
            batch = _embed_batched([_memo_text(r) for _, r, _ in need])
            if batch is not None:
                addm = np.asarray(batch, dtype=np.float32)
                _matrix = np.concatenate([_matrix, addm], axis=0) if _matrix.shape[0] else addm
                _ids.extend(mid for mid, _, _ in need)
                for mid, r, sig in need:
                    _sigs[mid] = sig
                _dirty = True
        if _dirty:
            _flush_locked()
        return len(_ids), len(rows)
