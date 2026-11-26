"""Embedding 调用（硅基流动 OpenAI 兼容接口）。

零新依赖：只用标准库 urllib，不引 requests / numpy / sentence-transformers。
真实调用需要 backend/.env 配置 EMBEDDING_API_KEY；
未配置或调用失败时抛 EmbeddingUnavailable，由调用方降级（检索返回空、对话走兜底）。
"""
import hashlib
import json
import math
import time
import urllib.error
import urllib.request

from app.config import settings


class EmbeddingError(Exception):
    """响应格式异常、维度不符等可识别错误。"""


class EmbeddingUnavailable(EmbeddingError):
    """没有 key、网络不可达、上游 429/5xx 等，调用方应降级。"""


def _post(payload: dict) -> dict:
    request = urllib.request.Request(
        settings.EMBEDDING_BASE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.EMBEDDING_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=settings.EMBEDDING_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _embed_batch(batch: list) -> list:
    last_retry = settings.EMBEDDING_MAX_RETRIES
    for attempt in range(last_retry + 1):
        try:
            data = _post({"model": settings.EMBEDDING_MODEL, "input": batch})
            rows = sorted(data.get("data") or [], key=lambda r: r.get("index", 0))
            if len(rows) != len(batch):
                raise EmbeddingError(f"embedding 返回条数不符：期望 {len(batch)}，实际 {len(rows)}")
            vectors = [list(row.get("embedding") or []) for row in rows]
            for vector in vectors:
                if len(vector) != settings.EMBEDDING_DIM:
                    raise EmbeddingError(
                        f"向量维度不符：期望 {settings.EMBEDDING_DIM}，实际 {len(vector)}；"
                        "如更换了模型，请同步修改 EMBEDDING_DIM"
                    )
            return vectors
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < last_retry:
                time.sleep(2 ** attempt)
                continue
            raise EmbeddingUnavailable(f"embedding 接口返回 HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt < last_retry:
                time.sleep(2 ** attempt)
                continue
            raise EmbeddingUnavailable("embedding 接口不可达") from None
        except EmbeddingError:
            raise
        except (KeyError, TypeError, ValueError):
            raise EmbeddingError("embedding 响应格式异常") from None
    raise EmbeddingUnavailable("embedding 重试耗尽")


def embed_texts(texts: list, batch_size: int = 0) -> list:
    """把文本批量转成向量；任一环节失败抛 EmbeddingError，不返回半截结果。"""
    if not texts:
        return []
    if not settings.EMBEDDING_API_KEY:
        raise EmbeddingUnavailable("未配置 EMBEDDING_API_KEY")
    size = batch_size or settings.EMBEDDING_BATCH_SIZE
    vectors = []
    for start in range(0, len(texts), size):
        vectors.extend(_embed_batch(texts[start:start + size]))
    return vectors


def fake_embed_texts(texts: list, dim: int = 0) -> list:
    """确定性的占位向量，仅用于离线自测入库流程，不可用于真实检索。"""
    dim = dim or settings.EMBEDDING_DIM
    vectors = []
    for text in texts:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        values = []
        counter = 0
        while len(values) < dim:
            block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for i in range(0, len(block), 4):
                values.append(int.from_bytes(block[i:i + 4], "big") / 2 ** 32 - 0.5)
            counter += 1
        values = values[:dim]
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        vectors.append([v / norm for v in values])
    return vectors


def cosine(a: list, b: list) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0 or nb <= 0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))