from datetime import date
import json

import pytest
from fastapi import HTTPException

from app.api import industry as api


def test_pit_never_returns_market_or_future(monkeypatch):
    row = dict(period=date(2025, 12, 31), visible=date(2026, 4, 20))
    monkeypatch.setattr(api, "snapshot", lambda: {"x": ({"close": 3}, {}, {}, [row])})
    assert api.history("x", as_of=date(2026, 4, 19))["factor"] is None
    result = api.history("x", as_of=row["visible"])
    assert result["factor"] == row
    assert "company" not in result
    with pytest.raises(HTTPException):
        api.history("outside")


def test_quant_identity_and_version(tmp_path):
    raw = tmp_path / "data/fundamental_pit/raw"
    raw.mkdir(parents=True)
    data = dict(REPORT_DATE="2025-03-31", UPDATE_DATE="2025-04-25", NETPROFIT=40)
    (raw / "x.json").write_text(json.dumps({"income": [data]}))
    row = dict(
        report_date="2025-03-31",
        statement="income",
        net_profit=32,
        announcement_date="2025-04-24",
        update_date="2025-04-25",
        revenue=85,
        operate_net_cash=None,
        capex_cash=None,
        total_assets=None,
        total_liabilities=None,
    )
    db = api.statements(tmp_path, "x", [row])
    assert api.measure(db, 8100, api.q.NET, "single")["value"] == "40"
    assert api.measure(db, 8100, api.q.OWNER, "single")["value"] == "32"
    assert api.measure(db, 8100, api.q.NET, "ttm") is None
    row["update_date"] = "2025-06-01"
    assert api.q.NET not in api.statements(tmp_path, "x", [row])[8100]["values"]


def test_market_only_is_not_a_financial_peer():
    r = dict(local=[], joint=[], totalmv=1, indexed=None)
    api.classify(r)
    assert r["level"] == "仅市场观察可用"
    assert "索引未核实" in r["gaps"]
    r.update(local=["2025Q4"], pdf=["report"], reports=["draft"], projects=1)
    api.classify(r)
    assert r["level"] == "财务分析可用"
    r.update(indexed=["2025年报"])
    api.classify(r)
    assert r["level"] == "深度研究可用"
