from datetime import datetime

from pydantic import BaseModel

from app.schemas.common import Input


class MoveDocument(Input):
    target_kb_pid: str


class DocumentInfo(BaseModel):
    public_id: str
    title: str
    file_ext: str
    version_no: int
    file_size: int | None = None
    parse_status: str
    compile_status: str
    updated_at: datetime | None = None


class DocumentReady(BaseModel):
    public_id: str
    version_no: int
    reused_chunks: int
    new_chunks: int
    parse_status: str
    compile_status: str


class ChangeResult(BaseModel):
    ok: bool = True
    job_id: int | None
