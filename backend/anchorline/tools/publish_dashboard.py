"""Only publish the read-only paper pilot projection. Use a local, private API."""
import argparse
import base64
import gzip
import json
import time
from datetime import date, datetime, timezone
from functools import lru_cache
import re

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotenv import dotenv_values

HOST = "https://anchorline-capital-kappa.vercel.app"
OMIT = set("""provider_metadata details hostname last_error last_error_message raw raw_response
    originating_email_id email_id related_email_id command_id provider_message_id request_id
    account_id broker_order_id client_order_id enriched_snapshot excerpt body auth_results
    header headers description correlation_id locked_by extracted_content payload_raw
    original_message user_email notes""".split())


def clean(value):
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items() if k not in OMIT}
    if isinstance(value, str) and ("@" in value or "Bearer " in value):
        return "[private]"
    return value


def audit_summary(entries):
    fields = ("audit_id", "timestamp", "component", "action", "entity_type", "new_state", "success", "hash")
    return [{k: e.get(k) for k in fields} for e in entries]


@lru_cache(maxsize=1)
def market_client():
    from anchorline.core.config import get_settings
    from anchorline.providers.broker.alpaca import AlpacaMarketData
    cfg = get_settings()
    return AlpacaMarketData(cfg.ALPACA_PAPER_API_KEY, cfg.ALPACA_PAPER_API_SECRET,
                            cfg.ALPACA_DATA_BASE_URL, cfg.ALPACA_MARKET_DATA_FEED)


def update_breakouts(pipeline):
    market = pipeline["market"]
    try:
        candidates = [x["symbol"] for x in market["review"]] + [
            o["ticker"] for o in pipeline["opportunities"]
            if o.get("proposed_action") in ("MONITOR", "OPEN_LONG_CANDIDATE")]
        tickers = list(dict.fromkeys(t for t in candidates if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,8}", t)))[:40]
        dates = [date.fromisoformat(v) for v in market["previous_sessions"]]
        market["breakouts"] = market_client().scan_breakouts(
            tickers, dates, datetime.fromisoformat(market["opens"]),
            datetime.fromisoformat(market["closes"]), datetime.now(timezone.utc))
    except Exception as exc:
        print("Breakout scan unavailable", type(exc).__name__, flush=True)
        market["breakouts"] = []
        market["scan_error"] = True


def snapshot():
    pages = {}
    with httpx.Client(base_url="http://127.0.0.1:8100/api/", timeout=20, trust_env=False) as c:
        def get(path):
            return c.get(path).raise_for_status().json()

        def view(name, fid=None):
            r = c.post("auth/view", json={"view": name, "family_id": fid}).raise_for_status()
            c.headers["Authorization"] = "Bearer " + r.json()["token"]

        view("head")
        pages["ready"] = get("ready")
        if pages["ready"]["environment"] != "PAPER":
            raise ValueError("Wrong environment")
        for path in ("head/risk", "head/learning",
                     "head/costs", "head/pipeline", "head/system", "executive/summary"):
            pages[path] = get(path)
        pages["head/intelligence"] = get("head/intelligence?limit=40")
        for e in pages["head/intelligence"]["events"]:
            e.pop("facts", None)
        for o in pages["head/pipeline"]["opportunities"][:40]:
            path = "head/decision/" + o["opportunity_id"]
            decision = get(path)
            decision.update(audit=audit_summary(decision["audit"]), broker_orders=[])
            for analysis in decision["agent_analyses"]:
                if not analysis.get("valid"):
                    analysis["output"] = {}
                analysis.pop("validation_errors", None)
            pages[path] = decision
        system = pages["head/system"]
        system["recent_audit"] = audit_summary(system["recent_audit"])
        system["workers"] = [w for w in system["workers"] if w["status"] != "STOPPED"
                             and time.time() - datetime.fromisoformat(w["last_heartbeat"]).timestamp() < 120]
        for job in system["recent_jobs"]:
            job.pop("payload", None)
        reports = get("head/email")["reports"]
        fields = ("report_id", "report_type", "report_date", "delivery_status", "generated_at",
                  "narrative_source", "send_attempts", "subject")
        pages["head/email"] = dict(messages=[], commands=[], policy_changes=[], reports=[
            {k:r.get(k) for k in fields} for r in reports if r["report_type"] in {"DAILY", "STATUS", "CLOSING"}])
        pages["families"] = get("families")
        for index, record in enumerate(pages["families"]["families"], 1):
            record.update(family_id=f"example-{index}", display_name=f"Family {index:02d}")
        update_breakouts(pages["head/pipeline"])
        # Fetch time-sensitive data after slower research requests, before changing roles.
        for path in ("head/portfolio", "head/overview", "sync"):
            pages[path] = get(path)
        family = get("auth/views")["families"][0]
        view("family", family["family_id"])
        sample = get("family/me")
        sample["allocation"]["family_id"] = "sample"
        pages["family/me"] = sample
    return clean(pages)


def publish(url):
    env = dotenv_values(".env")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(env["DASHBOARD_SIGNING_SEED"]))
    pages = snapshot()
    stamp = int(time.time()*1000)
    raw = json.dumps(dict(stamp=stamp, pages=pages), separators=(",", ":"))
    for name, value in env.items():
        if value and len(value) > 7 and any(k in name for k in ("KEY", "TOKEN", "SECRET", "PASSWORD", "SEED", "CLIENT_ID")):
            if value in raw:
                raise ValueError("Refusing private data")
    data = base64.b64encode(gzip.compress(raw.encode()))
    sig = base64.b64encode(key.sign(data)).decode()
    with httpx.Client(timeout=30) as client:
        r = client.post(url+"/api/publish", content=data, headers={"x-signature": sig})
        print("Update", r.status_code, len(data), flush=True)
        r.raise_for_status()
        check = client.get(url+"/api/sync").raise_for_status().json()
        if check.get("published_at") != datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"):
            raise ValueError("Dashboard verification failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    if args.loop and not args.local:
        import threading
        from anchorline.tools.desk import run
        threading.Thread(target=run, daemon=True, name="owner-desk").start()
    while True:
        try:
            publish("http://127.0.0.1:3100" if args.local else HOST)
        except Exception as exc:
            print("Update failed", type(exc).__name__, flush=True)
            if not args.loop:
                raise SystemExit(1)
        if not args.loop:
            break
        time.sleep(20)
