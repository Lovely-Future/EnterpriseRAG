import re

# Keep decimals intact and attach citations immediately following punctuation.
BOUNDARY = re.compile(r"(?:[。！？!?]+|\.(?!\d)|\n+)(?:[ \t]*\[\d+\])*\s*")
MARKER = re.compile(r"\[([0-9]+)\]")


def sentences(answer, doc_titles=()):
    # Mask dots inside known filenames only. Equal-length replacement preserves the original slices.
    boundary_text = answer
    for title in sorted(set(doc_titles), key=len, reverse=True):
        if "." in title and title in boundary_text:
            boundary_text = boundary_text.replace(title, re.sub(r"\.(?=\w)", "．", title))
    start = 0
    result = []
    for boundary in BOUNDARY.finditer(boundary_text):
        part = answer[start : boundary.end()]
        if part.strip():
            result.append(part)
        start = boundary.end()
    if answer[start:].strip():
        result.append(answer[start:])
    return result


def references(sentence):
    return list(dict.fromkeys(int(v) for v in MARKER.findall(sentence) if len(v) < 10))


def grounded(sentence, count):
    refs = MARKER.findall(sentence)
    plain = MARKER.sub("", sentence)
    return bool(
        refs
        and all(len(v) < 10 and str(int(v)) == v and 1 <= int(v) <= count for v in refs)
        and re.search(r"\w", plain)
        and not re.search(r"[\[\]【】]|</?nav_hint", plain, re.I)
    )


def public_chunks(evidence):
    return [
        dict(
            ref_no=i,
            chunk_id=h.chunk_id,
            doc_public_id=h.doc_public_id,
            doc_title=h.doc_title,
            heading_path=h.heading_path,
            content=h.content,
            loc_meta=h.loc_meta,
            score=h.score,
        )
        for i, h in enumerate(evidence, 1)
    ]


def cited(answer, evidence):
    return [
        dict(
            ref_no=i,
            chunk_id=evidence[i - 1].chunk_id,
            doc_public_id=evidence[i - 1].doc_public_id,
            loc_meta=evidence[i - 1].loc_meta,
        )
        for i in references(answer)
    ]
