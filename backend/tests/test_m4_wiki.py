import json

import psycopg
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.errors import APIError
from app.schemas.wiki import Block, Decision, Passage
from app.services.compiler import conflict
from app.services.compiler.conflict import Fact, classify
from app.services.compiler.wiki_compiler import publish
from app.services.compiler.worker import run_once
from app.services.retrieval.wiki_retriever import wiki_evidence

BASE = "/api/v1"


@pytest.fixture(autouse=True)
def isolated_queue(test_schema):
    with psycopg.connect(test_schema) as connection:
        connection.execute("SELECT id FROM ingestion_jobs WHERE status IN ('running','pending') FOR UPDATE")
        yield


async def extract_record(content):
    attr, value, scope, day = content.split("|")
    return {
        "entities": [{"name": "Gateway", "aliases": [], "entity_type": "service"}],
        "relations": [],
        "claims": [
            dict(
                subject="Gateway",
                attribute=attr,
                value=value,
                scope_condition=scope,
                effective_date=day or None,
                evidence_quote=content,
            )
        ],
    }


async def vectors(texts):
    return [[1.0] + [0.0] * 1023 for _ in texts]


class Library:
    def __init__(self, client, conn, owner):
        self.client, self.conn, self.owner = client, conn, owner
        res = client.post(BASE + "/kbs", headers=owner, json={"name": "Wiki", "enable_wiki": True})
        assert res.status_code == 201, res.text
        self.pid = res.json()["public_id"]
        self.kb = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (self.pid,)).fetchone()[0]
        self.url = f"{BASE}/kbs/{self.pid}"

    def add(self, attr, value, scope="production", day=""):
        data = "|".join([attr, value, scope, day])
        r = self.client.post(
            self.url + "/documents", headers=self.owner, files={"file": ("sample.md", data.encode())}
        )
        assert r.status_code == 201, r.text
        self.drain()
        return r.json()["public_id"]

    def drain(self):
        async def work():
            async with AsyncSession(get_engine()) as db:
                return await run_once(db, extractor=extract_record, embed=vectors)

        assert self.client.portal.call(work)
        status = self.conn.execute(
            "SELECT status,error_message FROM ingestion_jobs WHERE kb_id=%s ORDER BY id DESC", (self.kb,)
        ).fetchone()
        assert status == ("done", ""), status

    def items(self, path):
        res = self.client.get(self.url + "/" + path, headers=self.owner)
        assert res.status_code == 200, res.text
        return res.json()["items"]

    def page(self, kind="entity"):
        pid = next(p["public_id"] for p in self.items("wiki") if p["page_type"] == kind)
        res = self.client.get(BASE + "/wiki/" + pid, headers=self.owner)
        assert res.status_code == 200, res.text
        return res.json()

    def review(self, p, action="approve", headers=None):
        return self.client.post(
            f"{BASE}/proposals/{p['public_id']}/{action}",
            headers=headers or self.owner,
            json={"base_revision_id": p["base_revision_id"], "review_note": "核对过两份原文"},
        )


@pytest.fixture
def library(client, conn, accounts, embeddings):
    _, owner = accounts()
    return Library(client, conn, owner)


@pytest.fixture
def scripted(monkeypatch):
    calls = []

    async def judge(old, new):
        calls.append((old, new))
        return Decision(scope_compatible=True, verdict="temporal_supersede", reason="脚本化候选替代")

    monkeypatch.setattr(conflict, "judge", judge)
    return calls


def test_invalid_citations_rejected(library, client, conn, accounts):
    library.add("quota", "10")
    other = Library(client, conn, accounts()[1])
    other.add("private", "999")
    chunk = conn.execute("SELECT id FROM chunks WHERE kb_id=%s", (other.kb,)).fetchone()[0]
    with pytest.raises(ValidationError):
        Passage(body_md="缺锚点", citations=[])

    async def attempt():
        async with AsyncSession(get_engine()) as db, db.begin():
            page = (
                (await db.execute(text("SELECT * FROM wiki_pages WHERE kb_id=:kb"), {"kb": library.kb}))
                .mappings()
                .one()
            )
            block = Block(block_id="overview", parts=[Passage(body_md="跨库", citations=[chunk])])
            await publish(db, page, page.current_revision_id, [block], "invalid")

    with pytest.raises(APIError) as error:
        client.portal.call(attempt)
    assert error.value.status == 422 and library.page()["revision_no"] == 1


def test_wiki_source_is_bound_to_current_block_and_live_document(library, client, conn, accounts):
    doc = library.add("timeout", "10s")
    page = library.page()
    entity = conn.execute("SELECT id FROM entities WHERE kb_id=%s", (library.kb,)).fetchone()[0]
    assert page["linked_entity_id"] == entity
    block = page["blocks"][0]
    [chunk] = block["citations"]
    path = f"{BASE}/wiki/{page['public_id']}/citations/"
    params = {"block_id": block["block_id"]}
    url = path + str(chunk)
    source = client.get(url, params=params, headers=library.owner).json()
    assert (source["doc_public_id"], source["chunk_id"]) == (doc, chunk)
    assert source["content"] == "timeout|10s|production|"
    assert client.get(url, params={"block_id": "missing"}, headers=library.owner).status_code == 404
    other = Library(client, conn, accounts()[1])
    other.add("unrelated", "20s")
    foreign = other.page()["blocks"][0]["citations"][0]
    assert client.get(path + str(foreign), params=params, headers=library.owner).status_code == 404
    assert client.get(url, params=params, headers=other.owner).status_code == 403
    assert client.delete(BASE + "/documents/" + doc, headers=library.owner).status_code == 200
    assert client.get(url, params=params, headers=library.owner).status_code == 404


def test_scope_isolation_and_auto_topic(library, scripted, conn):
    library.add("timeout", "10s", "production")
    library.add("timeout", "99s", "staging")
    assert not classify(
        Fact("Gateway", "timeout", "10s", "production", None),
        Fact("Gateway", "timeout", "99s", "staging", None),
        {},
    ).scope_compatible
    assert not scripted and not library.items("proposals")
    topic = library.page("auto_topic")
    assert "10s" in topic["content_md"] and "99s" in topic["content_md"]
    assert len(topic["blocks"]) == 1 and len(topic["blocks"][0]["citations"]) == 2
    assert library.client.get(library.url + "/diagnostics", headers=library.owner).json() == {
        "orphan_entities": 0,
        "dangling_citations": 0,
        "stale_proposals": 0,
    }
    user_id = conn.execute("SELECT owner_id FROM knowledge_bases WHERE id=%s", (library.kb,)).fetchone()[0]

    async def evidence():
        return await wiki_evidence(
            user_id=user_id, kb_pids=[library.pid], query="timeout", vector=(await vectors(["q"]))[0]
        )

    hits = library.client.portal.call(evidence)
    assert {h.content for h in hits} == {"timeout|10s|production|", "timeout|99s|staging|"}


def test_dated_replacement_and_missing_date_governance(library, scripted, conn):
    library.add("timeout", "10s", day="2026-01-01")
    old = library.page()
    library.add("timeout", "20s", day="2026-02-01")
    new = library.page()
    assert new["revision_no"] == 2 and "20s" in new["content_md"] and "10s" not in new["content_md"]
    assert conn.execute(
        "SELECT embedding IS NULL FROM wiki_revisions WHERE id=%s", (old["current_revision_id"],)
    ).fetchone() == (True,)
    assert conn.execute(
        "SELECT embedding IS NOT NULL FROM wiki_revisions WHERE id=%s", (new["current_revision_id"],)
    ).fetchone() == (True,)
    library.add("timeout", "30s")
    [p] = library.items("proposals")
    assert p["status"] == "pending" and "20s" in p["diff_md"] and "30s" in p["diff_md"]
    assert {(f["side"], f["value"]) for f in p["conflict_claims"] if f["citations"]} == {
        ("existing", "20s"),
        ("incoming", "30s"),
    }
    assert library.page()["current_revision_id"] == new["current_revision_id"]
    assert library.review(p).json() == {"status": "approved"}
    assert "30s" in library.page()["content_md"] and len(scripted) == 2


def test_delete_current_restores_latest_live_predecessor(library, scripted, conn):
    library.add("timeout", "10s", day="2026-01-01")
    library.add("timeout", "20s", day="2026-02-01")
    latest = library.add("timeout", "30s", day="2026-03-01")
    library.add("timeout", "90s", "staging", day="2026-04-01")
    states = "SELECT value,status,embedding IS NOT NULL FROM atomic_claims WHERE kb_id=%s ORDER BY value"
    assert ("20s", "superseded", True) in conn.execute(states, (library.kb,)).fetchall()
    assert library.client.delete(BASE + "/documents/" + latest, headers=library.owner).status_code == 200
    library.drain()
    assert conn.execute(states, (library.kb,)).fetchall() == [
        ("10s", "superseded", True),
        ("20s", "active", True),
        ("90s", "active", True),
    ]
    body = library.page()["content_md"]
    assert "20s" in body and "90s" in body and "30s" not in body and "10s" not in body
    assert not library.items("proposals")


def test_stable_keys_no_diff_and_stale_cas(library, scripted, conn):
    library.add("timeout", "10s")
    original = library.page()
    # A new upload version containing the same paragraph reuses the content-addressed source.
    doc = conn.execute("SELECT public_id FROM documents WHERE kb_id=%s", (library.kb,)).fetchone()[0]
    response = library.client.put(
        BASE + "/documents/" + doc,
        headers=library.owner,
        files={"file": ("same.md", b"# new heading\n\ntimeout|10s|production|")},
    )
    assert response.status_code == 200
    library.drain()
    assert library.page()["blocks"] == original["blocks"]
    assert library.page()["current_revision_id"] == original["current_revision_id"]
    library.add("timeout", "20s")
    [p] = library.items("proposals")
    library.add("region", "west")
    stale = library.review(p)
    assert (stale.status_code, stale.json()["code"]) == (409, "PROPOSAL_STALE_CAS")
    pending = next(row for row in library.items("proposals") if row["status"] == "pending")
    assert library.review(pending, "reject").json() == {"status": "rejected"}
    assert "20s" not in library.page()["content_md"]


def test_zero_window_delete_and_cleanup(library, scripted, conn):
    library.add("region", "west")
    secret = library.add("quota", "7319")
    before = library.page()
    assert "7319" in before["content_md"]
    assert library.client.delete(BASE + "/documents/" + secret, headers=library.owner).status_code == 200
    assert conn.execute(
        "SELECT status FROM ingestion_jobs WHERE kb_id=%s ORDER BY id DESC", (library.kb,)
    ).fetchone() == ("pending",)
    hidden = library.page()
    assert hidden["revision_no"] == before["revision_no"] and "7319" not in json.dumps(hidden)
    library.drain()
    cleaned = library.page()
    assert cleaned["revision_no"] == before["revision_no"] + 1 and "7319" not in json.dumps(cleaned)
    assert not library.items("proposals")
    roll = library.client.post(
        f"{BASE}/wiki/{before['public_id']}/rollback/{before['revision_no']}", headers=library.owner
    )
    assert roll.status_code == 200 and "7319" not in roll.text


def test_manual_topic_and_review_permissions(library, accounts, scripted):
    library.add("timeout", "10s")
    res = library.client.post(
        library.url + "/wiki/manual-topic",
        headers=library.owner,
        json={"title": "超时", "topic_key": "timeouts", "seed_query": "timeout"},
    )
    assert res.status_code == 200 and "10s" in res.json()["content_md"]
    library.add("timeout", "20s")
    [p] = library.items("proposals")
    email, viewer = accounts()
    assert (
        library.client.post(
            library.url + "/members", headers=library.owner, json={"role": "viewer", "email": email}
        ).status_code
        == 200
    )
    assert library.review(p, headers=viewer).status_code == 403
    assert library.client.get(library.url + "/diagnostics", headers=viewer).status_code == 403
    assert library.client.get(library.url + "/wiki", headers=accounts()[1]).status_code == 403


def test_judge_releases_locks_and_rechecks_version(library, conn, monkeypatch):
    library.add("timeout", "10s")
    uploaded = library.client.post(
        library.url + "/documents",
        headers=library.owner,
        files={"file": ("new.md", b"timeout|20s|production|")},
    )
    assert uploaded.status_code == 201
    pid = uploaded.json()["public_id"]

    async def supersede_during_judgment(old, new):
        # A real second connection can lock and retire the same document while the model is in flight.
        with conn.transaction():
            row = conn.execute(
                "SELECT id FROM documents WHERE public_id=%s FOR UPDATE NOWAIT", (pid,)
            ).fetchone()
            conn.execute("UPDATE documents SET active_version_id=NULL,deleted_at=now() WHERE id=%s", row)
        return Decision(scope_compatible=True, verdict="hard_conflict", reason="不同值")

    monkeypatch.setattr(conflict, "judge", supersede_during_judgment)

    async def run():
        async with AsyncSession(get_engine()) as db:
            return await run_once(db, extractor=extract_record, embed=vectors)

    assert library.client.portal.call(run)
    assert conn.execute(
        "SELECT status FROM ingestion_jobs WHERE kb_id=%s ORDER BY id DESC LIMIT 1", (library.kb,)
    ).fetchone() == ("discarded",)
    assert not library.items("proposals") and "20s" not in library.page()["content_md"]


def test_partial_source_removal_hides_proposal_diff_and_auto_topic(library, scripted):
    library.add("timeout", "10s")
    staging = library.add("timeout", "77s", "staging")
    topic = library.page("auto_topic")["public_id"]
    library.add("timeout", "20s")
    [pending] = library.items("proposals")
    assert "77s" in json.dumps(pending)
    assert library.client.delete(BASE + "/documents/" + staging, headers=library.owner).status_code == 200
    assert "77s" not in json.dumps(library.items("proposals"))
    assert library.client.get(BASE + "/wiki/" + topic, headers=library.owner).status_code == 404
    assert library.review(pending).status_code == 409
    library.drain()
    assert [p["status"] for p in library.items("proposals")] == ["stale"]


def test_deleted_doc_canonical_name_hidden_zero_window_and_promoted_on_cleanup(
    client, conn, accounts, embeddings, scripted
):
    _, owner = accounts()
    kb_pid = client.post(
        BASE + "/kbs", headers=owner, json={"name": "MergeLeak", "enable_graph": True, "enable_wiki": True}
    ).json()["public_id"]
    kb_id = conn.execute("SELECT id FROM knowledge_bases WHERE public_id=%s", (kb_pid,)).fetchone()[0]

    async def extract_named(content):
        if "Project Phoenix" in content:
            return {
                "entities": [
                    {"name": "Project Phoenix", "aliases": [], "entity_type": "service"},
                    {"name": "Billing", "aliases": [], "entity_type": "service"},
                ],
                "relations": [
                    {
                        "src": "Project Phoenix",
                        "dst": "Billing",
                        "rel_type": "calls",
                        "evidence_quote": content,
                    }
                ],
                "claims": [
                    dict(
                        subject="Project Phoenix",
                        attribute="timeout",
                        value="10s",
                        scope_condition="production",
                        effective_date="2026-01-01",
                        evidence_quote=content,
                    )
                ],
            }
        return {
            "entities": [
                {"name": "Auth Gateway", "aliases": [], "entity_type": "service"},
                {"name": "Billing", "aliases": [], "entity_type": "service"},
            ],
            "relations": [
                {
                    "src": "Auth Gateway",
                    "dst": "Billing",
                    "rel_type": "calls",
                    "evidence_quote": content,
                }
            ],
            "claims": [
                dict(
                    subject="Auth Gateway",
                    attribute="region",
                    value="cn-west" if "cn-west" in content else "cn-east",
                    scope_condition="production",
                    effective_date=None,
                    evidence_quote=content,
                )
            ],
        }

    async def merge_vectors(texts):
        out = []
        for t in texts:
            if "Billing" in t:
                out.append([0.0, 1.0] + [0.0] * 1022)
            else:
                out.append([1.0, 0.0] + [0.0] * 1022)
        return out

    def drain():
        async def work():
            async with AsyncSession(get_engine()) as db:
                return await run_once(db, extractor=extract_named, embed=merge_vectors)

        assert client.portal.call(work)

    doc_a = client.post(
        f"{BASE}/kbs/{kb_pid}/documents",
        headers=owner,
        files={"file": ("secret.md", b"Project Phoenix calls Billing with timeout 10s.")},
    ).json()["public_id"]
    drain()
    doc_b = client.post(
        f"{BASE}/kbs/{kb_pid}/documents",
        headers=owner,
        files={"file": ("public.md", b"Auth Gateway calls Billing in region cn-east.")},
    ).json()["public_id"]
    drain()
    doc_c = client.post(
        f"{BASE}/kbs/{kb_pid}/documents",
        headers=owner,
        files={"file": ("conflict.md", b"Auth Gateway runs in region cn-west.")},
    ).json()["public_id"]
    drain()
    assert doc_b and doc_c

    entity_id = conn.execute(
        "SELECT id FROM entities WHERE kb_id=%s AND canonical_name='Project Phoenix'", (kb_id,)
    ).fetchone()[0]
    entity_page_pid = next(
        p["public_id"]
        for p in client.get(f"{BASE}/kbs/{kb_pid}/wiki", headers=owner).json()["items"]
        if p["title"] == "Project Phoenix"
    )

    # Zero-window immediately after soft-delete (before cleanup worker runs).
    assert client.delete(f"{BASE}/documents/{doc_a}", headers=owner).status_code == 200
    overview = client.get(f"{BASE}/kbs/{kb_pid}/graph/overview", headers=owner).json()
    sub = client.get(f"{BASE}/kbs/{kb_pid}/graph/subgraph?entity_id={entity_id}", headers=owner).json()
    wiki_list = client.get(f"{BASE}/kbs/{kb_pid}/wiki", headers=owner).json()["items"]
    wiki_detail = client.get(f"{BASE}/wiki/{entity_page_pid}", headers=owner).json()
    prop_list = client.get(f"{BASE}/kbs/{kb_pid}/proposals", headers=owner).json()["items"]
    assert prop_list
    for payload in (overview, sub, wiki_list, wiki_detail, prop_list):
        dumped = json.dumps(payload, ensure_ascii=False)
        assert "Project Phoenix" not in dumped
        assert "Auth Gateway" in dumped

    # After cleanup worker runs, canonical_name is permanently promoted in DB too,
    # and rolling back an older revision still sanitizes dead names out of historical blocks.
    drain()
    row = conn.execute("SELECT canonical_name, aliases FROM entities WHERE id=%s", (entity_id,)).fetchone()
    assert row == ("Auth Gateway", [])
    cleaned = client.get(f"{BASE}/wiki/{entity_page_pid}", headers=owner).json()
    assert cleaned["title"] == "Auth Gateway" and "Project Phoenix" not in json.dumps(cleaned)
    rolled = client.post(
        f"{BASE}/wiki/{entity_page_pid}/rollback/2",
        headers=owner,
        json={"base_revision_id": cleaned["current_revision_id"]},
    )
    assert rolled.status_code == 200
    assert "Project Phoenix" not in json.dumps(rolled.json(), ensure_ascii=False)
    assert "Auth Gateway" in json.dumps(rolled.json(), ensure_ascii=False)


def test_put_update_restores_superseded_predecessor(library, scripted):
    library.add("timeout", "10s", day="2026-01-01")
    newer_doc = library.add("timeout", "20s", day="2026-02-01")
    assert "20s" in library.page()["content_md"] and "10s" not in library.page()["content_md"]
    res = library.client.put(
        BASE + "/documents/" + newer_doc,
        headers=library.owner,
        files={"file": ("updated.md", b"region|west|production|")},
    )
    assert res.status_code == 200
    library.drain()
    body = library.page()["content_md"]
    assert "10s" in body and "west" in body and "20s" not in body


def test_multi_proposal_approval_rebuilds_remaining_conflicts_and_rollback_cas(library, scripted):
    library.add("timeout", "10s")
    library.add("retries", "3")
    library.add("timeout", "20s")
    library.add("retries", "5")
    library.add("timeout", "30s")
    pending = [p for p in library.items("proposals") if p["status"] == "pending"]
    assert len(pending) == 3

    p_timeout_20 = next(
        p
        for p in pending
        if any(f["side"] == "incoming" and f["value"] == "20s" for f in p["conflict_claims"])
    )
    rev_before = library.page()["current_revision_id"]
    assert library.review(p_timeout_20, "approve").json() == {"status": "approved"}

    after_page = library.page()
    assert after_page["current_revision_id"] != rev_before
    rebuilt = [p for p in library.items("proposals") if p["status"] == "pending"]
    assert len(rebuilt) == 2
    assert all(p["base_revision_id"] == after_page["current_revision_id"] for p in rebuilt)
    incoming_vals = {f["value"] for p in rebuilt for f in p["conflict_claims"] if f["side"] == "incoming"}
    assert incoming_vals == {"5", "30s"}

    # Stale rollback base_revision_id returns 409 PROPOSAL_STALE_CAS; current succeeds.
    stale_roll = library.client.post(
        f"{BASE}/wiki/{after_page['public_id']}/rollback/1",
        headers=library.owner,
        json={"base_revision_id": rev_before},
    )
    assert (stale_roll.status_code, stale_roll.json()["code"]) == (409, "PROPOSAL_STALE_CAS")
    ok_roll = library.client.post(
        f"{BASE}/wiki/{after_page['public_id']}/rollback/1",
        headers=library.owner,
        json={"base_revision_id": after_page["current_revision_id"]},
    )
    assert ok_roll.status_code == 200


def test_approve_global_scope_does_not_resurrect_superseded_scoped_claim(library, scripted):
    library.add("timeout", "10s", scope="production")
    library.add("timeout", "20s", scope="")
    [prop] = [p for p in library.items("proposals") if p["status"] == "pending"]
    assert library.review(prop, "approve").json() == {"status": "approved"}
    body_after_approve = library.page()["content_md"]
    assert "20s" in body_after_approve and "10s" not in body_after_approve
    # Subsequent unrelated document compile must also keep the superseded scoped claim inactive.
    library.add("region", "east", scope="production")
    body_after_unrelated = library.page()["content_md"]
    assert (
        "20s" in body_after_unrelated and "east" in body_after_unrelated and "10s" not in body_after_unrelated
    )


@pytest.mark.live_llm
def test_live_conflict_verdict_and_proposal(request, library):
    if request.config.getoption("markexpr").strip() != "live_llm":
        pytest.skip("实网判定请显式选择 -m live_llm")
    library.add("request_timeout", "10 seconds")
    library.add("request_timeout", "20 seconds")
    [proposal] = library.items("proposals")
    assert proposal["status"] == "pending" and "20 seconds" in proposal["diff_md"]
