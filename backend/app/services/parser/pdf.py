from collections import defaultdict
from io import BytesIO
from itertools import pairwise

import pdfplumber

from app.services.parser.blocks import Block, markdown_row, paragraphs, table_parts


def loc(page, box):
    x, top, right, bottom = box
    left, origin, _, _ = page.bbox
    return {
        "type": "pdf",
        "bboxes": [
            {
                "page": page.page_number,
                "x0": (x - left) / page.width,
                "y0": (top - origin) / page.height,
                "x1": (right - left) / page.width,
                "y1": (bottom - origin) / page.height,
                "page_w": page.width,
                "page_h": page.height,
            }
        ],
    }


def sparse_tables(page):
    # A table with just top/header/bottom rules can look like one tall cell to the line detector.
    spans = defaultdict(list)
    for edge in page.horizontal_edges:
        spans[round(edge["x0"], 1), round(edge["x1"], 1)].append(edge)
    for rules in spans.values():
        if len(rules) != 3:
            continue
        top, header, bottom = sorted(rule["top"] for rule in rules)
        left, right = rules[0]["x0"], rules[0]["x1"]
        dividers = sorted(
            {
                edge["x0"]
                for edge in page.vertical_edges
                if left + 1 < edge["x0"] < right - 1
                and abs(edge["top"] - top) < 1
                and abs(edge["bottom"] - bottom) < 1
            }
        )
        if not dividers or not top < header < bottom:
            continue
        first_cells = page.crop((left, header, dividers[0], bottom)).extract_text_lines()
        if len(first_cells) < 2:
            continue
        breaks = [(a["bottom"] + b["top"]) / 2 for a, b in pairwise(first_cells)]
        table = page.crop((left, top, right, bottom)).find_table(
            {
                "vertical_strategy": "explicit",
                "explicit_vertical_lines": [left, *dividers, right],
                "horizontal_strategy": "explicit",
                "explicit_horizontal_lines": [top, header, *breaks, bottom],
                "snap_tolerance": 0.3,
            }
        )
        if table is not None:
            yield table


def page_tables(page):
    ruled = page.find_tables()
    for recovered in sparse_tables(page):
        left, top, right, bottom = recovered.bbox
        ruled = [
            t
            for t in ruled
            if not (
                left - 1 <= t.bbox[0]
                and top - 1 <= t.bbox[1]
                and t.bbox[2] <= right + 1
                and t.bbox[3] <= bottom + 1
            )
        ]
        ruled.append(recovered)
    if ruled:
        return ruled
    # Without borders, require repeated column alignment in at least three text rows.
    candidates = page.find_tables(
        {"vertical_strategy": "text", "horizontal_strategy": "text", "min_words_vertical": 3}
    )
    return [t for t in candidates if sum(sum(bool(cell) for cell in row) >= 2 for row in t.extract()) >= 3]


def pdf_blocks(data: bytes):
    with pdfplumber.open(BytesIO(data)) as doc:
        for page in doc.pages:
            tables = page_tables(page)
            boxes = []
            ordered = []
            for table in tables:
                rows = [(r, geo.bbox) for r, geo in zip(table.extract(), table.rows, strict=True) if any(r)]
                if len(rows) < 2 or len(rows[0][0]) < 2:
                    continue
                boxes.append(table.bbox)
                header = markdown_row(rows[0][0])
                divider = markdown_row(["---"] * len(rows[0][0]))
                for part, first, stop in table_parts(header, divider, [markdown_row(r) for r, _ in rows[1:]]):
                    box = (
                        table.bbox[0],
                        rows[first + 1 if first else 0][1][1],
                        table.bbox[2],
                        rows[stop][1][3],
                    )
                    ordered.append((box[1], box[0], Block(part, "", loc(page, box))))

            # Exclude characters already represented by a table, including tables beside prose.
            def outside_tables(obj, regions=boxes):
                if obj["object_type"] != "char":
                    return True
                x = (obj["x0"] + obj["x1"]) / 2
                y = (obj["top"] + obj["bottom"]) / 2
                return not any(
                    left <= x <= right and top <= y <= bottom for left, top, right, bottom in regions
                )

            for line in page.filter(outside_tables).extract_text_lines(return_chars=False):
                box = (line["x0"], line["top"], line["x1"], line["bottom"])
                for block in paragraphs(line["text"], "", loc(page, box)):
                    ordered.append((box[1], box[0], block))
            for _, _, block in sorted(ordered, key=lambda item: item[:2]):
                yield block
