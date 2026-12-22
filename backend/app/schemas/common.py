from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Role = Literal["viewer", "editor", "admin", "owner"]
# email-validator reserves .local; preview identities still use normal password and membership checks.
AccountEmail = EmailStr | Literal["demo-admin@anchorkb.local", "demo-viewer@anchorkb.local"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int = Field(ge=1)
