import math

import httpx
from pydantic_settings import BaseSettings

from app.core.config import Settings, get_settings
from app.core.errors import APIError


class RerankSettings(BaseSettings):
    model_config = Settings.model_config
    rerank_model: str = "qwen3.7-text-rerank"
    rerank_base_url: str = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"


async def rerank_texts(query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
    if not documents:
        return []
    key = get_settings().llm_api_key
    if not key:
        raise APIError(503, "RERANK_UNAVAILABLE", "未配置重排服务密钥")
    config = RerankSettings()
    count = min(top_n, len(documents))
    async with httpx.AsyncClient(timeout=60) as client:
        try:
            response = await client.post(
                config.rerank_base_url,
                headers={"Authorization": "Bearer " + key.get_secret_value()},
                json={
                    "model": config.rerank_model,
                    "input": {"query": query, "documents": documents},
                    "parameters": {"top_n": count},
                },
            )
            response.raise_for_status()
            rows = response.json()["output"]["results"]
            if len(rows) != count:
                raise ValueError("unexpected rerank result count")
            results = []
            seen = set()
            for row in rows:
                index = row["index"]
                score = row["relevance_score"]
                if (
                    type(index) is not int
                    or not 0 <= index < len(documents)
                    or index in seen
                    or type(score) not in (int, float)
                    or not math.isfinite(score)
                ):
                    raise ValueError("invalid rerank result")
                seen.add(index)
                results.append((index, float(score)))
            return sorted(results, key=lambda hit: -hit[1])
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            raise APIError(502, "RERANK_UNAVAILABLE", "重排服务调用失败") from exc
