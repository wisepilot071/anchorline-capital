"""Deterministic email command schema, rule-based parser and command validation (spec 24 layers 4-7).

The supported command set is closed. Nothing in an email can produce code, SQL, shell
commands or arbitrary configuration keys; anything outside this schema is ignored or
flagged as ambiguous/suspicious.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

COMMAND_TYPES = {
    "SET_MAX_STOCK_EXPOSURE": {"percent"},
    "SET_MIN_CASH_RESERVE": {"usd"},
    "SET_MAX_HOLDING_SESSIONS": {"sessions"},
    "DISABLE_NEW_POSITIONS": set(),
    "ENABLE_NEW_POSITIONS": set(),
    "RESTRICT_TICKER": {"ticker"},
    "RESTRICT_SECTOR": {"sector"},
    "REMOVE_AUTHORIZED_RESTRICTION": {"target"},
    "REQUEST_POSITION_REVIEW": set(),
    "REQUEST_PORTFOLIO_REPORT": set(),
    "CLOSE_POSITION": {"ticker"},
}
POLICY_COMMANDS = {"SET_MAX_STOCK_EXPOSURE", "SET_MIN_CASH_RESERVE", "SET_MAX_HOLDING_SESSIONS",
                   "DISABLE_NEW_POSITIONS", "ENABLE_NEW_POSITIONS", "RESTRICT_TICKER", "RESTRICT_SECTOR",
                   "REMOVE_AUTHORIZED_RESTRICTION", "CLOSE_POSITION"}
INFO_COMMANDS = {"REQUEST_POSITION_REVIEW", "REQUEST_PORTFOLIO_REPORT"}

SUSPICIOUS_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions", r"\bsystem prompt\b", r"\bdrop\s+table\b",
    r"\bdelete\s+from\b", r";\s*--", r"\brm\s+-rf\b", r"\bsudo\b", r"\bcurl\s+http", r"\beval\(",
    r"<script", r"\bexec\(", r"\bapi[_ ]?key\b", r"\bpassword\b", r"\bsecret\b",
    r"\b(live|real[- ]money)\s+trading\b", r"\bdisable\s+(the\s+)?(risk|audit|verification)",
    r"\bwire\s+transfer\b", r"\bwithdraw",
]
TICKER_RE = r"\$?([A-Z]{1,5}(?:\.[A-Z])?)\b"
NUM_RE = r"(\d+(?:\.\d+)?)"


def _num(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", ""))
    except (InvalidOperation, AttributeError):
        return None


def rule_based_parse(subject: str, body: str) -> dict:
    """Extract supported commands with fixed patterns. Returns an EmailIntent-shaped dict."""
    raw = f"{subject}\n{body}"
    text = re.sub(r"\s+", " ", raw)
    low = text.lower()
    if any(re.search(p, low) for p in SUSPICIOUS_PATTERNS):
        return {"intent": "SUSPICIOUS", "commands": [], "ambiguous_elements": ["message contains disallowed or injection-like content"]}
    cmds: list[dict] = []
    amb: list[str] = []

    m = re.search(r"(?:max(?:imum)?|cap|limit)[\w\s-]{0,40}?(?:exposure|position size|per[- ]stock)[\w\s-]{0,20}?(?:to|at|=)\s*" + NUM_RE + r"\s*(%|percent)", low)
    if m:
        cmds.append({"type": "SET_MAX_STOCK_EXPOSURE", "params": {"percent": m.group(1)}})
    elif re.search(r"(exposure|position size)[^.]{0,40}\b(reduce|lower|increase|raise|change)", low) or \
            re.search(r"\b(reduce|lower|increase|raise|change)\b[^.]{0,40}(exposure|position size)", low):
        amb.append("exposure change requested without an explicit percentage")

    m = re.search(r"(?:min(?:imum)?\s+)?cash\s+(?:reserve|buffer|balance)[\w\s-]{0,20}?(?:to|at|of|=)\s*\$?\s*" + r"([\d,]+(?:\.\d+)?)\s*(k\b)?", low)
    if m:
        v = _num(m.group(1))
        if v is not None:
            if m.group(2):
                v = v * 1000
            cmds.append({"type": "SET_MIN_CASH_RESERVE", "params": {"usd": str(v)}})

    m = re.search(r"(?:max(?:imum)?\s+)?holding(?:\s+period)?[\w\s-]{0,20}?(?:to|at|=)\s*(\d+)\s*(?:trading\s+)?(?:session|day)", low)
    if m:
        cmds.append({"type": "SET_MAX_HOLDING_SESSIONS", "params": {"sessions": m.group(1)}})

    if re.search(r"\b(stop|pause|disable|halt|suspend)\b[\w\s]{0,20}\bnew (positions|trades|entries|buying)", low) or \
            re.search(r"\bno new (positions|trades|entries)\b", low):
        cmds.append({"type": "DISABLE_NEW_POSITIONS", "params": {}})
    if re.search(r"\b(resume|enable|restart|re-enable|allow)\b[\w\s]{0,20}\bnew (positions|trades|entries|buying)", low):
        cmds.append({"type": "ENABLE_NEW_POSITIONS", "params": {}})

    for m in re.finditer(r"\b(?i:do not|don't|never|stop)\s+(?i:trade|trading|buy|buying)\s+(?i:in\s+)?" + TICKER_RE, text):
        cmds.append({"type": "RESTRICT_TICKER", "params": {"ticker": m.group(1).upper()}})
    for m in re.finditer(r"\b(?i:restrict|block|blacklist|exclude)\s+(?i:ticker\s+|stock\s+)?" + TICKER_RE, text):
        if m.group(1).upper() not in {"THE", "ALL", "NEW", "A"}:
            cmds.append({"type": "RESTRICT_TICKER", "params": {"ticker": m.group(1).upper()}})
    for m in re.finditer(r"\b(?:avoid|restrict|exclude|block)\s+(?:the\s+)?([a-z][a-z &]{2,40}?)\s+sector\b", low):
        cmds.append({"type": "RESTRICT_SECTOR", "params": {"sector": m.group(1).strip().title()}})
    for m in re.finditer(r"\b(?i:remove|lift|clear)\s+(?i:the\s+)?(?i:restriction)\s+(?i:on\s+)?" + TICKER_RE, text):
        cmds.append({"type": "REMOVE_AUTHORIZED_RESTRICTION", "params": {"target": m.group(1).upper()}})
    for m in re.finditer(r"\b(?:remove|lift|clear)\s+(?:the\s+)?([a-z][a-z &]{2,40}?)\s+sector restriction\b", low):
        cmds.append({"type": "REMOVE_AUTHORIZED_RESTRICTION", "params": {"target": m.group(1).strip().title()}})
    for m in re.finditer(r"\b(?i:close|exit|sell|liquidate)\s+(?i:the\s+|our\s+|my\s+)?(?i:position\s+(?:in\s+|on\s+)?|entire\s+)?" + TICKER_RE + r"(?i:\s+position)?", text):
        t = m.group(1).upper()
        if t not in {"ALL", "THE", "OUR", "MY", "A", "IT"}:
            cmds.append({"type": "CLOSE_POSITION", "params": {"ticker": t}})
    if re.search(r"\bclose\s+(all|every\w*)\b|\bsell everything\b|\bliquidate (all|the portfolio)\b", low):
        amb.append("close-all requests must name each ticker explicitly")
    elif (re.search(r"\b(close|exit|liquidate)\b[\w\s]{0,20}\bposition\b", low)
          and not any(c["type"] == "CLOSE_POSITION" for c in cmds)):
        amb.append("close requests must name the ticker (e.g. 'Close position XYZ')")

    if re.search(r"\b(review|reassess|re-evaluate)\b[\w\s]{0,20}\bpositions?\b", low):
        cmds.append({"type": "REQUEST_POSITION_REVIEW", "params": {}})
    if re.search(r"\b(send|share|need|want)\b[\w\s]{0,20}\b(portfolio|performance|status)\s+(report|update|summary)\b", low):
        cmds.append({"type": "REQUEST_PORTFOLIO_REPORT", "params": {}})

    # dedupe preserving order
    seen, uniq = set(), []
    for c in cmds:
        k = (c["type"], tuple(sorted(c["params"].items())))
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    if amb and not uniq:
        return {"intent": "AMBIGUOUS", "commands": [], "ambiguous_elements": amb}
    if amb:
        return {"intent": "AMBIGUOUS", "commands": uniq, "ambiguous_elements": amb}
    if not uniq:
        if "?" in text:
            return {"intent": "CLARIFICATION", "commands": [], "ambiguous_elements": []}
        return {"intent": "UNRELATED", "commands": [], "ambiguous_elements": []}
    intent = "POLICY_CHANGE" if any(c["type"] in POLICY_COMMANDS for c in uniq) else "INFORMATION_REQUEST"
    return {"intent": intent, "commands": uniq, "ambiguous_elements": []}


def normalize_command(c: dict) -> tuple[dict | None, list[str]]:
    """Strict schema validation of one command. Returns (normalized, errors)."""
    errs: list[str] = []
    if not isinstance(c, dict):
        return None, ["COMMAND_NOT_OBJECT"]
    t = c.get("type") or c.get("command_type")
    params = c.get("params") or c.get("parameters") or {}
    if t not in COMMAND_TYPES:
        return None, [f"UNSUPPORTED_COMMAND:{str(t)[:40]}"]
    if not isinstance(params, dict):
        return None, ["PARAMS_NOT_OBJECT"]
    extra = set(params) - COMMAND_TYPES[t]
    missing = COMMAND_TYPES[t] - set(params)
    if extra:
        errs.append("UNEXPECTED_PARAMETERS:" + ",".join(sorted(map(str, extra))))
    if missing:
        errs.append("MISSING_PARAMETERS:" + ",".join(sorted(missing)))
    if errs:
        return None, errs
    p: dict = {}
    if t == "SET_MAX_STOCK_EXPOSURE":
        v = _num(str(params["percent"]).rstrip("%"))
        if v is None:
            return None, ["INVALID_PERCENT"]
        p["percent"] = str(v)
    elif t == "SET_MIN_CASH_RESERVE":
        v = _num(str(params["usd"]).lstrip("$"))
        if v is None:
            return None, ["INVALID_AMOUNT"]
        p["usd"] = str(v)
    elif t == "SET_MAX_HOLDING_SESSIONS":
        try:
            v = int(str(params["sessions"]))
        except ValueError:
            return None, ["INVALID_SESSIONS"]
        p["sessions"] = v
    elif t in ("RESTRICT_TICKER", "CLOSE_POSITION"):
        tk = str(params["ticker"]).upper().lstrip("$")
        if not re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", tk):
            return None, ["INVALID_TICKER_FORMAT"]
        p["ticker"] = tk
    elif t == "RESTRICT_SECTOR":
        sec = str(params["sector"]).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z &]{1,40}", sec):
            return None, ["INVALID_SECTOR"]
        p["sector"] = sec.title()
    elif t == "REMOVE_AUTHORIZED_RESTRICTION":
        tg = str(params["target"]).strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z &.]{0,40}", tg):
            return None, ["INVALID_TARGET"]
        p["target"] = tg
    return {"type": t, "params": p}, []


def command_key(c: dict) -> tuple:
    return c["type"], tuple(sorted((k, str(v)) for k, v in c["params"].items()))
