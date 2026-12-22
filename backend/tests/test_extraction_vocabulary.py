import pytest

from app.schemas.extraction import ChunkExtractionResult
from app.services.compiler.extractor import select_items


def test_entity_types_and_source_labels():
    kinds = ["系统服务", "数据存储", "配置参数", "故障与错误码", "流程规范", "团队与角色"]
    schema = ChunkExtractionResult.model_json_schema()
    assert schema["$defs"]["Entity"]["properties"]["entity_type"]["enum"] == kinds
    quote = "调度服务依赖 B-tree index。"
    examples = [
        ("调度服务", "Software", "系统服务"),
        ("客户端", "software", "系统服务"),
        ("[B-tree index]", "index", "数据存储"),
        ("限制", "parameter", "配置参数"),
        ("[模型配额告警]", "系统服务", "故障与错误码"),
        ("ERR_PG_57P03", "配置参数", "故障与错误码"),
        ("复核", "process", "流程规范"),
        ("手册条款", "Runbook code", "流程规范"),
        ("安全平台组", "组织对象", "团队与角色"),
        ("qwen3.7-text-embedding-flash", "model", "系统服务"),
    ]
    fragments = ["best defense against deadlocks", "data committed before the transaction began"]
    entities = [{"name": n, "entity_type": t, "aliases": []} for n, t, _ in examples]
    entities += [{"name": n, "entity_type": "process", "aliases": []} for n in fragments]
    entities[0]["aliases"] = ["[调度器]", fragments[0]]
    items = select_items(
        {
            "entities": entities,
            "claims": [],
            "relations": [
                {
                    "src": "[调度器]",
                    "dst": "[B-tree index]",
                    "rel_type": "DEPENDS_ON",
                    "evidence_quote": quote,
                }
            ],
        },
        quote,
    )
    assert [(e.name, e.entity_type) for e in items.entities] == [(n.strip("[]"), t) for n, _, t in examples]
    assert items.entities[0].aliases == ["调度器"]
    assert len(items.rejected) == 2
    [(i, edge)] = items.relations
    assert (i, edge.src, edge.rel_type, edge.dst) == (0, "调度服务", "依赖", "B-tree index")


@pytest.mark.parametrize("negative", ["A does not have B.", "A 不支持 B。", "A doesn't support B."])
def test_negative_sentence_cannot_support_positive_facts(negative):
    positive = "A 支持 B。"
    raw = {
        "entities": [{"name": name, "entity_type": "系统服务", "aliases": []} for name in ["A", "B"]],
        "relations": [
            {"src": "A", "dst": "B", "rel_type": "supports", "evidence_quote": s}
            for s in [negative, positive]
        ],
        "claims": [
            {
                "subject": "A",
                "attribute": "功能",
                "value": "B",
                "scope_condition": "",
                "effective_date": None,
                "evidence_quote": negative,
            }
        ],
    }
    result = select_items(raw, negative + "\n" + positive)
    assert [(r.rel_type, r.evidence_quote) for _, r in result.relations] == [("支持", positive)]
    assert not result.claims
    assert [r["reason"] for r in result.rejected] == ["negated_evidence"] * 2


def test_clean_name_rejects_filenames_and_verbose_phrases():
    quote = "数据库管理员按锁顺序规范处理 40P01，Azure AI Search 支持 HNSW 索引并配置 hnsw.iterative_scan。"
    raw = {
        "entities": [
            {"name": "indexes-multicolumn.html", "entity_type": "数据存储", "aliases": []},
            {"name": "candidate search breadth", "entity_type": "配置参数", "aliases": []},
            {"name": "系统服务", "entity_type": "系统服务", "aliases": []},
            {"name": "Azure AI Search", "entity_type": "系统服务", "aliases": []},
            {"name": "HNSW 索引", "entity_type": "数据存储", "aliases": []},
            {"name": "40P01", "entity_type": "系统服务", "aliases": []},
            {"name": "hnsw.iterative_scan", "entity_type": "系统服务", "aliases": []},
            {"name": "数据库管理员", "entity_type": "其他", "aliases": []},
            {"name": "锁顺序规范", "entity_type": "其他", "aliases": []},
        ],
        "relations": [
            {
                "src": "数据库管理员",
                "dst": "40P01",
                "rel_type": "handles",
                "evidence_quote": quote,
            },
            {
                "src": "Azure AI Search",
                "dst": "HNSW 索引",
                "rel_type": "supports",
                "evidence_quote": quote,
            },
        ],
        "claims": [],
    }
    items = select_items(raw, quote)
    assert [(e.name, e.entity_type) for e in items.entities] == [
        ("Azure AI Search", "系统服务"),
        ("HNSW 索引", "数据存储"),
        ("40P01", "故障与错误码"),
        ("hnsw.iterative_scan", "配置参数"),
        ("数据库管理员", "团队与角色"),
        ("锁顺序规范", "流程规范"),
    ]
    assert len(items.rejected) == 3
    assert [(r.src, r.rel_type, r.dst) for _, r in items.relations] == [
        ("数据库管理员", "处置", "40P01"),
        ("Azure AI Search", "支持", "HNSW 索引"),
    ]
