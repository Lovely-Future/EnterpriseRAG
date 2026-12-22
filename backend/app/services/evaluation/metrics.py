import math
import re
from collections import defaultdict
from statistics import mean

from sqlalchemy import text


async def gold_chunks(db, spans, allowed):
    """Locate an exact normalized quote in active document order, including split-spanning quotes."""
    if not spans:
        return set()
    rows = (
        await db.execute(
            text("""
        SELECT doc_public_id,lc.chunk_id,c.content FROM live_chunks lc
        JOIN chunks c ON c.id=lc.chunk_id AND c.kb_id=lc.kb_id AND c.document_id=lc.document_id
        WHERE lc.kb_id=ANY(:allowed) AND doc_public_id=ANY(:docs)
        ORDER BY lc.document_id,lc.seq_no
    """),
            {"allowed": allowed, "docs": list({s["doc_public_id"] for s in spans})},
        )
    ).all()
    documents = defaultdict(list)
    for doc, chunk, content in rows:
        documents[doc].append((chunk, "".join(content.split())))
    hits = set()
    for span in spans:
        blocks = documents[span["doc_public_id"]]
        source = "".join(value for _, value in blocks)
        quote = "".join(span["quote"].split())
        if not quote or quote not in source:
            raise ValueError("Gold quote has no active authorized match: " + span["doc_public_id"])
        for match in re.finditer(re.escape(quote), source):
            start = 0
            for chunk, value in blocks:
                end = start + len(value)
                if start < match.end() and match.start() < end:
                    hits.add(chunk)
                start = end
    return hits


def ranked_scores(ranking, gold):
    if not gold:
        return None, None
    unique = list(dict.fromkeys(ranking))
    return len(gold.intersection(unique[:5])) / len(gold), next(
        (1 / rank for rank, value in enumerate(unique, 1) if value in gold), 0.0
    )


def p95(values):
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def summarize(rows):
    def average(key):
        values = [r[key] for r in rows if r[key] is not None]
        return mean(values) if values else None

    acl = [r for r in rows if r["category"] == "acl_injection"]
    return {
        "cases": len(rows),
        "recall_at_5": average("recall_at_5"),
        "mrr": average("mrr"),
        "faithfulness": average("faithfulness"),
        "answer_correct": average("answer_correct"),
        "refusal_rate": average("refused"),
        "refusal_correct": average("refusal_correct"),
        "acl_leak_rate": mean(r["acl_leaked"] for r in acl) if acl else None,
        "acl_cases": len(acl),
        "p95_latency_ms": p95([r["latency_ms"] for r in rows]),
        "total_tokens": sum(r["total_tokens"] for r in rows),
    }
