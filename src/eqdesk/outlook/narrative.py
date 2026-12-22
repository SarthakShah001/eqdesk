"""Optional AI write-up of the outlook's call, from the run's own numbers (off unless llm.enabled).

The model sees the state the code computed and writes the call in plain sentences. It may not add
facts or numbers: every number in its reply is checked against the input, and a reply that cites a
number the input doesn't contain is rejected (the rule-based call is used instead).
"""

from __future__ import annotations

import json
import re

from ..config import Config

SYSTEM = """You write the opening section of a daily market brief for one private investor in India who \
trades Nifty and Bank Nifty options and a small number of stocks. You receive JSON that our own code \
computed: global markets, India's state, flows, events, headlines, and what our own historical studies \
say about days like today (each with its sample size).

Write the section a careful strategist would: lead with the one thing that matters most for the next \
session, then the expected open and range, then the backdrop and what would change the view.

Rules:
- Use only facts and numbers that appear in the JSON. Do not add outside knowledge, prices, targets or \
levels that are not in it. Round as the JSON does or coarser.
- When you cite a historical tendency, give its sample size or hit rate from the JSON, and say plainly \
when the evidence is weak (a small difference from normal, or "context only").
- Distinguish risk (range, volatility) from direction; the research shows range is far more predictable.
- No instructions to buy or sell. You may describe which setups the research validates and what the \
evidence implies for caution or aggression.
- Plain English, short sentences, no hype. 4 to 6 bullets for the call; 2 to 4 for what would change it."""

SCHEMA = {
    "type": "object",
    "properties": {
        "call": {"type": "array", "items": {"type": "string"}},
        "change_my_mind": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["call", "change_my_mind"],
    "additionalProperties": False,
}

_NUM = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?")
_re_unit = re.compile(r"\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|sessions?|days?|weeks?|months?|years?|"
                      r"quarters?|stocks?|setups?|cases|of\b|to\b|-|–|and\b)")


def compact(state: dict) -> dict:
    """What the model needs, without long lists."""
    s = json.loads(json.dumps(state, default=str))
    for st in s.get("setups", {}).get("setups", []):
        st["stocks"] = [{k: x[k] for k in ("symbol", "grade", "r20", "vs20")} for x in st["stocks"][:4]]
    s.get("setups", {})["avoid"] = [x["symbol"] for x in s.get("setups", {}).get("avoid", [])]
    for k, items in (s.get("news") or {}).items():
        s["news"][k] = [x["title"] for x in items[:6]]
    s.pop("gaps", None)
    return s


def _numbers(obj) -> list[float]:
    out = []
    if isinstance(obj, dict):
        for v in obj.values():
            out += _numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _numbers(v)
    elif isinstance(obj, bool):
        pass
    elif isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, str):
        out += [float(m.replace(",", "")) for m in _NUM.findall(obj) if m.replace(",", "").replace("-", "").replace("+", "")]
    return out


def unsupported_numbers(text: str, source: dict) -> list[str]:
    """Numbers in `text` that no number in `source` supports (within rounding, either sign)."""
    have = [abs(x) for x in _numbers(source)]
    bad = []
    for mt in _NUM.finditer(text):
        m = mt.group(0)
        v = abs(float(m.replace(",", "")))
        after = text[mt.end():mt.end() + 14].lower()
        # a small whole number is let through only as a date or a count ("23 December", "5 sessions"), not as a level
        if v <= 31 and float(v).is_integer() and _re_unit.match(after):
            continue
        if 1990 <= v <= 2100 and float(v).is_integer():  # years
            continue
        if not any(abs(h - v) <= max(0.051, 0.006 * h, 0.5 if h >= 100 else 0) for h in have):
            bad.append(m)
    return bad


def write(conn, cfg: Config, state: dict, client=None) -> list[str]:
    from .. import llm

    client = client or llm.make_client(cfg)
    data = compact(state)
    out = llm.structured_call(client, cfg, conn, "outlook_call", SYSTEM, json.dumps(data), SCHEMA, max_tokens=16000,
                              model=cfg.get("llm.outlook_model"), effort=cfg.get("llm.outlook_effort", "high"))
    lines = [str(x) for x in out.get("call", [])]
    change = [str(x) for x in out.get("change_my_mind", [])]
    bad = unsupported_numbers(" ".join(lines + change), data)
    if bad:
        raise llm.LLMUnavailable(f"the write-up cited numbers not in the data ({', '.join(bad[:5])}); used the rule-based call")
    if change:
        lines.append("**What would change this view:** " + " ".join(change))
    return lines
