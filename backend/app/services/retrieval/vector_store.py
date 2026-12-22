from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.retrieval.base import RankedChunk

VECTOR_SQL = text("""
    SELECT c.id AS chunk_id, 1 - (c.embedding <=> :vector) AS score
    FROM chunks c
    WHERE c.kb_id = ANY(:allowed_kb_ids) AND c.embedding IS NOT NULL
      AND EXISTS (
          SELECT 1 FROM live_chunks lc WHERE lc.chunk_id = c.id AND lc.kb_id = c.kb_id
            AND lc.document_id = c.document_id
      )
    ORDER BY c.embedding <=> :vector
    LIMIT :limit
""").bindparams(bindparam("vector", type_=Vector(1024)))


class PostgresVectorStore:
    async def search(
        self, db: AsyncSession, allowed_kb_ids: list[int], vector: list[float], limit: int
    ) -> list[RankedChunk]:
        if not db.in_transaction():
            raise RuntimeError("Vector lookup requires an explicit transaction")
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        rows = await db.execute(
            VECTOR_SQL, {"allowed_kb_ids": allowed_kb_ids, "vector": vector, "limit": limit}
        )
        # relaxed_order can return the ANN candidates slightly out of distance order.
        return sorted(
            (RankedChunk(row.chunk_id, row.score) for row in rows), key=lambda hit: (-hit.score, hit.chunk_id)
        )
