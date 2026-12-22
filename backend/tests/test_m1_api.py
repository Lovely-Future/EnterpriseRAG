import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.core.config import get_settings
from app.core.embeddings import get_embedder
from app.core.errors import APIError
from app.main import app

BASE = "/api/v1"


def create_kb(client, user, **fields):
    response = client.post(BASE + "/kbs", headers=user, json={"name": "工程知识库", **fields})
    assert response.status_code == 201, response.text
    return response.json()["public_id"]


def upload(client, kb, user, content=b"# Guide\n\nalpha\n\nbeta\n\nalpha"):
    res = client.post(f"{BASE}/kbs/{kb}/documents", headers=user, files={"file": ("guide.md", content)})
    assert res.status_code == 201, res.text
    return res.json()


def denied(res):
    assert (res.status_code, res.json()["code"]) == (403, "FORBIDDEN_KB"), res.text


def test_schema_objects(conn):
    root = Path(__file__).resolve().parents[2]
    ddl = (root / "sql/schema_v1.sql").read_text(encoding="utf-8")
    tables = set(re.findall(r"CREATE TABLE (\w+)", ddl))
    indices = set(re.findall(r"CREATE (?:UNIQUE )?INDEX (\w+)", ddl))
    assert tables | {"alembic_version"} == {
        r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")
    }
    assert indices <= {
        r[0] for r in conn.execute("SELECT indexname FROM pg_indexes WHERE schemaname=current_schema()")
    }
    assert conn.execute("SELECT count(*) FROM live_chunks").fetchone()[0] >= 0
    assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0001_anchorkb",)


def test_auth_membership_and_roles(client, accounts, embeddings):
    owner_email, owner = accounts()
    admin_email, admin = accounts()
    editor_email, editor = accounts()
    viewer_email, viewer = accounts()
    _, outsider = accounts()
    assert (
        client.post(
            BASE + "/auth/login", json={"email": owner_email, "password": "example-password"}
        ).status_code
        == 200
    )
    assert (
        client.post(BASE + "/auth/login", json={"email": owner_email, "password": "wrong"}).status_code == 401
    )
    assert client.get(BASE + "/kbs").status_code == 401
    kb = create_kb(client, owner)
    members = f"{BASE}/kbs/{kb}/members"

    def assign(who, email, role):
        return client.post(members, headers=who, json={"email": email, "role": role})

    assert assign(owner, admin_email, "admin").status_code == 200
    assert assign(admin, editor_email, "editor").status_code == 200
    assert assign(admin, viewer_email, "viewer").status_code == 200
    denied(assign(editor, viewer_email, "admin"))
    denied(assign(admin, viewer_email, "owner"))
    denied(client.request("DELETE", members, headers=admin, json={"email": owner_email}))
    denied(client.get(members, headers=viewer))
    denied(client.delete(f"{BASE}/kbs/{kb}", headers=admin))
    denied(client.patch(f"{BASE}/kbs/{kb}", headers=editor, json={"enable_wiki": True}))
    assert client.patch(f"{BASE}/kbs/{kb}", headers=owner, json={"enable_graph": True}).status_code == 200
    doc = upload(client, kb, editor)["public_id"]
    for actor in (viewer, outsider):
        denied(client.delete(f"{BASE}/documents/{doc}", headers=actor))
        denied(client.post(f"{BASE}/kbs/{kb}/documents", headers=actor, files={"file": ("x.md", b"other")}))
    assert client.get(BASE + "/kbs", headers=outsider).json()["total"] == 0
    assert client.get(BASE + "/kbs", headers=viewer).json()["items"][0]["doc_count"] == 1
    assert client.request("DELETE", members, headers=admin, json={"email": viewer_email}).status_code == 200
    assert client.get(BASE + "/kbs", headers=viewer).json()["total"] == 0
    assert client.delete(f"{BASE}/kbs/{kb}", headers=owner).status_code == 204


def test_versions_reuse_and_duplicate(client, accounts, embeddings, conn):
    _, user = accounts()
    kb = create_kb(client, user)
    first = upload(client, kb, user)
    assert (first["new_chunks"], first["reused_chunks"], first["compile_status"]) == (2, 0, "skipped")
    pid = first["public_id"]
    endpoint = f"{BASE}/documents/{pid}"

    def put(data):
        return client.put(endpoint, headers=user, files={"file": ("guide.md", data)})

    def live():
        return conn.execute(
            """
            SELECT c.content,c.id,c.embedding::text,lc.seq_no,lc.loc_meta FROM live_chunks lc
            JOIN chunks c ON c.id=lc.chunk_id AND c.kb_id=lc.kb_id
            WHERE lc.doc_public_id=%s ORDER BY lc.seq_no
        """,
            (pid,),
        ).fetchall()

    before = live()
    assert before[0][1] == before[2][1] and before[0][4]["line_start"] != before[2][4]["line_start"]
    changed = b"# Guide\n\nalpha\n\nnew beta\n\nalpha"
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(put, [changed, changed]))
    winner, duplicate = sorted(responses, key=lambda res: res.status_code)
    assert (winner.status_code, duplicate.status_code, duplicate.json()["code"]) == (
        200,
        409,
        "DUPLICATE_FILE_HASH",
    )
    assert (winner.json()["reused_chunks"], winner.json()["new_chunks"], winner.json()["version_no"]) == (
        1,
        1,
        2,
    )
    after = live()
    assert before[0][:3] == after[0][:3] and before[1][1] != after[1][1]
    assert embeddings == ["alpha", "beta", "new beta"]
    assert (
        conn.execute(
            "SELECT count(*) FROM ingestion_jobs j JOIN documents d ON d.id=j.document_id "
            "WHERE d.public_id=%s",
            (pid,),
        ).fetchone()[0]
        == 0
    )


def test_move_delete_atomic_and_queue(client, accounts, embeddings, conn):
    _, owner = accounts()
    _, other = accounts()
    source = create_kb(client, owner, enable_graph=True)
    target = create_kb(client, owner, enable_wiki=True)
    forbidden_target = create_kb(client, other)
    doc = upload(client, source, owner)["public_id"]

    def move(kb):
        return client.post(f"{BASE}/documents/{doc}/move", headers=owner, json={"target_kb_pid": kb})

    def source_live():
        return conn.execute("SELECT count(*) FROM live_chunks WHERE doc_public_id=%s", (doc,)).fetchone()[0]

    denied(move(forbidden_target))
    assert source_live() == 3

    async def fail(_):
        raise APIError(503, "EMBEDDING_UNAVAILABLE", "试验中的模型失败")

    fake_override = app.dependency_overrides[get_embedder]
    app.dependency_overrides[get_embedder] = lambda: fail
    assert move(target).status_code == 503
    assert source_live() == 3
    assert conn.execute(
        "SELECT count(*) FROM documents d JOIN knowledge_bases k ON k.id=d.kb_id WHERE k.public_id=%s",
        (target,),
    ).fetchone() == (0,)
    app.dependency_overrides[get_embedder] = fake_override
    result = move(target)
    assert result.status_code == 200 and result.json()["job_id"] is not None
    assert source_live() == 0
    target_doc, storage = conn.execute(
        """
        SELECT d.public_id,d.storage_key FROM documents d JOIN knowledge_bases k ON d.kb_id=k.id
        WHERE k.public_id=%s AND d.deleted_at IS NULL
    """,
        (target,),
    ).fetchone()
    assert (get_settings().upload_dir / storage).read_bytes().startswith(b"# Guide")
    assert conn.execute(
        "SELECT count(*) FROM live_chunks WHERE doc_public_id=%s", (target_doc,)
    ).fetchone() == (3,)
    assert client.delete(f"{BASE}/documents/{target_doc}", headers=owner).json()["job_id"] is not None
    assert conn.execute(
        "SELECT count(*) FROM live_chunks WHERE doc_public_id=%s", (target_doc,)
    ).fetchone() == (0,)
    jobs = conn.execute(
        """SELECT j.job_type FROM ingestion_jobs j JOIN documents d ON d.id=j.document_id
                           WHERE d.public_id IN (%s,%s) ORDER BY j.id""",
        (doc, target_doc),
    ).fetchall()
    assert sorted(j[0] for j in jobs) == [
        "cleanup_deleted",
        "cleanup_deleted",
        "compile_views",
        "compile_views",
    ]


def test_upload_exceeding_size_limit_returns_413(client, accounts, embeddings, monkeypatch):
    from app import main as app_main
    from app.api.v1 import documents as doc_api

    monkeypatch.setattr(doc_api, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setattr(doc_api, "UPLOAD_CHUNK_BYTES", 256)
    _, owner = accounts()
    kb = create_kb(client, owner)
    # Hits route-level read_upload limit.
    too_big = client.post(
        f"{BASE}/kbs/{kb}/documents",
        headers=owner,
        files={"file": ("big.md", b"a" * 2048)},
    )
    assert too_big.status_code == 413 and too_big.json()["code"] == "FILE_TOO_LARGE"
    # Hits ASGI pre-spooling middleware before multipart parsing.
    monkeypatch.setattr(app_main, "MULTIPART_OVERHEAD_BYTES", 128)
    pre_spool = client.post(
        f"{BASE}/kbs/{kb}/documents",
        headers=owner,
        files={"file": ("huge.md", b"b" * 2048)},
    )
    assert pre_spool.status_code == 413 and pre_spool.json()["code"] == "FILE_TOO_LARGE"
    ok = client.post(
        f"{BASE}/kbs/{kb}/documents",
        headers=owner,
        files={"file": ("ok.md", b"# OK\n\nsmall body")},
    )
    assert ok.status_code == 201
