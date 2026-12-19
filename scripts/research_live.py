"""Budgeted client shared by report generation and optional evaluation."""
from decimal import Decimal
import json
import time
import httpx
from app.agent.research_context import encode


def load_deepseek(path):
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("Cannot read DeepSeek JSON configuration") from None
    if not isinstance(config, dict) or not all(
        isinstance(config.get(key), str) and config[key].strip()
        for key in ("api_key", "base_url", "model")
    ):
        raise ValueError(
            "Fill in api_key, base_url and model in the DeepSeek JSON file"
        )
    url = config["base_url"].strip().rstrip("/")
    if url not in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
        raise ValueError("Use the official DeepSeek HTTPS endpoint")
    return config["model"].strip(), config["api_key"].strip(), url


def append(path, row):
    with path.open("a", encoding="utf8") as f:
        print(encode(row), file=f, flush=True)


def spent(path):
    reservations = {}
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            r = json.loads(line)
            reservations[r["id"]] = r["micro"]
    return sum(reservations.values())


class Client:
    def __init__(self, args):
        model, key, url = load_deepseek(args.config)
        if model != "deepseek-flash":
            raise ValueError("unpriced model")
        if not 0 < args.budget <= 5 or not 2048 <= args.window <= 16000:
            raise ValueError("invalid budget or window")
        self.model = model
        self.http = httpx.Client(
            base_url=url, headers={"Authorization": "Bearer " + key}, timeout=90
        )
        self.path = args.out / "usage.jsonl"
        self.cap = int(args.budget * 1000000)
        self.window = args.window
        self.logs = []

    def balance(self):
        res = self.http.get("https://api.deepseek.com/user/balance")
        res.raise_for_status()
        return {
            x["currency"]: Decimal(x["total_balance"])
            for x in res.json()["balance_infos"]
        }

    def ask(self, system, ctx, planning, count):
        prompt = encode(ctx)
        maximum = 1400 if planning else 2600
        reserve = 2 * (len(system.encode()) + len(prompt.encode()) + 512) + 8 * maximum
        if spent(self.path) + reserve > self.cap:
            raise RuntimeError("cost budget")
        row = dict(
            id=time.time_ns(), micro=reserve, run=self.run, phase=ctx["task"]["tool"]
        )
        append(self.path, row)
        t = time.monotonic()
        r = self.http.post(
            "chat/completions",
            json=dict(
                model=self.model,
                temperature=0,
                max_tokens=maximum,
                thinking={"type": "disabled"},
                response_format={"type": "json_object"},
                messages=[
                    dict(role="system", content=system),
                    dict(role="user", content=prompt),
                ],
            ),
        )
        r.raise_for_status()
        data = r.json()
        usage = data["usage"]
        n = usage["prompt_tokens"]
        out = usage["completion_tokens"]
        hit = usage.get("prompt_cache_hit_tokens", 0)
        self.last = dict(
            input_tokens=n,
            output_tokens=out,
            sections=dict(
                system=count(system), **{k: count(encode(v)) for k, v in ctx.items()}
            ),
        )
        row.update(
            micro=2 * (n - hit) + (hit + 24) // 25 + 8 * out,
            usage=usage,
            model=data["model"],
            seconds=round(time.monotonic() - t, 2),
            **self.last,
        )
        append(self.path, row)
        self.logs.append(row)
        if n > self.window:
            raise RuntimeError("API window exceeded")
        if data["choices"][0]["finish_reason"] == "length":
            raise RuntimeError("model output truncated")
        return json.loads(data["choices"][0]["message"]["content"])
