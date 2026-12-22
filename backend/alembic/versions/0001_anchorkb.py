"""Install the versioned PostgreSQL schema, indexes and live_chunks view."""

from pathlib import Path

from alembic import op

revision = "0001_anchorkb"
down_revision = None


def upgrade():
    ddl = Path(__file__).resolve().parents[3] / "sql/schema_v1.sql"
    op.execute(ddl.read_text(encoding="utf-8"))


def downgrade():
    op.execute("DROP VIEW live_chunks")
    op.execute("ALTER TABLE wiki_pages DROP CONSTRAINT fk_wiki_pages_current_revision")
    op.execute("ALTER TABLE documents DROP CONSTRAINT fk_documents_active_version")
    for name in (
        "eval_results",
        "eval_runs",
        "eval_cases",
        "eval_datasets",
        "audit_logs",
        "query_traces",
        "ingestion_jobs",
        "wiki_proposals",
        "wiki_citations",
        "wiki_revisions",
        "wiki_pages",
        "claim_sources",
        "atomic_claims",
        "relation_sources",
        "relations",
        "entities",
        "version_chunks",
        "chunks",
        "document_versions",
        "documents",
        "kb_members",
        "knowledge_bases",
        "users",
    ):
        op.execute(f"DROP TABLE {name}")
