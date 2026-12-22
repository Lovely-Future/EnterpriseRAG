import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest
from conftest import test_schema as isolated_schema
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.core.embeddings import get_embedder
from app.main import app
from app.schemas.wiki import Decision
from app.services.compiler import conflict, worker
from app.services.evaluation import corpus
from app.services.parser import parse_document

ROOT = Path(__file__).resolve().parents[2]


def test_pdf_table_pages_and_normalized_highlights():
    public = ROOT / "data/corpus/public_dev"
    pdf = (public / "pgvector-and-error-codes.pdf").read_bytes()
    blocks = [b for b in parse_document("pdf", pdf) if b.content.startswith("|")]
    assert len(blocks) == 3
    assert blocks[0].content.splitlines()[0] == blocks[1].content.splitlines()[0]
    for page, block in enumerate(blocks, 1):
        box = block.loc_meta["bboxes"][0]
        assert box["page"] == page and 0 <= box["x0"] < box["x1"] <= 1 and 0 <= box["y0"] < box["y1"] <= 1
    manifest = json.loads((public.parent / "manifest.json").read_text(encoding="utf8"))
    spec = next(s for s in manifest["knowledge_bases"][0]["sources"] if s["format"] == "pdf")
    assert all(code in blocks[-1].content for code in spec["required_exact_codes"])


@pytest.fixture(scope="module")
def test_schema(tmp_path_factory):
    # The seeder intentionally refuses a shared queue with unrelated unfinished jobs.
    yield from isolated_schema.__wrapped__(tmp_path_factory)


def test_manifest_seed_twice_and_resolve_all_gold(client, embeddings, monkeypatch):
    spec = importlib.util.spec_from_file_location("seed_m7", ROOT / "scripts/seed_corpus.py")
    seeder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seeder)
    fake = app.dependency_overrides[get_embedder]()

    async def no_facts(chunk):
        return {"entities": [], "relations": [], "claims": []}

    async def decide(old, new):
        dated = new.effective_date and old.effective_date and new.effective_date > old.effective_date
        return Decision(
            verdict="supplement" if dated else "hard_conflict",
            scope_compatible=True,
            reason="确定性日期与数值对照",
        )

    async def compile_local(db, extractor):
        return await worker.run_once(db, extractor=extractor, embed=fake)

    monkeypatch.setattr(seeder, "embed_texts", fake)
    monkeypatch.setattr(corpus, "extract", no_facts)
    monkeypatch.setattr(seeder, "run_once", compile_local)
    monkeypatch.setattr(conflict, "judge", decide)

    async def snapshot():
        async with AsyncSession(get_engine()) as db:
            counts = {
                table: await db.scalar(text("SELECT count(*) FROM " + table))
                for table in (
                    "documents",
                    "document_versions",
                    "ingestion_jobs",
                    "eval_cases",
                    "wiki_proposals",
                    "relations",
                    "atomic_claims",
                )
            }
            counts["live_chunks"] = await db.scalar(text("SELECT count(DISTINCT chunk_id) FROM live_chunks"))
            docs = (
                await db.execute(
                    text("SELECT DISTINCT doc_title,loc_meta->>'source_filename' FROM live_chunks")
                )
            ).all()
            expected_titles = {
                source["title"]: Path(source["file"]).name
                for kb in manifest["knowledge_bases"]
                for source in kb["sources"]
            }
            assert len(docs) == len(expected_titles) == 75 and dict(docs) == expected_titles
            counts["index_only"] = await db.scalar(
                text("""
                SELECT count(*) FROM documents d JOIN document_versions v ON v.id=d.active_version_id
                WHERE v.compile_status='skipped'
            """)
            )
            return counts

    manifest = json.loads((ROOT / "data/corpus/manifest.json").read_text(encoding="utf8"))
    client.portal.call(seeder.seed, None)
    initial = client.portal.call(snapshot)
    assert initial["eval_cases"] == 100 and initial["documents"] == 75
    assert 1000 <= initial["live_chunks"] <= 1350 and initial["index_only"] == 0
    client.portal.call(seeder.seed, None)
    assert client.portal.call(snapshot) == initial

    # Baseline upgrade: skipped versions enqueue compile_views and updated gold spans migrate in place.
    async def simulate_baseline_state():
        async with AsyncSession(get_engine()) as db, db.begin():
            await db.execute(
                text("""
                    UPDATE document_versions SET compile_status='skipped'
                    WHERE id IN (SELECT active_version_id FROM documents ORDER BY id LIMIT 2)
                """)
            )
            await db.execute(
                text("""
                    UPDATE eval_cases SET gold_spans_json='[]'::jsonb
                    WHERE id=(SELECT id FROM eval_cases ORDER BY id LIMIT 1)
                """)
            )

    client.portal.call(simulate_baseline_state)
    client.portal.call(seeder.seed, None)
    upgraded = client.portal.call(snapshot)
    assert upgraded["index_only"] == 0 and upgraded["documents"] == 75
    client.portal.call(seeder.seed, None)
    assert client.portal.call(snapshot) == upgraded

    rows = json.loads((ROOT / "data/evals/cases.json").read_text(encoding="utf8"))
    assert Counter(r["category"] for r in rows) == manifest["eval_dataset_spec"]["category_counts"]
    assert Counter(r["split"] for r in rows) == manifest["eval_dataset_spec"]["splits"]
    assert len({r["query"] for r in rows}) == len(rows)


def test_seed_crlf_normalization_keeps_single_baseline_rule():
    spec = importlib.util.spec_from_file_location("seed_norm", ROOT / "scripts/seed_corpus.py")
    seeder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seeder)
    for rel in ("ops_runbook/auth-oncall.md", "ops_runbook/runbook-dba-failover.md"):
        path = ROOT / "data/corpus" / rel
        lf = seeder.normalize_source_bytes(path, path.read_bytes())
        crlf = lf.replace(b"\n", b"\r\n")
        normalized = seeder.normalize_source_bytes(path, crlf)
        assert normalized == lf
        baseline = seeder.baseline_markdown_bytes(normalized).decode()
        assert baseline.count("，自 ") == 1
        assert len(baseline) < len(normalized.decode())
