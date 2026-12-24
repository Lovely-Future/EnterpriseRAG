import json

import pytest

BASE = "/api/v1"


def _turn(question: str, trace_id: str = "", complete: bool = True):
    return {
        "id": 1,
        "question": question,
        "error": "",
        "answers": [
            {
                "mode": "agentic",
                "answer": "答复",
                "trace_id": trace_id,
                "chunks": [],
                "citations": [],
                "route_path": [],
                "sources": [],
                "complete": complete,
            }
        ],
    }


@pytest.fixture
def auth_headers(accounts):
    _, headers = accounts()
    return headers


@pytest.fixture
def kb_pid(client, auth_headers):
    res = client.post(
        BASE + "/kbs",
        headers=auth_headers,
        json={"name": "会话测试库", "description": "", "enable_graph": False, "enable_wiki": False},
    )
    assert res.status_code == 201
    return res.json()["public_id"]


def test_quota_and_crud(client, auth_headers, kb_pid):
    body = {
        "title": "第一条",
        "kb_pids": [kb_pid],
        "mode": "agentic",
        "paired": False,
        "other_mode": "naive",
        "turns": [_turn("问题一")],
    }
    assert client.post(BASE + "/chat/sessions", headers=auth_headers, json=body).status_code == 201

    empty = {**body, "title": "空", "turns": []}
    res = client.post(BASE + "/chat/sessions", headers=auth_headers, json=empty)
    assert res.status_code == 422

    for i in range(2, 16):
        payload = {**body, "title": f"会话{i}", "turns": [_turn(f"q{i}")]}
        assert client.post(BASE + "/chat/sessions", headers=auth_headers, json=payload).status_code == 201

    res = client.post(BASE + "/chat/sessions", headers=auth_headers, json={**body, "title": "溢出"})
    assert res.status_code == 409
    assert res.json()["code"] == "SESSION_QUOTA_EXCEEDED"

    listed = client.get(BASE + "/chat/sessions", headers=auth_headers)
    assert listed.status_code == 200
    assert listed.json()["total"] == 15

    detail = client.get(BASE + f"/chat/sessions/{listed.json()['items'][0]['public_id']}", headers=auth_headers)
    assert detail.status_code == 200
    pid = detail.json()["public_id"]
    revision = detail.json()["revision"]

    updated = client.put(
        BASE + f"/chat/sessions/{pid}",
        headers=auth_headers,
        json={
            **body,
            "title": "已改",
            "revision": revision,
            "turns": [_turn("更新")],
        },
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "已改"
    assert updated.json()["revision"] == revision + 1

    conflict = client.put(
        BASE + f"/chat/sessions/{pid}",
        headers=auth_headers,
        json={**body, "title": "冲突", "revision": revision, "turns": [_turn("x")]},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "REVISION_CONFLICT"

    assert client.delete(BASE + f"/chat/sessions/{pid}", headers=auth_headers).status_code == 204
    assert client.get(BASE + f"/chat/sessions/{pid}", headers=auth_headers).status_code == 404


def test_strip_chunks_on_storage(client, auth_headers, kb_pid, conn):
    body = {
        "title": "瘦身",
        "kb_pids": [kb_pid],
        "mode": "agentic",
        "paired": False,
        "other_mode": "naive",
        "turns": [
            {
                **_turn("q"),
                "answers": [
                    {
                        **_turn("q")["answers"][0],
                        "chunks": [
                            {
                                "ref_no": 1,
                                "chunk_id": 1,
                                "doc_public_id": "doc_x",
                                "doc_title": "t",
                                "heading_path": "",
                                "content": "secret",
                                "loc_meta": {},
                                "score": 1.0,
                            }
                        ],
                    }
                ],
            }
        ],
    }
    res = client.post(BASE + "/chat/sessions", headers=auth_headers, json=body)
    assert res.status_code == 201
    pid = res.json()["public_id"]
    raw = conn.execute(
        "SELECT payload FROM chat_sessions WHERE public_id=%s", (pid,)
    ).fetchone()[0]
    stored = raw if isinstance(raw, dict) else json.loads(raw)
    assert stored["turns"][0]["answers"][0]["chunks"] == []


def test_include_payload_list(client, auth_headers, kb_pid):
    res = client.post(
        BASE + "/chat/sessions",
        headers=auth_headers,
        json={
            "title": "列表",
            "kb_pids": [kb_pid],
            "mode": "agentic",
            "paired": False,
            "other_mode": "naive",
            "turns": [_turn("hello")],
        },
    )
    assert res.status_code == 201
    listed = client.get(BASE + "/chat/sessions?include_payload=1", headers=auth_headers)
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert "turns" in item
    assert item["turns"][0]["question"] == "hello"