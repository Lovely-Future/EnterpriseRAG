from pydantic import BaseModel, Field, SecretStr

from app.schemas.common import AccountEmail, Input


class Login(Input):
    email: AccountEmail
    password: SecretStr = Field(max_length=1024)


class Register(Login):
    display_name: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=8, max_length=1024)


class UserInfo(BaseModel):
    public_id: str
    email: str
    display_name: str


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserInfo
