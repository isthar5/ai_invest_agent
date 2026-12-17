def deduplicate_indices(texts, pages):
    """Keep distinct pages and numeric variants, even with similar embeddings."""
    seen = set()
    for i, (text, page) in enumerate(zip(texts, pages, strict=True)):
        key = (page, text.strip())
        if key not in seen and key[1]:
            seen.add(key)
            yield i
