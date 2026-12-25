from app.agent.change_research import challenge, follow_up, leads
from app.agent.research import enqueue


def test_trigger_scope_and_dedup():
    s = {"tasks": []}
    t = dict(company="甲", year=2023, metric="归母净利润")
    after = dict(t, trusted=True, frequency="quarter", slot=3)
    detection = dict(
        status="ok",
        changes=[dict(kind="segment_mean", after=after, evidence_ids=["x"])],
    )
    follow_up(s, t, dict(detection, status="insufficient"), enqueue)
    follow_up(s, dict(t, year=2024), detection, enqueue)
    assert not s["tasks"]
    for _ in range(2):
        follow_up(s, t, detection, enqueue)
    assert len(s["tasks"]) == 6
    assert all("第三季度" in x["topic"] for x in s["tasks"])


def test_challenge_and_evidence():
    hits = leads(["产能利用率", "前三季度原料价格上涨导致成本增加。"], "净利润")
    assert list(hits) == ["成本"] and hits["成本"][1] == 2
    assert "不能用" in challenge((100, 70, 30), (80, 60, 20))[0]
    assert "收入增长" in challenge((100, 70, 30), (120, 100, 20))[0]
    assert challenge((0, 0, 0), (1, 1, 0)) == []
