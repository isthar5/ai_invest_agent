import asyncio
import csv
from types import SimpleNamespace

import pytest
from app.agent.research import Research, Request
from app.agent.research_context import Journal
from app.agent.quarterly import allowed, resolve
from app.agent.research_scan import OWNER


def request(goal, **kw):
    return Request(goal=goal, companies=["万华化学"], years=[2024], **kw)


@pytest.mark.parametrize(
    "goal",
    ["前三季度营业收入", "Q2与Q3营业收入", "第一季度累计营业收入", "单季营业收入"],
)
def test_no_ambiguous_slot(goal):
    with pytest.raises(ValueError):
        resolve(request(goal))


def test_disclosure_and_unsupported_arithmetic():
    bank = {
        "P1": dict(
            metric=OWNER,
            content="主要系原料涨价。",
            comparison="同比",
            evidence_type="passage",
        )
    }

    def ok(text):
        return allowed(dict(text=text, kind="管理层解释", refs=["P1"]), bank)

    assert ok("主要系原料涨价。")
    assert not ok("环比主要系原料涨价。")
    assert not ok("利润下降20%")
    assert not ok("累计增收带动利润")
    assert not ok("未披露")


@pytest.mark.parametrize(
    "mode", ["good", "duplicate", "boundary", "unverified", "bad_difference"]
)
def test_snapshot_workflow(tmp_path, monkeypatch, mode):
    rows = []
    for y in (2023, 2024):
        for q in (1, 2):
            current = y == 2024 and q == 2
            src = f"万华化学_600309_{y}年"
            rows.append(
                dict(
                    company="万华化学",
                    ticker="600309",
                    year=y,
                    quarter=q,
                    metric=OWNER,
                    annual_value="12" if current else "10",
                    derived="12" if current else "10",
                    cumulative="22"
                    if current and mode != "bad_difference"
                    else str(10 * q),
                    annual_page=8,
                    pdf_page=3,
                    annual_report=src + "年度报告.pdf",
                    report=src + str(q),
                    previous_report=src + "1" if q == 2 else "",
                    verified=not (current and mode == "unverified"),
                    basis_boundary=mode == "boundary",
                )
            )
    if mode == "duplicate":
        rows.append(rows[-1])
    path = tmp_path / "q.csv"
    with path.open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    monkeypatch.setenv("QUARTERLY_SNAPSHOT", str(path))
    engine = Research(
        Journal(tmp_path / "s.db"), SimpleNamespace(COLLECTION_NAME="lab")
    )
    run = engine.create("session", request("第二季度归母净利润与合并净利润的变化"))
    s = asyncio.run(engine.run("session", run["run_id"]))
    assert s["status"] == "completed"
    assert s["calls"][0]["status"] == "done"
    assert any("净利润 单季缺失" in gap for gap in s["gaps"])
    answer = s["conclusion"]
    findings = answer["verified_findings"]
    if mode not in ("good", "boundary"):
        assert not findings
        return
    assert len(findings) == (2 if mode == "good" else 1)
    assert all("20.00%" in f["text"] for f in findings)
    assert all(k in s["index"] for f in findings for k in f["refs"])
    assert all(c["metric"] == OWNER for c in answer["bound_evidence"]["facts"])
