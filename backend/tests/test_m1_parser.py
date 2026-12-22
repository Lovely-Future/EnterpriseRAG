from io import BytesIO

import pytest
from docx import Document
from reportlab.pdfgen.canvas import Canvas

from app.services.parser import parse_document


def sample_pdf(ruled):
    stream = BytesIO()
    pdf = Canvas(stream, pagesize=(600, 800))
    for row in range(27):
        labels = ["Metric", "Value", "Unit"] if row == 0 else [f"service-{row}", str(row * 7), "ms"]
        for x, label in zip([52, 255, 422], labels, strict=True):
            pdf.drawString(x, 735 - row * 18, label)
    if ruled:
        for i in range(28):
            pdf.line(46, 748 - i * 18, 560, 748 - i * 18)
        for x in [46, 244, 413, 560]:
            pdf.line(x, 748, x, 748 - 27 * 18)
    pdf.showPage()
    pdf.drawString(70, 700, "Runbook notes")
    pdf.save()
    return stream.getvalue()


@pytest.mark.parametrize("ruled", [True, False])
def test_pdf_tables_and_normalized_boxes(ruled):
    blocks = parse_document("pdf", sample_pdf(ruled))
    tables = [b for b in blocks if b.content.startswith("|")]
    assert len(tables) >= 2
    assert all("Metric" in b.content.splitlines()[0] and "Unit" in b.content.splitlines()[0] for b in tables)
    assert all(sum(f"service-{i} |" in b.content for b in tables) == 1 for i in range(1, 27))
    boxes = [b.loc_meta["bboxes"][0] for b in tables]
    assert all(b["page"] == 1 and b["page_w"] == 600 and b["page_h"] == 800 for b in boxes)
    assert boxes[0]["y1"] <= boxes[1]["y0"] + 0.001
    assert all(0 <= b["x0"] < b["x1"] <= 1 and 0 <= b["y0"] < b["y1"] <= 1 for b in boxes)
    assert any(b.content == "Runbook notes" and b.loc_meta["bboxes"][0]["page"] == 2 for b in blocks)


def test_docx_and_md_heading_paths_and_tables():
    doc = Document()
    doc.add_heading("Overview", 1)
    doc.add_heading("Timeout", 2)
    doc.add_paragraph("Production defaults")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Name"
    table.rows[0].cells[1].text = "Value"
    for i in range(25):
        cells = table.add_row().cells
        cells[0].text, cells[1].text = f"Service-{i}", str(i)
    stream = BytesIO()
    doc.save(stream)
    docx = parse_document("docx", stream.getvalue())
    markdown = "# Overview\n\n## Timeout\n\nProduction defaults\n\n| Name | Value |\n| --- | --- |\n"
    markdown += "\n".join(f"| Service-{i} | {i} |" for i in range(25))
    md = parse_document("md", markdown.encode())
    for blocks in (docx, md):
        assert len(blocks) == 3 and all(b.heading_path == "Overview > Timeout" for b in blocks)
        assert blocks[0].content == "Production defaults"
        assert all(b.content.startswith("| Name | Value |") for b in blocks[1:])
    assert docx[0].loc_meta == {"type": "docx", "para_start": 3, "para_end": 3}
    assert md[0].loc_meta == {"type": "md", "line_start": 5, "line_end": 5}


def test_pdf_upload_stores_locations_and_invalid_update_rolls_back(client, accounts, embeddings, conn):
    _, owner = accounts()
    base = "/api/v1"
    kb = client.post(base + "/kbs", headers=owner, json={"name": "解析试验"}).json()["public_id"]
    response = client.post(
        f"{base}/kbs/{kb}/documents",
        headers=owner,
        files={"file": ("metrics.pdf", sample_pdf(True), "application/pdf")},
    )
    assert response.status_code == 201, response.text
    pid = response.json()["public_id"]
    query = """
        SELECT c.content,lc.loc_meta,lc.version_id FROM live_chunks lc
        JOIN chunks c ON c.id=lc.chunk_id AND c.kb_id=lc.kb_id
        WHERE lc.doc_public_id=%s ORDER BY lc.seq_no
    """
    before = conn.execute(query, (pid,)).fetchall()
    tables = [(text, meta["bboxes"][0]) for text, meta, _ in before if text.startswith("|")]
    assert len(tables) >= 2 and all(text.startswith("| Metric | Value | Unit |") for text, _ in tables)
    assert all(
        b["page"] == 1 and 0 <= b["x0"] < b["x1"] <= 1 and 0 <= b["y0"] < b["y1"] <= 1 for _, b in tables
    )
    failed = client.put(f"{base}/documents/{pid}", headers=owner, files={"file": ("bad.pdf", b"not a PDF")})
    assert (failed.status_code, failed.json()["code"]) == (422, "VALIDATION_ERROR")
    assert conn.execute(query, (pid,)).fetchall() == before
