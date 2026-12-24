"""chat_sessions table for persisted QA conversations."""

from alembic import op

revision = "0002_chat_sessions"
down_revision = "0001_anchorkb"


def upgrade():
    op.execute("""
CREATE TABLE IF NOT EXISTS chat_sessions (
    id              BIGSERIAL PRIMARY KEY,
    public_id       TEXT NOT NULL UNIQUE,
    user_id         BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title           TEXT NOT NULL DEFAULT '新对话',
    kb_pids         TEXT[] NOT NULL DEFAULT '{}',
    mode            TEXT NOT NULL CHECK (mode IN ('naive', 'hybrid', 'hybrid_wiki_graph', 'agentic')),
    paired          BOOLEAN NOT NULL DEFAULT FALSE,
    other_mode      TEXT NOT NULL CHECK (other_mode IN ('naive', 'hybrid', 'hybrid_wiki_graph', 'agentic')),
    payload         JSONB NOT NULL DEFAULT '{"turns":[]}'::jsonb,
    revision        INT NOT NULL DEFAULT 1,
    sort_key        TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_sort ON chat_sessions(user_id, sort_key DESC);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_updated ON chat_sessions(user_id, updated_at DESC);
""")


def downgrade():
    op.execute("DROP TABLE IF EXISTS chat_sessions")