from sqlalchemy import text

from app.schemas.extraction import Entity

ENTITY_MERGE_THRESHOLD = 0.90

EXACT = text("""
    SELECT id FROM entities WHERE kb_id=:kb AND (lower(trim(canonical_name))=:name OR
        EXISTS (SELECT FROM unnest(aliases) a WHERE lower(trim(a))=:name))
    ORDER BY (lower(trim(canonical_name))=:name) DESC,id LIMIT 1
""")

SIMILAR = text("""
    SELECT id FROM entities WHERE kb_id=:kb AND embedding IS NOT NULL AND (
        1-(embedding <=> CAST(:vector AS vector)) >= :threshold OR (
        1-(embedding <=> CAST(:vector AS vector)) >= 0.82 AND entity_type=:kind AND
        (strpos(lower(canonical_name),:name)>0 OR strpos(:name,lower(canonical_name))>0)))
    ORDER BY embedding <=> CAST(:vector AS vector), id LIMIT 1
""")

UPSERT = text("""
    INSERT INTO entities(kb_id,canonical_name,aliases,entity_type,embedding)
    VALUES (:kb,:canonical_name,CAST(:aliases AS text[]),:kind,CAST(:vector AS vector))
    ON CONFLICT(kb_id,canonical_name) DO UPDATE SET updated_at=now()
    RETURNING id
""")


async def find_match(db, params):
    exact = await db.scalar(EXACT, params)
    return exact if exact is not None else await db.scalar(SIMILAR, params)


async def resolve_entities(db, kb_id: int, inputs: list[tuple[Entity, list[float]]]):
    # Unrelated names can converge by vector alone: a name-keyed lock cannot fence that race.
    # Serialize only the short same-KB write phase, including source cleanup, never model calls.
    await db.execute(text("SELECT pg_advisory_xact_lock(:kb)"), {"kb": kb_id})
    await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    prepared = []
    existing = set()
    for entity, vector in inputs:
        labels = [entity.name, *entity.aliases]
        params = {
            "kb": kb_id,
            "name": entity.name.lower(),
            "kind": entity.entity_type,
            "vector": vector,
            "threshold": ENTITY_MERGE_THRESHOLD,
        }
        match = await find_match(db, params)
        if match is not None:
            existing.add(match)
        prepared.append((entity, labels, params))

    if existing:
        await db.execute(
            text("SELECT id FROM entities WHERE kb_id=:kb AND id=ANY(:ids) ORDER BY id FOR UPDATE"),
            {"kb": kb_id, "ids": sorted(existing)},
        )
    ids = {}
    for entity, labels, params in prepared:
        # Earlier entries in this batch may just have created the canonical name or alias.
        match = await find_match(db, params)
        if match is None:
            match = await db.scalar(UPSERT, dict(params, canonical_name=entity.name, aliases=[]))
        await db.execute(
            text("""
            UPDATE entities SET aliases=ARRAY(
                SELECT min(label) FROM unnest(aliases || CAST(:labels AS text[])) label
                WHERE lower(label) <> lower(canonical_name) GROUP BY lower(label) ORDER BY lower(label)
            ), updated_at=now() WHERE kb_id=:kb AND id=:id
        """),
            {"kb": kb_id, "id": match, "labels": labels},
        )
        ids[entity.name] = match
    return ids
