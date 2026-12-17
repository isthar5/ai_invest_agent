import re


def clean_text(text: str) -> str:
    text = re.sub(r"\r\n", "\n", text)
    text = re.sub(r"\n+", "\n", text)
    text = re.sub(r"第\s*\d+\s*页", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()
