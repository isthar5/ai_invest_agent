import re


def split_by_paragraph(text: str) -> list[str]:
    paragraphs = re.split(r"\n{2,}", text)
    return [p.strip() for p in paragraphs if len(p.strip()) > 20]


def is_title(line: str) -> bool:
    if len(line) >= 30:
        return False
    if "一、" in line or "二、" in line or "三、" in line or "四、" in line or "五、" in line:
        return True
    if "（一）" in line or "（二）" in line or "（三）" in line or "（四）" in line or "（五）" in line:
        return True
    if re.match(r"^\d+\.\s*", line):
        return True
    return False


def structured_chunk(text: str, max_len: int = 500) -> list[str]:
    paragraphs = split_by_paragraph(text)

    chunks = []
    current_chunk = ""
    current_title = ""

    for para in paragraphs:
        if is_title(para):
            current_title = para
            continue

        combined = f"{current_title}\n{para}" if current_title else para

        if not current_chunk:
            current_chunk = combined
            continue

        if len(current_chunk) + 1 + len(combined) < max_len:
            current_chunk += "\n" + combined
        else:
            chunks.append(current_chunk.strip())
            current_chunk = combined

    if current_chunk:
        chunks.append(current_chunk.strip())

    return chunks


def structured_chunk_pages(pages: list[dict], max_len: int = 500) -> list[dict]:
    """Keep numeric rows and their physical PDF page."""
    if max_len < 64:
        raise ValueError("max_len must be >= 64")
    chunks = []
    section = ""
    for page in pages:
        number = page.get("page_num")
        text = page["text"].strip()
        for heading in re.findall(r"(?m)^ *(第[一二三四五六七八九十]+节[^\n]{1,30}|[一二三四五六七八九十]+、[^\n]{1,30})$", text):
            section = heading.strip()
        while text:
            end = len(text)
            if end > max_len:
                end = text.rfind("\n", max_len // 2, max_len)
                if end < 0:
                    end = max_len
            chunks.append({"text": text[:end], "page_num": number, "section": section})
            if end == len(text):
                break
            text = text[end - min(80, max_len // 4):].strip()
    return chunks
