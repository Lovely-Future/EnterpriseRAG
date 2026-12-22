from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


EntityType = Literal["系统服务", "数据存储", "配置参数", "故障与错误码", "流程规范", "团队与角色"]


class Entity(Item):
    name: str = Field(min_length=1, max_length=64)
    aliases: list[str]
    entity_type: EntityType


class Relation(Item):
    src: str
    dst: str
    rel_type: str = Field(min_length=1)
    evidence_quote: str


class Claim(Item):
    subject: str
    attribute: str = Field(min_length=1)
    value: str = Field(min_length=1)
    scope_condition: str
    effective_date: date | None
    evidence_quote: str


class ChunkExtractionResult(Item):
    relations: list[Relation] = Field(max_length=5)
    claims: list[Claim] = Field(max_length=5)
    entities: list[Entity]
