def test_current_document_page_is_scoped_and_versioned(client, accounts, embeddings):
    base = "/api/v1"
    _, owner = accounts()
    email, viewer = accounts()
    _, outsider = accounts()

    def library(name):
        return client.post(base + "/kbs", headers=owner, json={"name": name}).json()["public_id"]

    kb, target = library("源库"), library("目标库")
    docs = f"{base}/kbs/{kb}/documents"
    client.post(f"{base}/kbs/{kb}/members", headers=owner, json={"email": email, "role": "viewer"})
    files = {"file": ("guide.md", "归档指南".encode())}
    first = client.post(docs, headers=owner, files=files).json()["public_id"]
    second = client.post(docs, headers=owner, files=files).json()["public_id"]
    doc = f"{base}/documents/{first}"
    assert (
        client.put(doc, headers=owner, files={"file": ("guide.md", "新版指南".encode())}).status_code == 200
    )
    page = client.get(docs + "?page=2&page_size=1", headers=viewer).json()
    assert page == {
        "page": 2,
        "page_size": 1,
        "total": 2,
        "items": [
            {
                "public_id": first,
                "title": "guide.md",
                "file_ext": "md",
                "version_no": 2,
                "parse_status": "done",
                "compile_status": "skipped",
            }
        ],
    }
    assert client.get(docs, headers=outsider).status_code == 403
    assert client.post(doc + "/move", headers=owner, json={"target_kb_pid": target}).status_code == 200
    assert [d["public_id"] for d in client.get(docs, headers=viewer).json()["items"]] == [second]
    assert client.delete(f"{base}/documents/{second}", headers=owner).status_code == 200
    assert client.get(docs, headers=viewer).json()["total"] == 0
