import json
import math
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict

from app.core.config import get_settings
from app.core.errors import APIError
from app.schemas.chat import Intent
from app.services.compiler.extractor import ModelSettings

TOKEN_BUDGET = 12000
CONTEXT_LIMIT = 6000


class BudgetExceeded(Exception):
    pass


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Route(Output):
    intent: Intent


class Grade(Output):
    sufficient: bool
    missing: str


class Rewrite(Output):
    query: str


class Support(Output):
    supported: list[bool]


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Model:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def used(self):
        return self.prompt_tokens + self.completion_tokens

    def request(self, instruction, data, limit, schema=None):
        settings = get_settings()
        if not settings.llm_api_key:
            raise APIError(503, "MODEL_UNAVAILABLE", "未配置问答模型")
        messages = [{"role": "system", "content": instruction}, {"role": "user", "content": encode(data)}]
        body = {
            "model": ModelSettings().llm_model,
            "temperature": 0,
            "enable_thinking": False,
            "messages": messages,
        }
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__,
                    "schema": schema.model_json_schema(),
                    "strict": True,
                },
            }
        # Estimate input tokens for preflight. The provider reports actual usage after the call.
        estimated_input = math.ceil(len(encode(body).encode()) / 2)
        remaining = TOKEN_BUDGET - self.used - estimated_input - 64
        if remaining < min(64, limit):
            raise BudgetExceeded
        body["max_tokens"] = min(remaining, limit)
        return (
            settings.llm_base_url.rstrip("/") + "/chat/completions",
            {"Authorization": "Bearer " + settings.llm_api_key.get_secret_value()},
            body,
        )

    def charge(self, usage):
        self.prompt_tokens += int(usage["prompt_tokens"])
        self.completion_tokens += int(usage["completion_tokens"])

    async def decide(self, schema, instruction, data, limit=256):
        url, headers, body = self.request(instruction, data, limit, schema)
        async with httpx.AsyncClient(timeout=60) as client:
            res = await client.post(url, headers=headers, json=body)
            res.raise_for_status()
            result = res.json()
            self.charge(result["usage"])
            return schema.model_validate_json(result["choices"][0]["message"]["content"])

    async def generate(self, instruction, data):
        url, headers, body = self.request(instruction, data, 800)
        body.update(stream=True, stream_options={"include_usage": True})
        usage = None
        async with (
            httpx.AsyncClient(timeout=60) as client,
            client.stream("POST", url, headers=headers, json=body) as res,
        ):
            res.raise_for_status()
            async for line in res.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                packet = json.loads(payload)
                usage = packet.get("usage") or usage
                for choice in packet.get("choices", []):
                    delta = choice["delta"].get("content")
                    if delta:
                        yield delta
        if usage is None:
            raise APIError(502, "MODEL_UNAVAILABLE", "生成流未完整结束")
        self.charge(usage)
