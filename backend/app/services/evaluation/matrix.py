"""Verify the manifest against the compiled and currently readable PostgreSQL views."""

from sqlalchemy import text

from app.services.compiler.extractor import predicate


async def verify_matrix(db, kb, manifest, pids):
    params = {"allowed": [kb]}
    facts = (
        await db.execute(
            text("""
        SELECT c.id,e.canonical_name,c.attribute,c.scope_condition,c.value,c.effective_date,
               c.status,lc.doc_public_id
        FROM atomic_claims c JOIN entities e ON e.id=c.subject_entity_id AND e.kb_id=c.kb_id
        JOIN claim_sources s ON s.claim_id=c.id JOIN live_chunks lc ON lc.chunk_id=s.chunk_id
            AND lc.kb_id=c.kb_id
        WHERE c.kb_id=ANY(:allowed)
    """),
            params,
        )
    ).all()
    proposals = [
        set(ids)
        for ids in await db.scalars(
            text("""
        SELECT q.conflict_claim_ids FROM wiki_proposals q JOIN wiki_pages p
          ON p.id=q.wiki_page_id AND p.kb_id=q.kb_id AND q.base_revision_id=p.current_revision_id
        WHERE q.kb_id=ANY(:allowed) AND q.status='pending'
    """),
            params,
        )
    ]

    def ids(rule, value, scope, statuses, date=None, source=None):
        matches = {
            row.id
            for row in facts
            if (row.canonical_name, row.attribute, row.scope_condition, row.value)
            == (rule["subject"], rule["attribute"], scope, value)
            and row.status in statuses
            and (date is None or str(row.effective_date) == date)
            and (source is None or (row.doc_public_id == pids[source] and row.effective_date is None))
        }
        if not matches:
            raise ValueError(f"Missing live claim for {rule['id']}: {value}, {scope}, {statuses}")
        return matches

    matrix = manifest["conflict_matrix"]
    for rule in matrix["hard_conflicts"]:
        sides = [
            ids(
                rule,
                rule["value_" + side],
                rule["scope_condition"],
                {"active", "conflicted"},
                source=rule["file_" + side],
            )
            for side in ("a", "b")
        ]
        if not any(all(group & proposal for group in sides) for proposal in proposals):
            raise ValueError("Missing current hard-conflict proposal: " + rule["id"])
    for rule in matrix["temporal_supersedes"]:
        for side, status in (("old", "superseded"), ("new", "active")):
            ids(rule, rule[side + "_value"], rule["scope_condition"], {status}, rule[side + "_date"])
    for rule in matrix["scope_isolated_non_conflicts"]:
        sides = [ids(rule, rule["value_" + s], rule["scope_" + s], {"active"}) for s in ("a", "b")]
        if any(all(group & proposal for group in sides) for proposal in proposals):
            raise ValueError("Disjoint scopes entered the same proposal: " + rule["id"])
    edges = set(
        (
            await db.execute(
                text("""
        SELECT a.canonical_name,r.rel_type,b.canonical_name,lc.doc_public_id
        FROM relations r JOIN entities a ON a.id=r.src_entity_id AND a.kb_id=r.kb_id
        JOIN entities b ON b.id=r.dst_entity_id AND b.kb_id=r.kb_id
        JOIN relation_sources s ON s.relation_id=r.id JOIN live_chunks lc
          ON lc.chunk_id=s.chunk_id AND lc.kb_id=r.kb_id
        WHERE r.kb_id=ANY(:allowed)
    """),
                params,
            )
        ).all()
    )
    for chain in manifest["two_hop_chains"]:
        for hop in (chain["hop1"], chain["hop2"]):
            if (hop["src"], predicate(hop["rel_type"]), hop["dst"], pids[hop["doc"]]) not in edges:
                raise ValueError("Missing live edge for " + chain["id"])
