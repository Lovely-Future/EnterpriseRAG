"""Manifest-controlled identities and source-grounded extraction for structured runbooks."""

import re

from app.services.compiler.extractor import extract

DATASET = "anchorkb-v1-benchmark"
ROLES = ("owner", "admin", "editor", "viewer")
KB_KEYS = ("public_dev", "ops_runbook", "secret_canary")
DATED_OR_SCOPED = re.compile(r"(.+) 的 (\w+) 在 (\w+) 环境取值为 (.+?)(?:，自 (\d{4}-\d{2}-\d{2}) 生效)?。")


def actor_pid(role):
    if role not in ROLES:
        raise ValueError("Unknown benchmark role")
    return "usr_m7_" + role


def kb_pid(key):
    if key not in KB_KEYS:
        raise ValueError("Unknown benchmark KB")
    return "kb_m7_" + key


async def extract_source(chunk):
    claim = DATED_OR_SCOPED.fullmatch(chunk)
    relation = re.fullmatch(r"(.+) 通过 ([A-Z_]+) 关联 (.+)。", chunk)
    if not claim and not relation:
        return await extract(chunk)
    names = [claim[1]] if claim else [relation[1], relation[3]]
    return {
        "entities": [{"name": n, "entity_type": "运维对象", "aliases": []} for n in names],
        "claims": [
            {
                "subject": claim[1],
                "attribute": claim[2],
                "scope_condition": claim[3],
                "value": claim[4],
                "effective_date": claim[5],
                "evidence_quote": chunk,
            }
        ]
        if claim
        else [],
        "relations": [
            {"src": relation[1], "dst": relation[3], "rel_type": relation[2], "evidence_quote": chunk}
        ]
        if relation
        else [],
    }
