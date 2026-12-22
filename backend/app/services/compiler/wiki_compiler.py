import difflib
import hashlib
import json
from collections import defaultdict

from sqlalchemy import text

from app.core.errors import APIError
from app.models.content import public_id
from app.schemas.wiki import Block, Passage
from app.services.compiler.conflict import Fact, classify
from app.services.retrieval.hybrid import or_query
from app.services.retrieval.wiki_retriever import live_ids, render, revision_blocks
from app.services.tokenizer import segment


def stale():
    return APIError(409, "PROPOSAL_STALE_CAS", "页面已更新，请按最新版本重新核对差异")


def citations(blocks):
    return {c for b in blocks for p in b.parts for c in p.citations}


async def publish(db, page, base, blocks, reason, actor=None):
    current = await db.scalar(
        text("SELECT current_revision_id FROM wiki_pages WHERE id=:id FOR UPDATE"), {"id": page.id}
    )
    if current != base:
        raise stale()
    ids = citations(blocks)
    if len({b.block_id for b in blocks}) != len(blocks) or ids != await live_ids(db, page.kb_id, ids):
        raise APIError(422, "VALIDATION_ERROR", "块键须唯一，每个引用都须指向本库活跃切片")
    payload = [b.model_dump() for b in blocks]
    previous = (
        await db.execute(
            text("SELECT blocks_json,content_md,revision_no FROM wiki_revisions WHERE id=:id"), {"id": base}
        )
    ).first()
    content = render(page.title, blocks)
    if (previous and previous.blocks_json == payload and previous.content_md == content) or (
        not previous and not blocks
    ):
        return current
    version = await db.scalar(
        text("SELECT dict_version FROM knowledge_bases WHERE id=:id"), {"id": page.kb_id}
    )
    params = {
        "page": page.id,
        "base": base,
        "number": previous.revision_no + 1 if previous else 1,
        "md": content,
        "json": json.dumps(payload, ensure_ascii=False),
        "reason": reason,
        "actor": actor,
        "words": " ".join(segment(content, version)),
        "allowed": [page.kb_id],
        "ids": sorted(ids),
    }
    rid = await db.scalar(
        text("""
        INSERT INTO wiki_revisions(wiki_page_id,revision_no,base_revision_id,content_md,blocks_json,
                                   tsv,embedding,change_reason,created_by)
        VALUES (:page,:number,:base,:md,CAST(:json AS jsonb),to_tsvector('simple',:words),
            (SELECT avg(c.embedding) FROM chunks c WHERE c.kb_id=ANY(:allowed) AND c.id=ANY(:ids)
             AND EXISTS(SELECT FROM live_chunks lc WHERE lc.chunk_id=c.id AND lc.kb_id=c.kb_id)),
            :reason,:actor) RETURNING id
    """),
        params,
    )
    anchors = [{"rev": rid, "block": b.block_id, "chunk": c} for b in blocks for c in b.public()["citations"]]
    if anchors:
        await db.execute(
            text("INSERT INTO wiki_citations(revision_id,block_id,chunk_id) VALUES(:rev,:block,:chunk)"),
            anchors,
        )
    changed = await db.scalar(
        text("""
        UPDATE wiki_pages SET current_revision_id=:rev,updated_at=now() WHERE id=:page
          AND current_revision_id IS NOT DISTINCT FROM :base RETURNING id
    """),
        dict(params, rev=rid),
    )
    if changed is None:
        raise stale()
    await db.execute(text("UPDATE wiki_revisions SET embedding=NULL WHERE id=:base"), {"base": base})
    await db.execute(
        text("""
        UPDATE wiki_proposals SET status='stale' WHERE wiki_page_id=:page AND status='pending'
          AND base_revision_id<>:rev
    """),
        {"page": page.id, "rev": rid},
    )
    return rid


async def page_for(db, kb, key, title, kind, subject=None, seed=""):
    params = {
        "kb": kb,
        "key": key,
        "title": title,
        "kind": kind,
        "subject": subject,
        "seed": seed,
        "pid": public_id("wkp"),
    }
    await db.execute(
        text("""
        INSERT INTO wiki_pages(public_id,kb_id,page_type,title,linked_entity_id,topic_key,seed_query)
        VALUES(:pid,:kb,:kind,:title,:subject,:key,:seed) ON CONFLICT(kb_id,topic_key) DO NOTHING
    """),
        params,
    )
    return (
        (
            await db.execute(
                text("SELECT * FROM wiki_pages WHERE kb_id=:kb AND topic_key=:key FOR UPDATE"), params
            )
        )
        .mappings()
        .one()
    )


CLAIMS = text("""
    SELECT c.id,c.subject_entity_id,e.canonical_name,c.attribute,c.value,c.scope_condition,
           c.effective_date,c.status,array_agg(DISTINCT s.chunk_id ORDER BY s.chunk_id) AS refs,
           array_agg(DISTINCT lc.document_id) AS docs
    FROM atomic_claims c JOIN entities e ON e.id=c.subject_entity_id AND e.kb_id=c.kb_id
    JOIN claim_sources s ON s.claim_id=c.id JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=c.kb_id
    WHERE c.kb_id=ANY(:allowed) AND c.subject_entity_id=:subject
      AND c.status IN ('active','conflicted','superseded')
    GROUP BY c.id,e.id ORDER BY lower(trim(c.attribute)),c.scope_condition,c.value,c.id
""")

EDGES = text("""
    WITH base AS (
        SELECT r.id,r.src_entity_id,r.dst_entity_id,r.rel_type,e.canonical_name,e.aliases,
            array_agg(DISTINCT s.chunk_id ORDER BY s.chunk_id) AS refs
        FROM relations r JOIN entities e ON e.id=r.dst_entity_id AND e.kb_id=r.kb_id
        JOIN relation_sources s ON s.relation_id=r.id
        JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
        WHERE r.kb_id=ANY(:allowed) AND :subject IN (r.src_entity_id,r.dst_entity_id)
        GROUP BY r.id,e.id
    ), dst_chunks AS (
        SELECT DISTINCT e_id, chunk_id FROM (
            SELECT f.subject_entity_id AS e_id, s.chunk_id
            FROM base b
            JOIN atomic_claims f ON f.subject_entity_id=b.dst_entity_id AND f.kb_id=ANY(:allowed)
            JOIN claim_sources s ON s.claim_id=f.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=f.kb_id
            UNION ALL
            SELECT r.src_entity_id AS e_id, s.chunk_id
            FROM base b
            JOIN relations r ON r.src_entity_id=b.dst_entity_id AND r.kb_id=ANY(:allowed)
            JOIN relation_sources s ON s.relation_id=r.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
            UNION ALL
            SELECT r.dst_entity_id AS e_id, s.chunk_id
            FROM base b
            JOIN relations r ON r.dst_entity_id=b.dst_entity_id AND r.kb_id=ANY(:allowed)
            JOIN relation_sources s ON s.relation_id=r.id
            JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
        ) u
    )
    SELECT b.id,b.src_entity_id,b.dst_entity_id,b.rel_type,
      CASE
        WHEN EXISTS (
          SELECT 1 FROM dst_chunks dc JOIN chunks c ON c.id=dc.chunk_id AND c.kb_id=ANY(:allowed)
          WHERE dc.e_id=b.dst_entity_id AND strpos(lower(c.content),lower(b.canonical_name))>0
        ) THEN b.canonical_name
        ELSE COALESCE(
          (SELECT alias FROM unnest(b.aliases) alias
           WHERE EXISTS (
             SELECT 1 FROM dst_chunks dc JOIN chunks c ON c.id=dc.chunk_id AND c.kb_id=ANY(:allowed)
             WHERE dc.e_id=b.dst_entity_id AND strpos(lower(c.content),lower(alias))>0
           )
           ORDER BY alias LIMIT 1),
          b.canonical_name
        )
      END AS dst_name,
      b.refs
    FROM base b ORDER BY b.rel_type,dst_name,b.id
""")


def norm(value):
    return " ".join(value.casefold().split())


def parts_for(rows):
    return [
        Passage(
            body_md="- "
            + r.attribute
            + ("（" + r.scope_condition + "）" if r.scope_condition else "")
            + "："
            + r.value
            + (f"（自 {r.effective_date} 起）" if r.effective_date else ""),
            citations=r.refs,
        )
        for r in rows
    ]


def entity_blocks(entity, claims, edges, aliases, *, display_name=None, canonical_refs=None):
    anchors = sorted({c for row in [*claims, *edges] for c in row.refs})
    if not anchors:
        return []
    sources = set(anchors)
    name = display_name or entity.canonical_name
    overview_refs = sorted(sources.intersection(canonical_refs)) if canonical_refs else []
    overview = Passage(body_md=f"- {name}（{entity.entity_type}）", citations=overview_refs or anchors)
    alias_parts = [
        Passage(body_md="- 别名：" + alias_name, citations=sorted(sources.intersection(ids)))
        for alias_name, ids in aliases
        if sources.intersection(ids)
    ]
    blocks = [Block(block_id="overview", parts=[overview, *alias_parts])]
    grouped = defaultdict(list)
    for row in claims:
        scope = hashlib.sha1(row.scope_condition.encode()).hexdigest()[:8]
        grouped[f"claim:{norm(row.attribute)}:{scope}"].append(row)
    blocks.extend(Block(block_id=key, parts=parts_for(rows)) for key, rows in grouped.items())
    for edge in edges:
        if edge.src_entity_id == entity.id:
            blocks.append(
                Block(
                    block_id=f"rel:{edge.rel_type}:{edge.dst_entity_id}",
                    parts=[Passage(body_md=f"- {edge.rel_type} → {edge.dst_name}", citations=edge.refs)],
                )
            )
    return blocks


def as_fact(row):
    return Fact(row.canonical_name, row.attribute, row.value, row.scope_condition, row.effective_date)


async def candidates(db, kb, new):
    # Rank prior claims of the same normalized attribute by vector and full text, then fuse both lanes.
    version = await db.scalar(text("SELECT dict_version FROM knowledge_bases WHERE id=:kb"), {"kb": kb})
    query = or_query(" ".join((new.canonical_name, new.attribute, new.value, new.scope_condition)), version)
    return list(
        await db.scalars(
            text("""
        WITH pool AS (
            SELECT c.id,c.embedding,c.tsv,n.embedding AS query_vec,to_tsquery('simple',:query) AS q
            FROM atomic_claims c JOIN atomic_claims n ON n.id=:new AND n.kb_id=c.kb_id
            WHERE c.kb_id=ANY(:allowed) AND c.subject_entity_id=n.subject_entity_id
              AND (c.id<n.id OR (:allow_newer AND c.id<>n.id))
              AND lower(trim(c.attribute))=lower(trim(n.attribute)) AND c.status='active'
              AND EXISTS(SELECT FROM claim_sources s JOIN live_chunks lc ON lc.chunk_id=s.chunk_id
                         AND lc.kb_id=c.kb_id WHERE s.claim_id=c.id)
        ), ranked AS (
            SELECT id,row_number() OVER(ORDER BY embedding <=> query_vec NULLS LAST,id) AS v,
                row_number() OVER(ORDER BY ts_rank_cd(tsv,q) DESC,id) AS t,tsv @@ q AS matched FROM pool
        ) SELECT id FROM ranked
          ORDER BY (1.0/(60+v)+CASE WHEN matched THEN 1.0/(60+t) ELSE 0 END) DESC,id LIMIT 5
    """),
            {"allowed": [kb], "new": new.id, "query": query, "allow_newer": new.status == "conflicted"},
        )
    )


async def set_status(db, kb, ids, status):
    if ids:
        await db.execute(
            text("""
            UPDATE atomic_claims SET status=:status, updated_at=now(),
                embedding=CASE WHEN :status='archived' THEN NULL ELSE embedding END
            WHERE kb_id=:kb AND id=ANY(:ids)
        """),
            {"kb": kb, "ids": ids, "status": status},
        )


async def propose(db, page, base, blocks, conflicts):
    if base is None:
        return
    params = {"page": page.id, "kb": page.kb_id, "base": base, "claims": conflicts}
    if await db.scalar(
        text("""
        SELECT id FROM wiki_proposals WHERE wiki_page_id=:page AND base_revision_id=:base
        AND conflict_claim_ids=CAST(:claims AS bigint[]) AND status='pending'
    """),
        params,
    ):
        return
    old = render(page.title, await revision_blocks(db, page.kb_id, base))
    new = render(page.title, blocks)
    diff = "\n".join(
        difflib.unified_diff(old.splitlines(), new.splitlines(), "当前版", "建议版", lineterm="")
    )
    await db.execute(
        text("""
        INSERT INTO wiki_proposals(public_id,kb_id,wiki_page_id,base_revision_id,proposed_content_md,
            proposed_blocks_json,diff_md,conflict_claim_ids)
        VALUES(:pid,:kb,:page,:base,:md,CAST(:blocks AS jsonb),:diff,:claims)
    """),
        dict(
            params,
            pid=public_id("prp"),
            md=new,
            blocks=json.dumps([b.model_dump() for b in blocks]),
            diff=diff,
        ),
    )


async def refresh_subject(db, kb, subject, *, doc=None, decisions=None, deleting=False, actor=None):
    params = {"allowed": [kb], "subject": subject}
    all_claims = (await db.execute(CLAIMS, params)).mappings().all()
    by_id = {r.id: r for r in all_claims}
    active = {r.id for r in all_claims if r.status == "active"}
    if deleting or doc is not None:
        occupied = {(norm(r.attribute), norm(r.scope_condition)) for r in all_claims if r.id in active}
        occupied_attrs = {norm(r.attribute) for r in all_claims if r.id in active}
        occupied_global = {
            norm(r.attribute) for r in all_claims if r.id in active and not norm(r.scope_condition)
        }
        history = sorted(
            (r for r in all_claims if r.status == "superseded"),
            key=lambda r: (r.effective_date is not None, r.effective_date, r.id),
            reverse=True,
        )
        restored = []
        for row in history:
            attr = norm(row.attribute)
            scope = norm(row.scope_condition)
            if (attr, scope) in occupied or attr in occupied_global or (not scope and attr in occupied_attrs):
                continue
            occupied.add((attr, scope))
            occupied_attrs.add(attr)
            if not scope:
                occupied_global.add(attr)
            restored.append(row.id)
        await set_status(db, kb, restored, "active")
        active.update(restored)
    conflicts = {}
    for new in sorted(all_claims, key=lambda r: (r.status == "conflicted", r.id)):
        if deleting and new.status == "conflicted" and not await candidates(db, kb, new):
            await set_status(db, kb, [new.id], "active")
            active.add(new.id)
        if deleting or decisions is None or (doc not in new.docs and new.status != "conflicted"):
            continue
        earlier = await candidates(db, kb, new)
        hard = []
        replace = []
        for cid in earlier:
            if cid not in active:
                continue
            verdict = classify(as_fact(by_id[cid]), as_fact(new), decisions).verdict
            if verdict == "hard_conflict":
                hard.append(cid)
            elif verdict == "temporal_supersede":
                replace.append(cid)
        if hard:
            await set_status(db, kb, [new.id], "conflicted")
            active.discard(new.id)
            conflicts[new.id] = hard + replace
        else:
            await set_status(db, kb, replace, "superseded")
            active.difference_update(replace)
            if new.status == "conflicted":
                await set_status(db, kb, [new.id], "active")
                active.add(new.id)
    edges = (await db.execute(EDGES, params)).mappings().all()
    rows = [r for r in all_claims if r.id in active]
    entity = (
        (
            await db.execute(
                text("SELECT * FROM entities WHERE kb_id=:kb AND id=:subject"), {"kb": kb, "subject": subject}
            )
        )
        .mappings()
        .one()
    )
    key = f"entity:{subject}"
    live_refs = list({c for r in [*all_claims, *edges] for c in r.refs})
    canonical_refs = list(
        await db.scalars(
            text("""
        SELECT c.id FROM chunks c
        WHERE c.kb_id=ANY(:allowed) AND c.id=ANY(:refs)
          AND strpos(lower(c.content),lower(:name))>0
          AND EXISTS (SELECT FROM live_chunks lc WHERE lc.kb_id=c.kb_id AND lc.chunk_id=c.id)
        ORDER BY c.id
    """),
            dict(params, refs=live_refs, name=entity.canonical_name),
        )
    )
    # An alias can originate in a retired document. Only display it with a live verbatim source.
    aliases = (
        await db.execute(
            text("""
        SELECT a.name,array_agg(c.id ORDER BY c.id) FROM unnest(CAST(:aliases AS text[])) AS a(name)
        JOIN chunks c ON strpos(lower(c.content),lower(a.name))>0
        WHERE c.kb_id=ANY(:allowed) AND c.id=ANY(:refs) AND EXISTS (
            SELECT FROM live_chunks lc WHERE lc.kb_id=c.kb_id AND lc.chunk_id=c.id)
        GROUP BY a.name ORDER BY a.name
    """),
            dict(params, aliases=entity.aliases, refs=live_refs),
        )
    ).all()
    display_name = entity.canonical_name
    renamed = False
    if not canonical_refs and aliases:
        display_name, canonical_refs = aliases[0]
        aliases = aliases[1:]
        renamed = True
        collision = await db.scalar(
            text("SELECT id FROM entities WHERE kb_id=:kb AND canonical_name=:name AND id<>:subject"),
            {"kb": kb, "name": display_name, "subject": subject},
        )
        if collision is None:
            await db.execute(
                text("""
                UPDATE entities
                SET canonical_name=:name,
                    aliases=array_remove(array_remove(aliases, :name), :old_name),
                    updated_at=now()
                WHERE kb_id=:kb AND id=:subject
            """),
                {"kb": kb, "subject": subject, "name": display_name, "old_name": entity.canonical_name},
            )
    page = await page_for(db, kb, key, display_name, "entity", subject)
    if page.title != display_name:
        await db.execute(
            text("UPDATE wiki_pages SET title=:title, updated_at=now() WHERE id=:id"),
            {"title": display_name, "id": page.id},
        )
        page = dict(page, title=display_name)
        page = type("PageRow", (), page)()
    reason = "source_cleanup" if deleting else "compile"
    rid = await publish(
        db,
        page,
        page.current_revision_id,
        entity_blocks(entity, rows, edges, aliases, display_name=display_name, canonical_refs=canonical_refs),
        reason,
        actor,
    )
    for new, old_ids in conflicts.items():
        proposed = [r for r in all_claims if r.id == new or (r.id in active and r.id not in old_ids)]
        await propose(
            db,
            page,
            rid,
            entity_blocks(
                entity, proposed, edges, aliases, display_name=display_name, canonical_refs=canonical_refs
            ),
            [new, *old_ids],
        )
    groups = defaultdict(list)
    for r in rows:
        groups[norm(r.attribute)].append(r)
    existing = set(
        await db.scalars(
            text("""
        SELECT topic_key FROM wiki_pages WHERE kb_id=:kb AND linked_entity_id=:subject
          AND page_type='auto_topic'
    """),
            {"kb": kb, "subject": subject},
        )
    )
    for attr in sorted(set(groups) | {k.split(":", 2)[2] for k in existing}):
        entries = groups[attr]
        qualifies = len({d for r in entries for d in r.docs}) >= 2
        key = f"topic:{subject}:{attr}"
        if qualifies or key in existing:
            topic_title = display_name + " · " + attr
            topic = await page_for(db, kb, key, topic_title, "auto_topic", subject)
            if topic.title != topic_title:
                await db.execute(
                    text("UPDATE wiki_pages SET title=:title, updated_at=now() WHERE id=:id"),
                    {"title": topic_title, "id": topic.id},
                )
                topic = type("PageRow", (), dict(topic, title=topic_title))()
            blocks = [Block(block_id=key, parts=parts_for(entries))] if qualifies else []
            await publish(db, topic, topic.current_revision_id, blocks, reason, actor)
    return renamed


async def manual_blocks(db, page, version):
    expr = or_query(page.seed_query, version)
    if not expr:
        return []
    rows = await db.execute(
        text("""
        SELECT c.id,c.content FROM chunks c WHERE c.kb_id=ANY(:allowed)
        AND c.tsv @@ to_tsquery('simple',:query)
        AND EXISTS (SELECT FROM live_chunks lc WHERE lc.chunk_id=c.id AND lc.kb_id=c.kb_id)
        ORDER BY ts_rank_cd(c.tsv,to_tsquery('simple',:query)) DESC,c.id LIMIT 10
    """),
        {"allowed": [page.kb_id], "query": expr},
    )
    return [
        Block(block_id=f"manual:{r.id}", parts=[Passage(body_md=r.content, citations=[r.id])]) for r in rows
    ]


async def sync_wiki(db, job, decisions):
    kb = job["kb_id"]
    deleting = job["job_type"] == "cleanup_deleted"
    params = {"kb": kb, "doc": job["document_id"], "allowed": [kb]}
    await db.execute(text("SELECT pg_advisory_xact_lock(:kb)"), params)
    await db.execute(
        text("""
        UPDATE wiki_proposals q SET status='stale' WHERE q.kb_id=:kb AND q.status='pending'
        AND EXISTS (SELECT FROM unnest(q.conflict_claim_ids) wanted
            WHERE NOT EXISTS (SELECT FROM atomic_claims c JOIN claim_sources s ON s.claim_id=c.id
              JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=c.kb_id
              WHERE c.id=wanted AND c.kb_id=ANY(:allowed) AND c.status IN ('active','conflicted')))
    """),
        params,
    )
    # Include pages anchored to retired chunks, even when cleanup already removed the last claim or edge.
    subjects = await db.scalars(
        text("""
        WITH anchors AS (SELECT c.id FROM chunks c WHERE c.kb_id=:kb AND c.document_id=:doc),
        live AS (SELECT DISTINCT lc.chunk_id FROM live_chunks lc JOIN anchors a ON a.id=lc.chunk_id
                 WHERE lc.kb_id=ANY(:allowed)),
        endpoints AS (SELECT r.src_entity_id,r.dst_entity_id FROM relations r
             JOIN relation_sources s ON s.relation_id=r.id JOIN live l ON l.chunk_id=s.chunk_id
             WHERE r.kb_id=ANY(:allowed))
        SELECT c.subject_entity_id FROM atomic_claims c JOIN claim_sources s ON s.claim_id=c.id
          JOIN live l ON l.chunk_id=s.chunk_id WHERE c.kb_id=ANY(:allowed)
        UNION SELECT src_entity_id FROM endpoints UNION SELECT dst_entity_id FROM endpoints
        UNION SELECT p.linked_entity_id FROM wiki_pages p
          JOIN wiki_citations wc ON wc.revision_id=p.current_revision_id
          JOIN anchors a ON a.id=wc.chunk_id WHERE p.kb_id=:kb AND p.linked_entity_id IS NOT NULL
        ORDER BY 1
    """),
        params,
    )
    subjects = list(subjects)
    await db.execute(
        text("""
        SELECT id FROM wiki_pages WHERE kb_id=:kb AND
          (linked_entity_id=ANY(:subjects) OR page_type='manual_topic') ORDER BY id FOR UPDATE
    """),
        dict(params, subjects=subjects),
    )
    renamed = []
    for subject in subjects:
        if await refresh_subject(
            db, kb, subject, doc=job["document_id"], decisions=decisions, deleting=deleting
        ):
            renamed.append(subject)
    if renamed:
        dependents = list(
            await db.scalars(
                text("""
                SELECT DISTINCT r.src_entity_id
                FROM relations r
                JOIN relation_sources s ON s.relation_id=r.id
                JOIN live_chunks lc ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
                WHERE r.kb_id=ANY(:allowed) AND r.dst_entity_id=ANY(:renamed)
                ORDER BY 1
            """),
                dict(params, renamed=renamed),
            )
        )
        if dependents:
            await db.execute(
                text("""
                SELECT id FROM wiki_pages WHERE kb_id=:kb AND linked_entity_id=ANY(:dependents)
                ORDER BY id FOR UPDATE
            """),
                dict(params, dependents=dependents),
            )
            for dep in dependents:
                await refresh_subject(db, kb, dep, deleting=deleting)
    manual = (
        (
            await db.execute(
                text("""
        SELECT p.*,kb.dict_version FROM wiki_pages p JOIN knowledge_bases kb ON kb.id=p.kb_id
        WHERE p.kb_id=:kb AND page_type='manual_topic' ORDER BY p.id FOR UPDATE OF p
    """),
                params,
            )
        )
        .mappings()
        .all()
    )
    for p in manual:
        await publish(
            db, p, p.current_revision_id, await manual_blocks(db, p, p.dict_version), "source_refresh"
        )
