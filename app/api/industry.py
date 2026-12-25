"""Local chemical coverage. DuckDB handles are read-only and short lived."""

import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from functools import lru_cache
from typing import Literal
import requests
from fastapi import APIRouter, HTTPException
from app.api import studio
from app.agent import quarter_state as q
from app.agent.research_scan import scan

router = APIRouter(prefix="/industry")
FIELDS = {
    q.REV: "income",
    q.NET: "income",
    q.OWNER: "income",
    q.CASH: "cashflow",
    q.CAPEX: "cashflow",
    "资产总计": "balance",
    "负债合计": "balance",
}
SEGMENTS = ("聚氨酯", "磷肥及磷化工", "有机化工原料", "煤化工")
# Adjacent routes for investigation only, never treated as a peer ranking.
ADJACENT = {
    "600346": "炼化一体化",
    "002493": "炼化与聚酯",
    "000703": "炼化与聚酯",
    "002221": "轻烃加工",
    "002601": "钛白粉",
}
FEATURES = (
    "reports/strategy_revision_20261022_v2/financial/conservative_ttm_features.parquet"
)


def query(conn, sql, args=()):
    cur = conn.execute(sql, args)
    return [dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall()]


def market(root):
    import duckdb

    pack = next((root / "data").glob("*/*/a_stock_daily.duckdb"), None)
    if not pack:
        raise HTTPException(503, "缺少证券名称及估值快照库")
    with duckdb.connect(str(root / "data/tdx2db.duckdb"), read_only=True) as t:
        rows = query(
            t,
            """select stock_symbol symbol,right(stock_symbol,6) tic,block_name segment
  from raw_tdx_blocks_member join raw_tdx_blocks_info using(block_code)
  where block_type='tdx_research' and block_level=3
  and (block_name in (select unnest(?))
  or right(stock_symbol,6) in (select unnest(?))) order by tic""",
            [list(SEGMENTS), list(ADJACENT)],
        )
        prices = query(
            t,
            """select symbol,date,close,totalmv from raw_basic_daily
    where symbol in (select unnest(?)) and close>0 and totalmv>0
    qualify row_number() over(partition by symbol order by date desc)=1""",
            [[r["symbol"] for r in rows]],
        )
    with duckdb.connect(str(pack), read_only=True) as d:
        names = query(
            d,
            """select symbol tic,name,trade_date,pe_ttm,pb
   from stock_basic left join daily_basic using(ts_code)
   where symbol in (select unnest(?))
   qualify row_number() over(partition by symbol order by trade_date desc)=1""",
            [[r["tic"] for r in rows]],
        )
    for r in rows:
        r.update(next((a for a in names if a["tic"] == r["tic"]), {}))
        r.update(next((a for a in prices if a["symbol"] == r["symbol"]), {}))
    return rows


def indexed():
    result = {}
    for col in filter(
        None,
        [
            os.getenv("QUARTERLY_COLLECTION"),
            *os.getenv("STUDIO_ANNUAL_COLLECTION", "").split(","),
        ],
    ):
        offset = None
        try:
            while True:
                r = requests.post(
                    f"http://127.0.0.1:{int(os.getenv('QDRANT_PORT', '6333'))}"
                    f"/collections/{col}/points/scroll",
                    json=dict(
                        limit=512,
                        offset=offset,
                        with_vector=False,
                        with_payload=["ticker", "year", "quarter", "type"],
                    ),
                    timeout=4,
                )
                r.raise_for_status()
                batch = r.json()["result"]
                for point in batch["points"]:
                    p = point["payload"]
                    if p.get("type") in ("quarter_passage", "text", "mdna"):
                        result.setdefault(
                            str(p.get("ticker")).split(".")[0].zfill(6), set()
                        ).add(
                            str(p["year"])
                            + ("Q" + str(p["quarter"]) if p.get("quarter") else "年报")
                        )
                offset = batch["next_page_offset"]
                if offset is None:
                    break
        except (requests.RequestException, KeyError, ValueError):
            return None
    return result


def assets(row, idx, library):
    tic, co = row["tic"], row["name"]
    root = Path(os.environ["QUARTERLY_REPORT_ROOT"])
    pdf = [f.name for f in root.rglob(f"*_{tic}_*.pdf")]
    md = set()
    folder = os.getenv("STUDIO_MINERU")
    if folder:
        for f in Path(folder).glob("MinerU*md"):
            if tic in f.name or co in f.name:
                md.add(f.name)
    tracks = studio.read(
        os.getenv("STUDIO_PROJECTS"),
        """select distinct evidence from temporal_labels
 where company=? and kind='project' and session=?""",
        (co, os.getenv("STUDIO_PROJECT_SESSION")),
    )
    for (ref,) in tracks:
        file = ref.split(":table:")[0]
        if folder and Path(file).name == file and (Path(folder) / file).is_file():
            md.add(file)
    row.update(
        pdf=sorted(pdf),
        miner=sorted(md),
        indexed=None if idx is None else sorted(idx.get(tic, [])),
        projects=len(tracks),
        reports=list(library.get(co, {}).get("reports", {})),
    )


def classify(r):
    deep = all(r.get(k) for k in ("reports", "pdf", "indexed", "local", "projects"))
    full = bool(r["joint"] or r["local"])
    r["level"] = (
        "深度研究可用"
        if deep
        else "财务分析可用"
        if full
        else "仅市场观察可用"
        if r.get("totalmv")
        else "数据不足"
    )
    r["pool"] = "核心" if r["local"] else "重点" if full else "观察"
    r["gaps"] = [
        title
        for key, title in [
            ("joint", "Quant 联合三表"),
            ("local", "本地季度核验"),
            ("pdf", "财报及附注"),
            ("miner", "MinerU 原件"),
            ("indexed", "经营索引" if r["indexed"] is not None else "索引未核实"),
            ("projects", "项目原表"),
            ("reports", "研报"),
            ("factors", "PIT 特征"),
            ("totalmv", "市值"),
            ("pe_ttm", "PE-TTM"),
        ]
        if not r.get(key)
    ]


def statements(root, tic, records):
    path = root / f"data/fundamental_pit/raw/{tic}.json"
    if not path.exists():
        return {}
    # DuckDB net_profit denotes parent earnings. Bind consolidated profit separately.
    raw = json.loads(path.read_text("utf8"), parse_float=Decimal)
    net = {}
    for rec in raw["income"]:
        key = (rec["REPORT_DATE"][:10], str(rec.get("UPDATE_DATE"))[:10])
        net[key] = None if key in net else rec.get("NETPROFIT")
    db = {}
    for r in records:
        stamp = r["report_date"]
        dt = date.fromisoformat(stamp)
        if dt.month not in (3, 6, 9, 12):
            continue
        i = dt.year * 4 + dt.month // 3 - 1
        item = db.setdefault(
            i,
            dict(
                ticker=tic,
                source="Quant V5 / statements + NETPROFIT",
                values={},
                dates={},
                boundary=False,
            ),
        )
        kind = r["statement"]
        if kind in item["dates"]:
            raise HTTPException(409, "同期间多版本需复核")
        item["dates"][kind] = [r["announcement_date"], r["update_date"]]
        values = [
            r["revenue"],
            net.get((stamp, r["update_date"])),
            r["net_profit"],
            r["operate_net_cash"],
            r["capex_cash"],
            r["total_assets"],
            r["total_liabilities"],
        ]
        for (k, table), v in zip(FIELDS.items(), values):
            if kind == table and v is not None:
                item["values"][k] = [str(v), None]
    return db


def measure(db, i, key, mode):
    try:
        if (key in q.STOCK or key == "资产负债率") and mode == "ttm":
            return None
        cell = q.measure(db, i, key, mode)
        for op in cell["operands"]:
            j = int(op["period"][:4]) * 4 + int(op["period"][-1]) - 1
            op["dates"] = db[j].get("dates", {}).get(FIELDS.get(op["metric"]))
        return cell
    except (KeyError, ValueError, ArithmeticError):
        return None


def signals(db):
    for i in sorted(db, reverse=True):
        if i % 4 == 3 or not q.comparable(db, i - 4, i):
            continue
        cards = []
        for j, role in [(i, "current"), (i - 4, "prior")]:
            for key in [
                *FIELDS,
                "营业成本",
                "存货",
                "应收账款",
                "货币资金",
                "短期借款",
            ]:
                v = measure(db, j, key, "single")
                if v:
                    cards.append(
                        dict(
                            metric=key,
                            role=role,
                            yuan=v["value"],
                            evidence_id=q.period(j) + "/" + key,
                        )
                    )
        found = scan(cards, {})["signals"]
        if found:
            return dict(period=q.period(i), **found[0])
    return None


@lru_cache(maxsize=1)
def snapshot():
    import duckdb

    if not os.getenv("QUANT_ROOT"):
        raise HTTPException(503, "未配置 QUANT_ROOT")
    root = Path(os.environ["QUANT_ROOT"])
    rows = market(root)
    library = studio.catalog()
    idx = indexed()
    result = {}
    with duckdb.connect(
        str(root / "data/fundamental_pit/fundamental_pool_pit.duckdb"), read_only=True
    ) as conn:
        for r in rows:
            tic = r["tic"]
            if not r.get("name"):
                continue
            r["route"] = ADJACENT.get(tic, r["segment"])
            records = query(
                conn,
                """select statement,report_date,announcement_date,update_date,
                revenue,net_profit,operate_net_cash,capex_cash,total_assets,
                total_liabilities from statements where tic=? order by report_date""",
                [tic],
            )
            db = statements(root, tic, records)
            local = studio.book(r["name"]) if r["name"] in library else {}
            r["local"] = [q.period(i) for i in sorted(local)]
            r["joint"] = [
                q.period(i)
                for i, item in db.items()
                if len(item["dates"]) == 3 and len(item["values"]) == len(FIELDS)
            ]
            r["tables"] = {
                k: [q.period(i) for i, item in db.items() if k in item["dates"]]
                for k in set(FIELDS.values())
            }
            factors = (
                query(
                    conn,
                    """select report_date::date period,visible_date::date visible,
                    operating_cash_ttm,capex_ttm,net_profit_ttm,negative_accruals,
                    fcf_to_assets from read_parquet(?) where tic=?
                    order by report_date desc""",
                    [str(root / FEATURES), tic],
                )
                if (root / FEATURES).exists()
                else []
            )
            r["factors"] = len(factors)
            r["signal"] = signals(local)
            assets(r, idx, library)
            classify(r)
            r["comparison"] = {}
            for year in sorted({j // 4 for j in set(local) | set(db)}):
                i = year * 4 + 3
                scope = local if i in local else db
                if i not in scope:
                    continue
                r["comparison"][year] = dict(
                    source="本期原表" if scope is local else "Quant 最新留存",
                    values={
                        k: v["value"]
                        for k in [q.REV, q.NET, "净利率", q.CASH, q.CAPEX, "资产负债率"]
                        if (v := measure(scope, i, k, "annual"))
                    },
                )
            result[tic] = (r, local, db, factors)
    for row, *_ in result.values():
        row["peers"] = [
            other["name"]
            for other, *_ in result.values()
            if other != row
            and other["segment"] == row["segment"]
            and set(other["joint"]) & set(row["joint"])
        ]
    return result


def pit(factors, cutoff):
    return next(
        (v for v in factors if v["period"] <= cutoff and v["visible"] <= cutoff), None
    )


@router.get("")
def coverage(refresh: bool = False):
    if refresh:
        snapshot.cache_clear()
    return [r for r, *_ in snapshot().values()]


@router.get("/{tic}")
def history(
    tic: str,
    mode: Literal["single", "ytd", "annual", "ttm"] = "ytd",
    as_of: date | None = None,
):
    if tic not in snapshot():
        raise HTTPException(404)
    r, local, db, factors = snapshot()[tic]
    if not db and not local and not as_of:
        return dict(company=r, periods=[], factor=None)
    if as_of:
        # No current-version financial or market data in a historical response.
        return dict(
            tic=tic,
            cutoff=as_of,
            factor=pit(factors, as_of),
            limitation="仅 P7 可见快照，历史修订不完整",
        )
    periods = []
    for i in sorted(set(local) | set(db), reverse=True):
        if mode == "annual" and i % 4 != 3:
            continue
        cells = []
        for k in [*FIELDS, "净利率", "资产负债率", "自由现金流"]:
            a = measure(local, i, k, mode)
            b = measure(db, i, k, mode)
            if not a and not b:
                continue
            state = (
                "缺一方"
                if not a or not b
                else "一致"
                if Decimal(a["value"]) == Decimal(b["value"])
                else "差异待核"
            )
            cells.append(dict(key=k, chem=a, quant=b, state=state))
        periods.append(
            dict(period=q.period(i), cells=cells, dates=db.get(i, {}).get("dates", {}))
        )
    return dict(company=r, periods=periods, factor=factors[0] if factors else None)
