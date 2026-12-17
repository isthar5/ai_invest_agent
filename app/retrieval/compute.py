"""Figures computed from verified ones, with Decimal and nothing else.

A computed figure carries a status. The amount of a change is the difference of two
verified figures; its rate is their quotient only over a positive base: over zero it
has no value, and over a negative one its sign depends on a convention, as for a loss
that turned into a profit. What was not computed is said in words, so that the answer
states it instead of a model making a figure up.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

OK = "ok"
CENT = Decimal("0.01")
SCALE = {"元": Decimal(1), "万元": Decimal(10**4), "亿元": Decimal(10**8)}


def read(fact):
    """A verified figure as an exact number in its own unit; None if it is no number."""
    try:
        return Decimal(fact["value"])
    except (InvalidOperation, TypeError):
        return None


def amounts(facts):
    """Verified figures as exact numbers in one unit of amount, or (None, "").

    Figures of one unit are taken as they are; of different units, in yuan. A figure
    that is no number, or is in no unit of amount, keeps all of them from being put
    together: one rate is not subtracted from another and called a growth.
    """
    units = {fact["unit"] for fact in facts}
    numbers = [read(fact) for fact in facts]
    if len(units) > 1:
        scales = [SCALE.get(fact["unit"]) for fact in facts]
        if None in numbers or None in scales:
            return None, ""
        return [n * s for n, s in zip(numbers, scales)], "元"
    unit = units.pop()
    if unit not in SCALE or None in numbers:
        return None, ""
    return numbers, unit


def shown(value):
    """An amount as the reports write it: to the cent, half up, thousands apart."""
    return f"{value.quantize(CENT, rounding=ROUND_HALF_UP):,}"


def figure(
    kind, *, status=OK, text="", value=None, unit="", missing="", formula="",
    inputs=None, normalized_inputs=None,
):
    """A computed figure and its status.

    The missing message states why a result could not be computed.
    """
    return dict(
        kind=kind,
        status=status,
        text=text,
        value=value,
        unit=unit,
        missing=missing,
        formula=formula,
        inputs=inputs or [],
        normalized_inputs=normalized_inputs or [],
    )


def change(current, base, measures, lead, named="上年同期"):
    """The amount and the rate of one change, each with its status.

    lead opens both statements, as 同比 or 期末较期初, and named is how the base is
    spoken of when its rate is left uncomputed. measures says which of the amount and
    the rate are asked for. Statuses: ok; no_amount, when the figures are no amounts
    in one unit; base_zero and base_negative, when the rate is left to no convention.
    """
    numbers, unit = amounts([current, base])
    results = []
    inputs = [
        {key: fact.get(key) for key in ("value", "unit", "period", "header")}
        for fact in (current, base)
    ]
    normalized = (
        [{"value": str(number), "unit": unit} for number in numbers]
        if numbers is not None else []
    )
    if "amount" in measures:
        if numbers is None:
            results.append(
                figure(
                    "amount",
                    status="no_amount",
                    missing=f"{lead}增减额未计算，数值不是金额",
                    formula="current - base",
                    inputs=inputs,
                )
            )
        else:
            difference = numbers[0] - numbers[1]
            way = "增加" if difference >= 0 else "减少"
            results.append(
                figure(
                    "amount",
                    text=f"{lead}{way} {shown(abs(difference))}{unit}",
                    value=str(difference),
                    unit=unit,
                    formula="current - base",
                    inputs=inputs,
                    normalized_inputs=normalized,
                )
            )
    if "rate" in measures:
        if numbers is None:
            results.append(
                figure(
                    "rate",
                    status="no_amount",
                    missing=f"{lead}增长率未计算，数值不是金额",
                    formula="(current - base) / base * 100",
                    inputs=inputs,
                )
            )
        elif numbers[1] == 0:
            results.append(
                figure(
                    "rate",
                    status="base_zero",
                    missing=f"{lead}增长率无法计算，{named}为零",
                    formula="(current - base) / base * 100",
                    inputs=inputs,
                    normalized_inputs=normalized,
                )
            )
        elif numbers[1] < 0:
            results.append(
                figure(
                    "rate",
                    status="base_negative",
                    missing=f"{lead}增长率未计算，{named}为负值，增长率的正负取决于口径",
                    formula="(current - base) / base * 100",
                    inputs=inputs,
                    normalized_inputs=normalized,
                )
            )
        else:
            rate = ((numbers[0] - numbers[1]) * 100 / numbers[1]).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            way = "增长" if rate >= 0 else "下降"
            results.append(
                figure(
                    "rate", text=f"{lead}{way} {abs(rate)}%", value=str(rate), unit="%",
                    formula="(current - base) / base * 100",
                    inputs=inputs,
                    normalized_inputs=normalized,
                )
            )
    return results


def added(parts, lead):
    """The sum of the verified figures of one period, such as its two first quarters."""
    numbers, unit = amounts(parts)
    inputs = [
        {key: fact.get(key) for key in ("value", "unit", "period", "header")}
        for fact in parts
    ]
    normalized = (
        [{"value": str(number), "unit": unit} for number in numbers]
        if numbers is not None else []
    )
    if numbers is None:
        return [
            figure(
                "total", status="no_amount", missing=f"{lead}合计未计算，数值不是金额"
                , formula="sum(parts)", inputs=inputs
            )
        ]
    value = sum(numbers)
    return [
        figure(
            "total",
            text=f"{lead}合计 {shown(value)}{unit}",
            value=str(value),
            unit=unit,
            formula="sum(parts)",
            inputs=inputs,
            normalized_inputs=normalized,
        )
    ]


def difference(first, second, named, apart):
    """How far two verified figures are apart, the first against the second.

    named are the two as the question names them. apart says whether it asks how far
    apart they are, or how much more or less the first is than the second.
    """
    numbers, unit = amounts([first, second])
    inputs = [
        {key: fact.get(key) for key in ("value", "unit", "period", "header")}
        for fact in (first, second)
    ]
    normalized = (
        [{"value": str(number), "unit": unit} for number in numbers]
        if numbers is not None else []
    )
    if numbers is None:
        return [
            figure(
                "difference", status="no_amount", missing="差值未计算，数值不是金额",
                formula="first - second", inputs=inputs,
            )
        ]
    value = numbers[0] - numbers[1]
    if apart:
        text = f"{named[0]}与{named[1]}相差 {shown(abs(value))}{unit}"
    else:
        more = "多" if value >= 0 else "少"
        text = f"{named[0]}较{named[1]}{more} {shown(abs(value))}{unit}"
    return [figure(
        "difference", text=text, value=str(value), unit=unit,
        formula="first - second", inputs=inputs, normalized_inputs=normalized,
    )]


def ratio(
    numerator,
    denominator,
    *,
    label,
    formula,
    percent=True,
    inputs=None,
):
    """Compute a ratio from verified amounts, retaining its formula and inputs."""
    numbers, unit = amounts([numerator, denominator])
    input_facts = inputs or [numerator, denominator]
    normalized = (
        [{"value": str(value), "unit": unit} for value in numbers]
        if numbers is not None
        else []
    )
    if numbers is None:
        return [figure(
            "ratio", status="no_amount", missing=f"{label}未计算，输入不是金额",
            formula=formula, inputs=input_facts,
        )]
    if numbers[1] == 0:
        return [figure(
            "ratio", status="base_zero", missing=f"{label}未计算，分母为零",
            formula=formula, inputs=input_facts,
            normalized_inputs=normalized,
        )]
    if numbers[1] < 0:
        return [figure(
            "ratio", status="base_negative", missing=f"{label}未计算，分母为负值",
            formula=formula, inputs=input_facts,
            normalized_inputs=normalized,
        )]
    scale = Decimal(100) if percent else Decimal(1)
    result = (numbers[0] / numbers[1] * scale).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    result_unit = "%" if percent else "倍"
    return [figure(
        "ratio", text=f"{label}为 {result}{result_unit}", value=str(result),
        unit=result_unit, formula=formula, inputs=input_facts,
        normalized_inputs=normalized,
    )]


def uncomputed(kind, status, statement):
    """What was not computed, why, and under which status, where a figure would be."""
    return [figure(kind, status=status, missing=statement)]
