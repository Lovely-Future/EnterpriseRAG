import re
from io import BytesIO

from docx import Document as Docx
from docx.table import Table
from markdown_it import MarkdownIt

from app.services.parser.blocks import Block, markdown_row, paragraphs, table_parts


def markdown_blocks(data: bytes):
    text = data.decode("utf-8-sig")
    lines = text.splitlines()
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    headings = {}
    for index, token in enumerate(tokens):
        if token.map is None:
            continue
        start, end = token.map
        if token.type == "heading_open":
            level = int(token.tag[1:])
            headings = {n: name for n, name in headings.items() if n < level}
            headings[level] = tokens[index + 1].content
            continue
        path = " > ".join(headings.values())
        if token.type == "table_open":
            body = lines[start + 2 : end]
            for part, first, stop in table_parts(lines[start], lines[start + 1], body):
                yield Block(
                    part,
                    path,
                    {
                        "type": "md",
                        "line_start": start + 1 if first == 0 else start + 3 + first,
                        "line_end": start + 2 + stop,
                    },
                )
        elif token.type in {"paragraph_open", "fence", "code_block", "html_block"}:
            yield from paragraphs(
                "\n".join(lines[start:end]), path, {"type": "md", "line_start": start + 1, "line_end": end}
            )


def docx_blocks(data: bytes):
    doc = Docx(BytesIO(data))
    headings = {}
    for pos, item in enumerate(doc.iter_inner_content(), start=1):
        location = {"type": "docx", "para_start": pos, "para_end": pos}
        path = " > ".join(headings.values())
        if isinstance(item, Table):
            rows = [markdown_row([cell.text for cell in row.cells]) for row in item.rows]
            if rows:
                divider = markdown_row(["---"] * len(item.rows[0].cells))
                for part, _, _ in table_parts(rows[0], divider, rows[1:]):
                    yield Block(part, path, location)
        else:
            heading = re.fullmatch(r"Heading (\d+)", item.style.name)
            if heading:
                level = int(heading[1])
                headings = {n: name for n, name in headings.items() if n < level}
                headings[level] = item.text.strip()
            else:
                yield from paragraphs(item.text, path, location)
