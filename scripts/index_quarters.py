"""Incremental local extraction and optional isolated quarterly passage upload."""

import argparse
import csv
import json
import re
from pathlib import Path
from decimal import Decimal
from uuid import uuid5, NAMESPACE_URL

from scripts.ingestion.mineru_tables import TABLE, grid, number
from app.agent.research_scan import CASH
from app.agent.quarter_state import STOCK, FLOWS

NUM = r"-?[\d,]+\.\d{2}"
LABELS = {
    "所有者权益合计": r"所有者权益(?:（或股东权益）)?合计",
    "营业收入": "其中：营业收入",
    "营业成本": "其中：营业成本",
    "净利润": r"净利润（净亏损以[^）]{1,22}）",
    "投资活动产生的现金流量净额": "投资活动产生的现金流量净额",
}
HEADS = ("合并资产负债表", "合并利润表", "合并现金流量表")


def cells(pages, year, slot):
    for heading, metrics in zip(HEADS, [STOCK, FLOWS[:12], FLOWS[12:]]):
        for i, page in enumerate(pages):
            title = (
                heading
                if heading in page
                else heading.replace("合并", "合并年初到报告期末")
            )
            if title not in page:
                continue
            start = page.split(title, 1)[1]
            header = start[:185]
            if not re.search("单位[：:]元", header) or "调整" in header:
                continue
            if heading == HEADS[0]:
                if not re.search(rf"{year}年0?{slot * 3}月", header):
                    continue
            elif not (
                (f"{year}年" in header and f"{year - 1}年" in header)
                or (
                    slot in (1, 3)
                    and "本期发生额上期发生额" in header
                    and f"{year}年第{('一' if slot == 1 else '三')}季度报告" in page
                    and (slot == 1 or "年初到报告期末" in title)
                )
            ):
                continue
            body = "|".join([start, *pages[i + 1 : i + 4]])
            body = re.split(
                r"母公司(?:资产负债|利润|现金流量)表|公司负责人：|法定代表人：", body
            )[0]
            found = {}
            for key in metrics:
                pattern = LABELS.get(key, re.escape(key))
                if key == "负债合计":
                    pattern = r"(?<!动)" + pattern
                if key == "所有者权益合计":
                    pattern = r"(?<!母公司)" + pattern
                if key in (
                    "投资收益",
                    "资产减值损失",
                    "信用减值损失",
                    "利润总额",
                    "营业利润",
                ):
                    pattern += r"(?:（[^）]{1,30}）)?"
                match = re.search(
                    pattern
                    + r"(?:[一二三四五六七八九十]+[.、]?\d{1,3}~)?("
                    + NUM
                    + r")("
                    + NUM
                    + r")",
                    body,
                )
                if match and number(match[1]) is not None:
                    found[key] = [
                        str(number(match[1])),
                        i + 1 + body[: match.start()].count("|"),
                    ]
            if found:
                yield heading, found
                break


def excerpts(pages, md, slot):
    seen = set()
    for page, text in enumerate(pages[: (32 if slot == 2 else 7)], 1):
        for sent in re.findall(r"[^。]{10,400}。", text):
            if len(sent) > 280 or not re.search(
                "主要系|主要因|主要是|检修|原料|产能|价格|销量|投产|回款|借款增加|偿还借款",
                sent,
            ):
                continue
            if re.search(
                "身份证|电话|@|股东名称|联系方式|持股数量|签名|负责人|保证本报告", sent
            ):
                continue
            if sent in seen:
                continue
            seen.add(sent)
            yield page, sent, "PDF"
    if md:
        for table in TABLE.findall(md):
            if "原因" not in table[:500]:
                continue
            try:
                rows = grid(table)
            except Exception:
                continue
            for row in rows:
                if not row or len(row[-1]) < 7 or len(row[-1]) > 210:
                    continue
                reason = re.sub(r"\s+", "", row[-1])
                label = re.sub(r"\s+", "", row[0])
                loc = [i + 1 for i, t in enumerate(pages) if reason in t and label in t]
                if (
                    len(loc) == 1
                    and reason not in seen
                    and re.search("主要|增加|减少|下降", reason)
                ):
                    seen.add(reason)
                    yield loc[0], label + " " + reason, "MinerU"


def period(text, q):
    if re.search("前三季|年初至|累计|1[-—至]9月", text):
        return (
            "累计"
            if "本报告期" not in text and "三季度" not in text.replace("前三季度", "")
            else "未知"
        )
    if q == 2:
        return "半年累计" if "上半年" in text or "半年度" in text else "未知"
    if re.search("本报告期|第?" + ("一" if q == 1 else "三") + "季度", text):
        return "单季候选"
    return "未知"


def extract(root, snapshot, folder, out, start):
    import pymupdf
    data = json.loads(out.read_text("utf8")) if out.exists() else {}
    paths = {p.name: p for p in root.rglob("*.pdf")}
    groups = {}
    with snapshot.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            groups.setdefault(row["report"], {})[row["metric"]] = row
    for name, rows in groups.items():
        sample = next(iter(rows.values()))
        y, q = int(sample["year"]), int(sample["quarter"])
        if y < start or name not in paths:
            continue
        source = paths[name]
        md = (
            list(folder.glob("MinerU_markdown_" + source.stem + "_*.md"))
            if folder
            else []
        )
        stamp = [
            3 if q in (1, 3) else 2,
            source.stat().st_mtime_ns,
            md[0].stat().st_mtime_ns if md else None,
            snapshot.stat().st_mtime_ns,
        ]
        if data.get(name, {}).get("stamp") == stamp:
            continue
        with pymupdf.open(source) as doc:
            pages = [
                re.sub(
                    r"\s+",
                    "",
                    re.sub(
                        r"([一二三四五六七八九十]+[.、]?\d{1,3})\s*\n",
                        r"\1~",
                        p.get_text(),
                    ),
                ).replace("−", "-")
                for p in doc
            ]
        values = {}
        for heading, found in cells(pages, y, q):
            if heading == HEADS[0]:
                if not all(
                    k in found for k in ("资产总计", "负债合计", "所有者权益合计")
                ):
                    continue
                if Decimal(found["资产总计"][0]) != Decimal(
                    found["负债合计"][0]
                ) + Decimal(found["所有者权益合计"][0]):
                    continue
            else:
                anchor = "营业收入" if heading == HEADS[1] else CASH
                if (
                    anchor not in found
                    or anchor not in rows
                    or Decimal(found[anchor][0]) != Decimal(rows[anchor]["cumulative"])
                ):
                    continue
            values.update(found)
        for metric, r in rows.items():
            if r["verified"] == "True":
                values[metric] = [r["cumulative"], int(r["pdf_page"])]
        docs = []
        if q != 4:
            for page, text, kind in excerpts(
                pages, md[0].read_text("utf8") if md else "", q
            ):
                docs.append(
                    dict(
                        text=text,
                        page_num=page,
                        section=kind,
                        actual_period=period(text, q),
                    )
                )
        data[name] = dict(
            stamp=stamp,
            company=sample["company"],
            ticker=sample["ticker"],
            year=y,
            quarter=q,
            boundary=any(r["basis_boundary"] != "False" for r in rows.values()),
            values=values,
            docs=docs,
        )
    out.write_text(json.dumps(data, ensure_ascii=False), "utf8")
    return data


def main():
    parser = argparse.ArgumentParser()
    for key in ("root", "snapshot", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--mineru", type=Path)
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--collection")
    args = parser.parse_args()
    data = extract(args.root, args.snapshot, args.mineru, args.out, args.start)
    print(len(data), sum(len(r["docs"]) for r in data.values()))
    if args.collection:
        upload(data, args.collection)


def upload(data, name):
    from qdrant_client import models as m
    from app.retrieval.hybrid import client, settings
    from app.retrieval.embedder import dense_model, _load_sparse_model, sparse_text

    if not name.startswith("cheminvest_quarter_") or name == settings.COLLECTION_NAME:
        raise ValueError("isolated collection required")
    if not client.collection_exists(name):
        client.create_collection(
            name,
            vectors_config={
                "dense_vector": m.VectorParams(
                    size=settings.DENSE_VECTOR_SIZE, distance=m.Distance.COSINE
                )
            },
            sparse_vectors_config={
                "bm25": m.SparseVectorParams(modifier=m.Modifier.IDF)
            },
        )
    items = []
    for source, r in data.items():
        for doc in r["docs"]:
            uid = str(uuid5(NAMESPACE_URL, source + str(doc)))
            items.append(
                (
                    uid,
                    dict(
                        doc,
                        source=source,
                        company=r["company"],
                        ticker=r["ticker"],
                        year=r["year"],
                        quarter=r["quarter"],
                        publish_date=None,
                        scope="未知",
                        disclosure_version="报告原文",
                        type="quarter_passage",
                    ),
                )
            )
    sparse = _load_sparse_model()
    for i in range(0, len(items), 32):
        batch = items[i : i + 32]
        exists = {
            v.id
            for v in client.retrieve(
                name, ids=[k for k, _ in batch], with_payload=False
            )
        }
        new = [v for v in batch if v[0] not in exists]
        if not new:
            continue
        texts = [r["text"] for _, r in new]
        dense = dense_model.embed(texts)
        bm = sparse.embed([sparse_text(t) for t in texts])
        points = [
            m.PointStruct(
                id=k,
                payload=r,
                vector={
                    "dense_vector": d.tolist(),
                    "bm25": m.SparseVector(**b.as_object()),
                },
            )
            for (k, r), d, b in zip(new, dense, bm, strict=True)
        ]
        client.upsert(name, points, wait=True)
    print("points", client.count(name, exact=True).count)


if __name__ == "__main__":
    main()
