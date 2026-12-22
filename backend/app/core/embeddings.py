import math

import httpx

from app.core.config import get_settings
from app.core.errors import APIError


async def embed_texts(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    if not settings.llm_api_key:
        raise APIError(503, "EMBEDDING_UNAVAILABLE", "未配置嵌入服务")
    result = []
    async with httpx.AsyncClient(timeout=60) as client:
        for start in range(0, len(texts), 20):
            batch = texts[start : start + 20]
            try:
                response = await client.post(
                    settings.llm_base_url.rstrip("/") + "/embeddings",
                    headers={"Authorization": "Bearer " + settings.llm_api_key.get_secret_value()},
                    json={
                        "model": settings.embedding_model,
                        "input": batch,
                        "dimensions": settings.embedding_dim,
                    },
                )
                response.raise_for_status()
                rows = sorted(response.json()["data"], key=lambda row: row["index"])
                if [row["index"] for row in rows] != list(range(len(batch))):
                    raise ValueError("invalid embedding indices")
                vectors = [row["embedding"] for row in rows]
                if not all(len(v) == settings.embedding_dim and all(map(math.isfinite, v)) for v in vectors):
                    raise ValueError("invalid embedding vectors")
            except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
                raise APIError(502, "EMBEDDING_UNAVAILABLE", "嵌入服务调用失败") from exc
            result.extend(vectors)
    return result


def get_embedder():
    return embed_texts
