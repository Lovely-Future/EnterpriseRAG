"""Apply explicit effective-date clauses in the benchmark runbooks through the Wiki compiler."""

from collections import defaultdict
from itertools import combinations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_engine
from app.schemas.wiki import Decision
from app.services.compiler import conflict
from app.services.compiler.wiki_compiler import as_fact, refresh_subject
from app.services.evaluation.corpus import DATED_OR_SCOPED


async def compile_dated_rules(kb):
    async def publish(decisions):
        async with AsyncSession(get_engine()) as db, db.begin():
            await db.execute(text("SELECT id FROM knowledge_bases WHERE id=:kb FOR UPDATE"), {"kb": kb})
            await db.execute(text("SELECT pg_advisory_xact_lock(:kb)"), {"kb": kb})
            rows = (
                (
                    await db.execute(
                        text("""
                SELECT c.id,c.subject_entity_id,e.canonical_name,c.attribute,c.scope_condition,c.value,
                       c.effective_date,s.evidence_quote,lc.document_id
                FROM atomic_claims c JOIN entities e ON e.id=c.subject_entity_id AND e.kb_id=c.kb_id
                JOIN claim_sources s ON s.claim_id=c.id JOIN live_chunks lc ON lc.chunk_id=s.chunk_id
                  AND lc.kb_id=c.kb_id JOIN chunks ch ON ch.id=lc.chunk_id AND ch.kb_id=lc.kb_id
                WHERE c.kb_id=ANY(:allowed) AND c.effective_date IS NOT NULL
                  AND c.status IN ('active','conflicted') AND s.evidence_quote=ch.content ORDER BY c.id
            """),
                        {"allowed": [kb]},
                    )
                )
                .mappings()
                .all()
            )
            groups = defaultdict(list)
            for row in rows:
                clause = DATED_OR_SCOPED.fullmatch(row.evidence_quote)
                if clause and clause.groups() == (
                    row.canonical_name,
                    row.attribute,
                    row.scope_condition,
                    row.value,
                    str(row.effective_date),
                ):
                    groups[row.subject_entity_id, row.attribute, row.scope_condition].append(row)
            verdicts = dict(decisions)
            targets = set()
            for group in groups.values():
                for old, new in combinations(group, 2):
                    if old.effective_date < new.effective_date and old.value != new.value:
                        verdicts[as_fact(old), as_fact(new)] = Decision(
                            verdict="temporal_supersede",
                            scope_compatible=True,
                            reason="同环境配置明确注明生效日期",
                        )
                        targets.add((new.subject_entity_id, new.document_id))
            for subject, doc in sorted(targets):
                await refresh_subject(db, kb, subject, doc=doc, decisions=verdicts)

    await conflict.with_decisions(publish, conflict.judge)
