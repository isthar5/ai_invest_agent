from typing import List, Tuple, Dict, Any


import os
import re
from functools import lru_cache


@lru_cache(maxsize=1)
def _load(model, device):
    if device == "cpu":
        from fastembed.rerank.cross_encoder import TextCrossEncoder
        return TextCrossEncoder(model, threads=2)
    from sentence_transformers import CrossEncoder
    return CrossEncoder(model, device=device)


class Reranker:
    """
    使用 BAAI/bge-reranker-base 的 CrossEncoder 进行精排
    若依赖不可用，自动降级为词项覆盖与原始名次排序，不影响主流程。
    """
    def __init__(self, model_name: str | None = None, device: str = "cpu"):
        self.model_name = model_name or os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-base")
        self.device = device
        self.model = None
        try:
            self.model = _load(self.model_name, device)
        except Exception:
            self.model = None

    def _extract_text(self, info: Dict[str, Any]) -> str:
        md = info.get("metadata", {}) or info.get("payload", {})
        return md.get("text") or md.get("content") or md.get("content_ltks") or md.get("title") or md.get("title_tks") or ""

    def _lexical(self, query, documents):
        terms = set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", query))
        ranked = []
        for rank, (key, info) in enumerate(documents):
            text = re.sub(r"\s+", "", self._extract_text(info))
            coverage = sum(term in text for term in terms) / max(len(terms), 1)
            score = coverage + 0.3 / (rank + 1)
            ranked.append((key, dict(info, rerank_score=score, reranker="lexical")))
        return sorted(ranked, key=lambda x: x[1]["rerank_score"], reverse=True)

    def rerank(self, query: str, documents: List[Tuple[str, Dict[str, Any]]]) -> List[Tuple[str, Dict[str, Any]]]:
        if not documents:
            return documents

        if self.model is None:
            return self._lexical(query, documents)

        pairs = []
        for _, info in documents:
            text = self._extract_text(info)
            pairs.append((query, text))

        try:
            scores = (list(self.model.rerank(query, [t for _, t in pairs], batch_size=4))
                      if hasattr(self.model, "rerank") else self.model.predict(pairs))
        except Exception:
            return self._lexical(query, documents)

        reranked = []
        for i, (doc_id, info) in enumerate(documents):
            info = dict(info)
            info["rerank_score"] = float(scores[i])
            info["reranker"] = self.model_name
            reranked.append((doc_id, info))

        return sorted(reranked, key=lambda x: x[1]["rerank_score"], reverse=True)
