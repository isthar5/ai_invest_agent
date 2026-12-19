from scripts.generation_replay import grade, context


def test_replay_grade():
    answer = dict(left="E2", right="E1", delta="-5.00", direction="负", refs=["E3"])

    def score(**changes):
        return grade(answer | changes, ["b", "a", "c"], [["a"], ["b"], ["c"]], "-5")

    assert score()["strict"] and score()["hits"] == 3
    assert not score(left="E1")["strict"]
    assert not score(direction="正")["strict"]
    assert not score(delta="5")["strict"]
    assert score(delta=None)["abstain"]
    assert score(refs=["E9"])["hits"] == 2


def test_anonymous_evidence():
    ctx = context(
        "question",
        ["leaky-id"],
        {"leaky-id": dict(company="企业", verification_status="exact")},
    )
    assert "leaky-id" not in str(ctx)
    assert ctx["evidence"]["E1"].startswith("exact 企业")
