import re

from sqlalchemy import text

from app.core.errors import APIError
from app.schemas.wiki import Block
from app.services.retrieval.base import RankedChunk
from app.services.retrieval.hybrid import authorized_snapshot, hydrate, or_query, reciprocal_rank_fusion

# The two-document threshold also applies between soft deletion and asynchronous cleanup.
VISIBLE_REVISION = """
    EXISTS (SELECT FROM wiki_citations anchor JOIN live_chunks live
            ON live.chunk_id=anchor.chunk_id AND live.kb_id=p.kb_id WHERE anchor.revision_id=r.id
            GROUP BY anchor.revision_id
            HAVING p.page_type<>'auto_topic' OR count(DISTINCT live.document_id)>=2)
"""


def render(title, blocks):
    if not blocks:
        return ""
    lines = ["# " + title]
    last = None
    for block in blocks:
        section = {
            "overview": "别名与类型",
            "claim": "核心属性与规范",
            "rel": "关联关系",
            "topic": "规范对比",
            "manual": "相关原文",
        }[block.block_id.split(":")[0]]
        if section != last:
            lines.extend(["", "## " + section])
            last = section
        lines.append(block.public()["body_md"])
    return "\n".join(lines)


def filter_blocks(raw, anchors):
    blocks = []
    for data in raw:
        block = Block.model_validate(data)
        parts = []
        for part in block.parts:
            ids = sorted(set(part.citations) & anchors.get(block.block_id, set()))
            if ids:
                parts.append(part.model_copy(update={"citations": ids}))
        if parts:
            blocks.append(block.model_copy(update={"parts": parts}))
    return blocks


async def live_entity_names(db, kb_id, entity_ids):
    ids = sorted({eid for eid in entity_ids if eid is not None})
    if not ids:
        return {}
    rows = await db.execute(
        text("""
        WITH target AS (
            SELECT id FROM entities WHERE kb_id=ANY(:allowed) AND id=ANY(:ids)
        ), entity_chunks AS (
            SELECT DISTINCT e_id, chunk_id FROM (
                SELECT f.subject_entity_id AS e_id, s.chunk_id
                FROM target t
                JOIN atomic_claims f ON f.subject_entity_id=t.id AND f.kb_id=ANY(:allowed)
                JOIN claim_sources s ON s.claim_id=f.id
                JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=f.kb_id
                UNION ALL
                SELECT r.src_entity_id AS e_id, s.chunk_id
                FROM target t
                JOIN relations r ON r.src_entity_id=t.id AND r.kb_id=ANY(:allowed)
                JOIN relation_sources s ON s.relation_id=r.id
                JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
                UNION ALL
                SELECT r.dst_entity_id AS e_id, s.chunk_id
                FROM target t
                JOIN relations r ON r.dst_entity_id=t.id AND r.kb_id=ANY(:allowed)
                JOIN relation_sources s ON s.relation_id=r.id
                JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
            ) u
        )
        SELECT e.id, e.canonical_name,
          CASE
            WHEN EXISTS (
              SELECT 1 FROM entity_chunks ec JOIN chunks c ON c.id=ec.chunk_id AND c.kb_id=e.kb_id
              WHERE ec.e_id=e.id AND strpos(lower(c.content),lower(e.canonical_name))>0
            ) THEN e.canonical_name
            ELSE COALESCE(
              (SELECT alias FROM unnest(e.aliases) alias
               WHERE EXISTS (
                 SELECT 1 FROM entity_chunks ec JOIN chunks c ON c.id=ec.chunk_id AND c.kb_id=e.kb_id
                 WHERE ec.e_id=e.id AND strpos(lower(c.content),lower(alias))>0
               )
               ORDER BY alias LIMIT 1),
              e.canonical_name
            )
          END AS display_name
        FROM entities e JOIN target t ON t.id=e.id
        WHERE e.kb_id=ANY(:allowed)
    """),
        {"allowed": [kb_id], "ids": ids},
    )
    return {row.id: (row.canonical_name, row.display_name) for row in rows}


def page_display_title(page_type, title, linked_entity_id, names):
    if linked_entity_id in names:
        stored, live = names[linked_entity_id]
        if stored != live:
            if page_type == "entity":
                return live
            if page_type == "auto_topic" and title.startswith(stored + " · "):
                return live + title[len(stored) :]
    return title


OVERVIEW_HEAD = re.compile(r"^- (.+?)（([^）]+)）$")
REL_ARROW = re.compile(r" → .+$")


def referenced_entity_ids(blocks, linked_entity_id=None):
    referenced = {linked_entity_id} if linked_entity_id is not None else set()
    for block in blocks:
        if block.block_id.startswith("rel:"):
            tail = block.block_id.rsplit(":", 1)[-1]
            if tail.isdigit():
                referenced.add(int(tail))
    return referenced


def sanitize_blocks(blocks, linked_entity_id, names):
    if not names:
        return blocks
    result = []
    for block in blocks:
        if block.block_id == "overview" and linked_entity_id in names:
            _, live = names[linked_entity_id]
            parts = []
            has_primary = False
            for part in block.parts:
                match = OVERVIEW_HEAD.match(part.body_md)
                if match:
                    kind = match.group(2)
                    parts.append(part.model_copy(update={"body_md": f"- {live}（{kind}）"}))
                    has_primary = True
                elif part.body_md == f"- 别名：{live}":
                    if not has_primary:
                        parts.append(part.model_copy(update={"body_md": f"- {live}"}))
                        has_primary = True
                else:
                    parts.append(part)
            if parts:
                result.append(block.model_copy(update={"parts": parts}))
            continue
        if block.block_id.startswith("rel:"):
            tail = block.block_id.rsplit(":", 1)[-1]
            if tail.isdigit() and int(tail) in names:
                _, live = names[int(tail)]
                parts = [
                    part.model_copy(update={"body_md": REL_ARROW.sub(f" → {live}", part.body_md)})
                    for part in block.parts
                ]
                result.append(block.model_copy(update={"parts": parts}))
                continue
        result.append(block)
    return result


async def sanitize_for_page(db, kb_id, linked_entity_id, blocks):
    if not blocks:
        return blocks
    names = await live_entity_names(db, kb_id, referenced_entity_ids(blocks, linked_entity_id))
    return sanitize_blocks(blocks, linked_entity_id, names)


async def revision_blocks(db, kb_id, revision_id):
    rows = await db.execute(
        text(f"""
        SELECT r.blocks_json, p.linked_entity_id, wc.block_id, array_agg(DISTINCT lc.chunk_id) AS ids
        FROM wiki_pages p JOIN wiki_revisions r ON r.wiki_page_id=p.id
        JOIN wiki_citations wc ON wc.revision_id=r.id
        JOIN live_chunks lc ON lc.chunk_id=wc.chunk_id AND lc.kb_id=p.kb_id
        WHERE p.kb_id=ANY(:allowed) AND r.id=:rev AND {VISIBLE_REVISION}
        GROUP BY r.id,p.linked_entity_id,wc.block_id
    """),
        {"allowed": [kb_id], "rev": revision_id},
    )
    anchors = {}
    raw = []
    linked_entity_id = None
    for data, entity_id, block_id, ids in rows:
        raw = data
        linked_entity_id = entity_id
        anchors[block_id] = set(ids)
    blocks = filter_blocks(raw, anchors)
    return await sanitize_for_page(db, kb_id, linked_entity_id, blocks)


async def live_ids(db, kb_id, ids):
    return set(
        await db.scalars(
            text("""
        SELECT DISTINCT c.id FROM chunks c JOIN live_chunks lc ON lc.chunk_id=c.id
          AND lc.kb_id=c.kb_id AND lc.document_id=c.document_id
        WHERE c.kb_id=ANY(:allowed) AND c.id=ANY(:ids)
    """),
            {"allowed": [kb_id], "ids": list(ids)},
        )
    )


async def detail(db, page):
    blocks = await revision_blocks(db, page.kb_id, page.current_revision_id)
    if not blocks:
        raise APIError(404, "NOT_FOUND", "页面没有活跃来源")
    revisions = (
        (
            await db.execute(
                text("""
        SELECT id,revision_no FROM wiki_revisions WHERE wiki_page_id=:id ORDER BY revision_no DESC
    """),
                {"id": page.id},
            )
        )
        .mappings()
        .all()
    )
    names = await live_entity_names(db, page.kb_id, [page.linked_entity_id])
    title = page_display_title(page.page_type, page.title, page.linked_entity_id, names)
    return {
        "public_id": page.public_id,
        "page_type": page.page_type,
        "linked_entity_id": page.linked_entity_id,
        "title": title,
        "revision_no": next(r.revision_no for r in revisions if r.id == page.current_revision_id),
        "current_revision_id": page.current_revision_id,
        "content_md": render(title, blocks),
        "blocks": [b.public() for b in blocks],
        "revisions": [dict(r) for r in revisions],
    }


async def wiki_evidence(*, user_id, kb_pids, query, vector, top_k=5):
    """Rank current Wiki revisions, then return only cited original chunks."""
    async with authorized_snapshot(user_id, set(kb_pids)) as (db, versions):
        await db.execute(text("SET LOCAL hnsw.iterative_scan=relaxed_order"))
        lanes = []
        for version in set(versions.values()):
            params = {
                "allowed": [k for k, v in versions.items() if v == version],
                "vector": vector,
                "q": or_query(query, version),
                "n": top_k,
            }
            base = f"""
                FROM wiki_pages p JOIN knowledge_bases kb ON kb.id=p.kb_id AND kb.enable_wiki
                JOIN wiki_revisions r ON r.id=p.current_revision_id AND r.wiki_page_id=p.id
                WHERE p.kb_id=ANY(:allowed) AND {VISIBLE_REVISION}
            """
            for order in [
                "AND r.embedding IS NOT NULL ORDER BY r.embedding <=> CAST(:vector AS vector)",
                "AND r.tsv @@ to_tsquery('simple',:q) "
                "ORDER BY ts_rank_cd(r.tsv,to_tsquery('simple',:q)) DESC",
            ]:
                if ":q" in order and not params["q"]:
                    continue
                rows = await db.execute(text("SELECT r.id,p.kb_id " + base + order + " LIMIT :n"), params)
                lane = {}
                for rev, kb_id in rows:
                    for block in await revision_blocks(db, kb_id, rev):
                        for chunk in block.public()["citations"]:
                            lane.setdefault(chunk, RankedChunk(chunk, 0))
                lanes.append(list(lane.values()))
        return await hydrate(db, list(versions), reciprocal_rank_fusion(*lanes)[:top_k])
