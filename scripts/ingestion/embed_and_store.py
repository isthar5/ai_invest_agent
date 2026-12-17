import os
import re
import time
import uuid
from typing import Iterable

from qdrant_client import QdrantClient, models
from app.retrieval.embedder import _load_dense_model, _load_sparse_model, sparse_text
from app.retrieval.dedup import deduplicate_indices
from app.config.stock_pool import CHEMICAL_STOCK_POOL


from app.config.settings import settings


def get_client() -> QdrantClient:
    return QdrantClient(**settings.qdrant_options())


def get_collection_name() -> str:
    return settings.COLLECTION_NAME


def create_collection(client: QdrantClient, collection_name: str, recreate: bool = False) -> None:
    vectors_config = {
        "dense_vector": models.VectorParams(size=settings.DENSE_VECTOR_SIZE, distance=models.Distance.COSINE),
    }
    sparse_vectors_config = {
        "bm25": models.SparseVectorParams(index=models.SparseIndexParams()),
    }
    if recreate and collection_name == "finance_reports":
        raise ValueError("Refusing to recreate the original collection")
    if recreate:
        client.recreate_collection(
            collection_name=collection_name,
            vectors_config=vectors_config,
            sparse_vectors_config=sparse_vectors_config,
        )
        return
    exists = client.collection_exists(collection_name)
    if not exists:
        client.create_collection(
            collection_name=collection_name,
            vectors_config=vectors_config,
            sparse_vectors_config=sparse_vectors_config,
        )


def parse_year(source: str) -> int | None:
    m = re.search(r"(20\d{2})", source)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def parse_company(source: str, title: str, sample_text: str) -> tuple[str | None, str | None]:
    combined = f"{source}\n{title}\n{sample_text}"
    for code, info in CHEMICAL_STOCK_POOL.items():
        if source.startswith(code):
            return info["name"], code + (".SH" if code.startswith("6") else ".SZ")
    for code, info in CHEMICAL_STOCK_POOL.items():
        name = info.get("name")
        if not name:
            continue
        if name in combined or code in combined:
            ticker = f"{code}.SH" if str(code).startswith("6") else f"{code}.SZ"
            return name, ticker
    return None, None


def make_point_id(source: str, chunk_index: int, text: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{source}:{chunk_index}:{text}"))


def make_key_point_id(source: str, key: str) -> str:
    """Identity from content, so importing the same fact twice cannot duplicate it."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"cheminvest:{source}:{key}"))


def iter_batches(items: list, batch_size: int) -> Iterable[list]:
    if batch_size <= 0:
        yield items
        return
    for i in range(0, len(items), batch_size):
        yield items[i : i + batch_size]


def store_chunks(
    client: QdrantClient,
    collection_name: str,
    chunks: list,
    source: str,
    title: str = "",
    doc_id: str | None = None,
    doc_type: str | None = None,
    timestamp: str | None = None,
    batch_size: int = 64,
    skip_existing: bool = True,
    offset: int = 0,
    keys: list | None = None,
    extra: dict | None = None,
) -> int:
    """Upsert chunks. keys gives each chunk a content identity; extra is added to every payload."""
    dense_model = _load_dense_model()
    sparse_model = _load_sparse_model()
    dedup = os.getenv("INGEST_DEDUP", "1") == "1"
    if keys is not None and len(keys) != len(chunks):
        raise ValueError("keys must match chunks")


    if doc_id is None:
        doc_id = os.path.splitext(os.path.basename(source))[0]
    if not title:
        title = doc_id
    if timestamp is None:
        try:
            ts = os.path.getmtime(source) if os.path.exists(source) else time.time()
        except Exception:
            ts = time.time()
        timestamp = str(int(ts))

    def _to_text_and_meta(items: list):
        texts = []
        metas = []
        for it in items:
            if isinstance(it, dict):
                text = it.get("text") or ""
                meta = dict(it)
                meta.pop("text", None)
                texts.append(text)
                metas.append(meta)
            else:
                texts.append(str(it))
                metas.append({})
        return texts, metas

    year = parse_year(source)
    texts, metas = _to_text_and_meta(chunks)
    sample_text = next((t for t in texts if t.strip()), "")
    company, ticker = parse_company(source, title, sample_text)

    stored = 0
    if dedup:
        idx = list(deduplicate_indices(texts, [m.get("page_num") for m in metas]))
        texts = [texts[i] for i in idx]
        metas = [metas[i] for i in idx]
        if keys is not None:
            keys = [keys[i] for i in idx]
    if not texts:
        return 0
    # With keys, the identity of a fact or passage does not depend on its position.
    point_ids, keep, unique = [], [], set()
    for i, text in enumerate(texts):
        pid = (
            make_point_id(source, offset + i, text)
            if keys is None
            else make_key_point_id(source, keys[i])
        )
        if pid not in unique:
            unique.add(pid)
            point_ids.append(pid)
            keep.append(i)

    existing_ids = set()
    if skip_existing and point_ids:
        for batch in iter_batches(point_ids, 256):
            try:
                records = client.retrieve(collection_name=collection_name, ids=batch, with_payload=False, with_vectors=False)
                for r in records:
                    existing_ids.add(str(r.id))
            except Exception:
                existing_ids = set()
                break

    todo = [n for n, pid in enumerate(point_ids) if pid not in existing_ids]
    if not todo:
        return 0
    dense_embeddings = list(dense_model.embed([texts[keep[n]] for n in todo], batch_size=16))
    sparse_embeddings = list(sparse_model.embed([sparse_text(texts[keep[n]]) for n in todo]))

    points: list[models.PointStruct] = []
    for k, n in enumerate(todo):
        i = keep[n]
        pid = point_ids[n]
        text = texts[i]
        dense_vec = dense_embeddings[k].tolist()
        sparse_obj = sparse_embeddings[k].as_object()
        sparse_vec = models.SparseVector(
            indices=sparse_obj["indices"].tolist(),
            values=sparse_obj["values"].tolist(),
        )

        payload = {
            "doc_id": doc_id,
            "section": metas[i].get("section", ""),
            "chunk_idx": offset + i,
            "text": text,
            "title": title,
            "source": source,
            "timestamp": timestamp,
        }
        if year is not None:
            payload["year"] = year
        if doc_type is not None:
            payload["type"] = doc_type
        if company is not None:
            payload["company"] = company
        if ticker is not None:
            payload["ticker"] = ticker
        for field in ("table_index", "row_index", "metric", "facts", "pdf_file"):
            if field in metas[i]:
                payload[field] = metas[i][field]
        page_num = metas[i].get("page_num")
        page_range = metas[i].get("page_range")
        if page_num is not None:
            payload["page_num"] = int(page_num)
        if page_range is not None:
            payload["page_range"] = page_range
        payload["metadata"] = {
            "page_num": payload.get("page_num"),
            "page_range": payload.get("page_range"),
            "source": source,
            "ticker": payload.get("ticker"),
            "company": payload.get("company"),
            "year": payload.get("year"),
            "type": payload.get("type"),
        }
        if extra:
            payload.update({k: v for k, v in extra.items() if v is not None})

        points.append(
            models.PointStruct(
                id=pid,
                vector={"dense_vector": dense_vec, "bm25": sparse_vec},
                payload=payload,
            )
        )

        if len(points) >= batch_size:
            client.upsert(collection_name=collection_name, points=points)
            stored += len(points)
            points = []

    if points:
        client.upsert(collection_name=collection_name, points=points)
        stored += len(points)

    return stored
