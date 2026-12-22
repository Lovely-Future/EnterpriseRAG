from pydantic import BaseModel, Field, model_validator

from app.schemas.common import AccountEmail, Input, Role


class KBCreate(Input):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    enable_graph: bool = False
    enable_wiki: bool = False


class KBUpdate(Input):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    enable_graph: bool | None = None
    enable_wiki: bool | None = None

    @model_validator(mode="after")
    def reject_nulls(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("修改字段不能为空值")
        return self


class KBInfo(KBCreate):
    public_id: str
    my_role: Role
    doc_count: int


class MemberKey(Input):
    email: AccountEmail


class MemberWrite(MemberKey):
    role: Role


class MemberInfo(BaseModel):
    user_public_id: str
    email: str
    display_name: str
    role: Role
