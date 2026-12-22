from functools import partial
from io import BytesIO

import anyio
import pytest
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.errors import APIError
from app.services.retrieval.hybrid import or_query, retrieve
from app.services.retrieval.vector_store import PostgresVectorStore

BASE = "/api/v1"
QUERY = "请问一下，这个 ERR_PG_57P03 怎么处理呢？"
TARGET = "ERR_PG_57P03 表示数据库正在启动，请等待恢复完成。"
AXIS = [1.0] + [0.0] * 1023


async def query_vector(texts):
    return [AXIS for _ in texts]


def add_library(client, headers):
    response = client.post(BASE + "/kbs", headers=headers, json={"name": "故障手册"})
    assert response.status_code == 201, response.text
    return response.json()["public_id"]


def add_file(client, kb, headers, content, name="手册.md"):
    response = client.post(f"{BASE}/kbs/{kb}/documents", headers=headers, files={"file": (name, content)})
    assert response.status_code == 201, response.text
    return response.json()["public_id"]


@pytest.fixture
def library(client, conn, accounts):
    email, owner = accounts()
    kb = add_library(client, owner)
    user_id = conn.execute("SELECT id FROM users WHERE email=%s", (email,)).fetchone()[0]
    return kb, owner, user_id


def search(client, user_id, kb, **kwargs):
    return client.portal.call(partial(retrieve, user_id=user_id, kb_pids=[kb], query=QUERY, **kwargs))


def test_naive_and_hybrid_exact_code(client, conn, embeddings, library, accounts):
    kb, owner, user_id = library
    paragraphs = ["会议议程", "食堂菜单", "假期安排", "采购清单", "楼层导引", TARGET, TARGET]
    pid = add_file(client, kb, owner, ("# 运维\n\n" + "\n\n".join(paragraphs)).encode())
    kb_id = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (kb,)).fetchone()[0]
    conn.execute("UPDATE chunks SET embedding=%s::vector WHERE kb_id=%s", (str(AXIS), kb_id))
    conn.execute(
        "UPDATE chunks SET embedding=%s::vector WHERE kb_id=%s AND content=%s",
        (str([0, 1] + [0] * 1022), kb_id, TARGET),
    )
    # Both an inaccessible library and a deleted document have an exact lexical match.
    _, outsider = accounts()
    private = add_library(client, outsider)
    add_file(client, private, outsider, ("private " + TARGET).encode())
    dead = add_file(client, kb, owner, ("deleted " + TARGET).encode())
    assert client.delete(f"{BASE}/documents/{dead}", headers=owner).status_code == 200

    naive = search(client, user_id, kb, mode="naive", top_k=3, embed=query_vector)
    assert len(naive) == 3 and TARGET not in [hit.content for hit in naive]
    terms = or_query(QUERY, "v1").split(" | ")
    assert "请问" not in terms and "一下" not in terms and "57P03" in terms
    assert or_query("请问 | ! : * 怎么？", "v1") == ""

    reranked_texts = []

    async def rerank(query, documents, count):
        assert query == QUERY and count == 3
        assert documents.count(TARGET) == 1 and TARGET in documents[:3]
        assert set(documents) == set(paragraphs)
        selection = [(documents.index(TARGET), 0.99), (4, 0.8), (3, 0.7)]
        reranked_texts.extend(documents[index] for index, _ in selection)
        return selection

    hits = search(client, user_id, kb, mode="hybrid", top_k=3, embed=query_vector, rerank=rerank)
    first = hits[0]
    assert (first.content, first.score, first.doc_public_id, first.doc_title) == (
        TARGET,
        0.99,
        pid,
        "手册.md",
    )
    assert (first.kb_id, first.heading_path, first.loc_meta["line_start"]) == (kb_id, "运维", 13)
    assert [hit.content for hit in hits] == reranked_texts

    async def must_not_embed(_):
        pytest.fail("unauthorized request reached embedding")

    with pytest.raises(APIError) as failure:
        client.portal.call(
            partial(
                retrieve,
                user_id=user_id,
                kb_pids=[kb, private],
                mode="hybrid",
                query=QUERY,
                embed=must_not_embed,
            )
        )
    assert (failure.value.status, failure.value.code) == (403, "FORBIDDEN_KB")


def test_hnsw_transaction_setting(client, conn, embeddings, library):
    kb, owner, _ = library
    add_file(client, kb, owner, b"searchable vector")
    kb_id = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (kb,)).fetchone()[0]

    async def check():
        async with get_engine().connect() as connection:
            async with AsyncSession(bind=connection) as db:
                async with db.begin():
                    # Load the extension on this backend before reading the GUC default.
                    await db.execute(text("SELECT '[1]'::vector"))
                    initial = await db.scalar(text("SHOW hnsw.iterative_scan"))
                async with db.begin():
                    await db.execute(text("SET TRANSACTION READ ONLY"))
                    hits = await PostgresVectorStore().search(db, [kb_id], AXIS, 3)
                    assert len(hits) == 1
                    assert await db.scalar(text("SHOW hnsw.iterative_scan")) == "relaxed_order"
                async with db.begin():
                    assert await db.scalar(text("SHOW hnsw.iterative_scan")) == initial

    client.portal.call(check)


@pytest.mark.parametrize("change", ["delete", "move", "revoke"])
def test_recheck_after_remote_rerank(client, accounts, conn, embeddings, library, change):
    kb, owner, _ = library
    email, viewer = accounts()
    member_path = f"{BASE}/kbs/{kb}/members"
    assert client.post(member_path, headers=owner, json={"email": email, "role": "viewer"}).status_code == 200
    user_id = conn.execute("SELECT id FROM users WHERE email=%s", (email,)).fetchone()[0]
    pid = add_file(client, kb, owner, TARGET.encode())
    target = add_library(client, owner) if change == "move" else None

    async def mutate(query, documents, count):
        assert documents == [TARGET]

        # Call the normal HTTP mutation in another thread while provider I/O is outstanding.
        def perform():
            if change == "delete":
                return client.delete(f"{BASE}/documents/{pid}", headers=owner)
            if change == "move":
                return client.post(
                    f"{BASE}/documents/{pid}/move", headers=owner, json={"target_kb_pid": target}
                )
            return client.request("DELETE", member_path, headers=owner, json={"email": email})

        assert (await anyio.to_thread.run_sync(perform)).status_code == 200
        return [(0, 1.0)]

    def run():
        return search(client, user_id, kb, mode="hybrid", top_k=1, embed=query_vector, rerank=mutate)

    if change == "revoke":
        with pytest.raises(APIError) as failure:
            run()
        assert failure.value.status == 403
    else:
        assert run() == []


def test_original_file_authentication_and_range(client, accounts, embeddings, library):
    kb, owner, _ = library
    stream = BytesIO()
    pdf = Canvas(stream)
    pdf.drawString(72, 720, "Range test")
    pdf.save()
    data = stream.getvalue()
    pid = add_file(client, kb, owner, data, "source.pdf")
    file = f"{BASE}/documents/{pid}/file"
    assert client.get(file).status_code == 401
    email, reader = accounts()
    assert client.get(file, headers=reader).status_code == 403
    members = f"{BASE}/kbs/{kb}/members"
    for role in ("viewer", "editor", "admin"):
        assert client.post(members, headers=owner, json={"email": email, "role": role}).status_code == 200
        res = client.get(file, headers=reader)
        assert res.status_code == 200 and res.content == data
        assert res.headers["content-type"] == "application/pdf"
        assert res.headers["cache-control"] == "private, no-store"
    part = client.get(file, headers={**reader, "Range": "bytes=0-6"})
    assert part.status_code == 206 and part.content == data[:7]
    assert part.headers["content-range"] == f"bytes 0-6/{len(data)}"
    assert client.request("DELETE", members, headers=owner, json={"email": email}).status_code == 200
    assert client.get(file, headers=reader).status_code == 403
    res = client.put(f"{BASE}/documents/{pid}", headers=owner, files={"file": ("new.md", b"new version")})
    assert res.status_code == 200
    assert client.get(file, headers=owner).content == b"new version"
    assert client.delete(f"{BASE}/documents/{pid}", headers=owner).status_code == 200
    assert client.get(file, headers=owner).status_code == 404


@pytest.mark.live_llm
def test_dashscope_end_to_end(request, client, library):
    if request.config.getoption("markexpr").strip() != "live_llm":
        pytest.skip("实网测试请显式选择 -m live_llm")
    kb, owner, user_id = library
    data = "\n\n".join([TARGET, "食堂午餐供应米饭和蔬菜。", "请在前台领取会议室钥匙。"])
    pid = add_file(client, kb, owner, data.encode())
    result = search(client, user_id, kb, mode="hybrid", top_k=2)
    assert len(result) == 2
    assert result[0].doc_public_id == pid and result[0].content == TARGET
    assert result[0].score >= result[1].score
