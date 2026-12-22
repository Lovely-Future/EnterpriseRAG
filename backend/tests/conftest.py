import asyncio
import hashlib
import math
import os
import sys
from uuid import uuid4

import psycopg
import pytest
from alembic.config import Config
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy.engine import make_url

from alembic import command
from app.core.config import BACKEND, get_settings
from app.core.embeddings import get_embedder
from app.main import app


@pytest.fixture(scope="session")
def test_schema(tmp_path_factory):
    raw = os.environ.get("TEST_DATABASE_URL") or dotenv_values(BACKEND / ".env").get("TEST_DATABASE_URL")
    if not raw:
        raise pytest.UsageError("Set TEST_DATABASE_URL to an isolated database ending in _test")
    url = make_url(raw)
    if url.get_backend_name() != "postgresql" or not (url.database or "").endswith("_test") or url.query:
        raise pytest.UsageError("Require a PostgreSQL *_test URL without connection overrides")
    url = url.set(drivername="postgresql")
    name = "m1_" + uuid4().hex
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as control:
        assert control.execute("SELECT current_database()").fetchone()[0] == url.database
        control.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        control.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        try:
            dsn = url.update_query_dict({"options": f"-csearch_path={name},public"}).render_as_string(
                hide_password=False
            )
            with pytest.MonkeyPatch.context() as settings:
                settings.setenv("DATABASE_URL", dsn)
                settings.setenv("JWT_SECRET", uuid4().hex)
                settings.setenv("UPLOAD_DIR", str(tmp_path_factory.mktemp("uploads")))
                get_settings.cache_clear()
                cfg = Config(toml_file=BACKEND / "pyproject.toml")
                command.upgrade(cfg, "head")
                command.upgrade(cfg, "head")
                yield dsn
                get_settings.cache_clear()
        finally:
            control.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


@pytest.fixture
def conn(test_schema):
    with psycopg.connect(test_schema, autocommit=True) as connection:
        yield connection


@pytest.fixture
def client(test_schema):
    options = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}
    with TestClient(app, backend_options=options) as api:
        yield api
    app.dependency_overrides.clear()


@pytest.fixture
def embeddings(client):
    calls = []

    async def fake(texts):
        calls.extend(texts)
        vectors = []
        for text in texts:
            raw = hashlib.shake_256(text.encode()).digest(1024)
            norm = math.sqrt(sum((x - 128) ** 2 for x in raw))
            vectors.append([(x - 128) / norm for x in raw])
        return vectors

    app.dependency_overrides[get_embedder] = lambda: fake
    return calls


@pytest.fixture
def accounts(client):
    def create():
        email = uuid4().hex + "@example.org"
        form = {"email": email, "display_name": "测试用户", "password": "example-password"}
        res = client.post("/api/v1/auth/register", json=form)
        assert res.status_code == 201, res.text
        body = res.json()
        return email, {"Authorization": "Bearer " + body["access_token"]}

    return create
