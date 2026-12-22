from dataclasses import dataclass

MAX_CHARS = 1600
MAX_TABLE_ROWS = 20


@dataclass(frozen=True)
class Block:
    content: str
    heading_path: str
    loc_meta: dict


def paragraphs(content: str, headings: str, location: dict):
    value = content.strip()
    for offset in range(0, len(value), MAX_CHARS):
        yield Block(value[offset : offset + MAX_CHARS], headings, location)


def table_parts(header: str, divider: str, rows: list[str]):
    """Yield Markdown text and half-open body row indices for source locations."""
    start = 0
    lines = [header, divider]
    size = len(header) + len(divider)
    for i, row in enumerate(rows):
        if i > start and (i - start >= MAX_TABLE_ROWS or size + len(row) + 1 > MAX_CHARS):
            yield "\n".join(lines), start, i
            start = i
            lines = [header, divider]
            size = len(header) + len(divider)
        lines.append(row)
        size += len(row) + 1
    yield "\n".join(lines), start, len(rows)


def markdown_row(cells):
    values = [(cell or "").strip().replace("\n", "<br>").replace("|", "\\|") for cell in cells]
    return "| " + " | ".join(values) + " |"
