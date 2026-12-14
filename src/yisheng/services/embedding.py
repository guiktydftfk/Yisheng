"""可选的中文嵌入检索（numpy + onnxruntime + tokenizers）。

为什么"可选"：这三个包不是项目依赖（venv 里没有），
模型文件也不进仓库。没装/没配模型时，所有函数返回"不可用"，读路径退回 BM25。

启用方式：
  1. `python scripts/fetch_embed_model.py`（下载 wheel 与模型到 .tooling/）
  2. 设 `YISHENG_EMBED_DIR` 指向模型目录，`YISHENG_EMBED=1`
"""

from __future__ import annotations

import hashlib
import os
from collections import OrderedDict
from functools import lru_cache
from typing import Any

MODEL_FILES = ("model_quantized.onnx", "tokenizer.json")

# 文档向量缓存：避免每次查询都重新编码全语料（实测混合检索 p50 从 ~1s 降下来）。
# 键 = (模型目录, 语料文本哈希)。语料变了哈希就变，不会读到旧向量。
_CACHE: "OrderedDict[tuple[str, str], Any]" = OrderedDict()
_CACHE_MAX = 8


def _cache_key(model_dir: str, texts: list[str]) -> tuple[str, str]:
    digest = hashlib.sha256("\x1f".join(texts).encode("utf-8")).hexdigest()
    return (model_dir, digest)


def clear_cache() -> None:
    _CACHE.clear()


class Embedder:
    def __init__(self, model_dir: str) -> None:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        self.tokenizer = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        self.session = ort.InferenceSession(
            os.path.join(model_dir, "model_quantized.onnx"),
            providers=["CPUExecutionProvider"],
        )
        self.inputs = {item.name for item in self.session.get_inputs()}

    def encode(self, texts: list[str]) -> Any:
        batch = self.tokenizer.encode_batch(texts)
        feeds = {
            "input_ids": self.np.array([item.ids for item in batch], dtype=self.np.int64),
            "attention_mask": self.np.array([item.attention_mask for item in batch], dtype=self.np.int64),
        }
        if "token_type_ids" in self.inputs:
            feeds["token_type_ids"] = self.np.array(
                [item.type_ids for item in batch], dtype=self.np.int64
            )
        hidden = self.session.run(None, feeds)[0]
        vectors = hidden[:, 0]  # bge 用 CLS pooling
        norms = self.np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors / self.np.clip(norms, 1e-9, None)


@lru_cache(maxsize=1)
def _load(model_dir: str) -> Embedder | None:
    if not model_dir:
        return None
    if not all(os.path.exists(os.path.join(model_dir, name)) for name in MODEL_FILES):
        return None
    try:
        return Embedder(model_dir)
    except Exception:  # noqa: BLE001
        return None


def available(model_dir: str | None = None) -> bool:
    return _load(model_dir or "") is not None


def similarities(query: str, texts: list[str], model_dir: str | None = None) -> list[float] | None:
    """返回 query 与每条文本的余弦；不可用时返回 None。

    文档矩阵按 (模型目录, 语料哈希) 缓存：同一批文档重复查询只编码一次语料。
    """
    embedder = _load(model_dir or "")
    if embedder is None or not texts:
        return None
    key = _cache_key(model_dir or "", texts)
    matrix = _CACHE.get(key)
    if matrix is None:
        matrix = embedder.encode(texts)
        _CACHE[key] = matrix
        if len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    else:
        _CACHE.move_to_end(key)
    vector = embedder.encode([query])[0]
    return [float(value) for value in matrix @ vector]


__all__ = ["Embedder", "available", "clear_cache", "similarities"]
