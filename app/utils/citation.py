def add_citation(answer, docs):
    citations = []

    for i, doc in enumerate(docs, 1):
        text = doc.payload.get("text", "")
        if text.strip() and text[:15] in answer:
            citations.append(f"[来源:{i}]")

    return answer + " " + " ".join(citations)