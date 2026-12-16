"""Signed relay for the public paper view. Never submits, cancels or retries orders."""
import base64
import json
import re
import time
from email.utils import parseaddr

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dotenv import dotenv_values
from sqlalchemy import select

from anchorline.bootstrap import init_database
from anchorline.core.context import build_paper_context, assert_environment
from anchorline.database.base import SessionLocal
from anchorline.database.models import EmailReport
from anchorline.engines.reliability.ops import get_meta, set_meta
from anchorline.engines.risk.allocation import BudgetError, allocations, set_allocation
from anchorline.providers.email.gmail import _plain_body
from anchorline.scheduler.calendar import current_or_next_session
from anchorline.tools.publish_dashboard import HOST


def public_text(value):
    value = re.sub(r"\S*#review=\S+|\S+@\S+", "[redacted]", value, flags=re.I)
    return re.sub(r"(https?://[^\s?#]+)[?#]\S+", r"\1", value, flags=re.I)


def letters(s, ctx, verified):
    copies = []
    rows = s.scalars(select(EmailReport).where(
        EmailReport.environment == "PAPER", EmailReport.delivery_status == "SENT",
        EmailReport.recipient == ctx.settings.DAILY_REPORT_RECIPIENT,
        EmailReport.report_type.in_(["CLOSING", "STATUS", "DAILY"])
    ).order_by(EmailReport.generated_at.desc()).limit(25))
    for r in rows:
        mid = r.provider_message_id
        if not mid or not re.fullmatch("[a-fA-F0-9]+", mid):
            continue
        if mid not in verified:
            try:
                m = ctx.email._api("GET", "/messages/" + mid, params={"format": "full"})
                headers = {v["name"].lower(): v["value"] for v in m["payload"]["headers"]}
                if ("SENT" not in m["labelIds"] or parseaddr(headers.get("to", ""))[1].lower() != r.recipient.lower()
                        or parseaddr(headers.get("from", ""))[1].lower() != ctx.settings.EMAIL_ADDRESS.lower()
                        or headers.get("subject") != r.subject):
                    continue
                body = _plain_body(m["payload"]).replace("\r\n", "\n").strip()
                # Private capabilities never travel with the archive.
                body = re.sub(r'https://\S+/head/email#review=\S+', '[private feedback link omitted]', body)
                if not body or "#review=" in body:
                    continue
                verified[mid] = {"id": r.report_id, "subject": public_text(r.subject), "body": public_text(body),
                                 "sent": int(m["internalDate"]), "kind": r.report_type}
            except Exception:
                continue
        copies.append(verified[mid])
    return copies


def handle(s, ctx, req):
    previous = get_meta(s, "desk_receipt", {})
    if req["id"] == previous.get("id"):
        return previous
    if not -5 <= time.time()-req["time"] < 120 or req["time"] < previous.get("time", 0):
        return None
    ack = {"id": req["id"], "time": req["time"], "ok": True}
    try:
        if req["op"] == "budget":
            ack["message"] = set_allocation(s, ctx, req)
        elif req["op"] == "format":
            pref = req["prefs"]
            if (pref["tone"] not in ("warm", "brief") or pref["order"] not in ("summary", "trades")
                    or pref["zone"] not in ("ET", "IST") or pref["rank"] not in ("time", "impact")
                    or not isinstance(pref["note"], str) or len(pref["note"]) > 500):
                raise ValueError("Invalid writing preferences.")
            set_meta(s, "closing_preferences", {k:pref[k] for k in ("tone","order","zone","rank","note")})
            ack["message"] = "Saved for future reports."
        else:
            return None
    except ValueError as exc:
        s.rollback()
        ack.update(ok=False, message=str(exc) if isinstance(exc, BudgetError) else "Invalid request.")
    except Exception:
        s.rollback()
        ack.update(ok=False, message="Could not confirm the change. Check the dashboard before trying again.")
    set_meta(s, "desk_receipt", ack)
    s.commit()
    return ack


def relay(client, key, data):
    data["stamp"] = int(time.time()*1000)
    raw = json.dumps(data, separators=(",", ":")).encode()
    signature = key.sign(b"paper-desk-v2\n"+raw)
    return client.post(HOST+"/api/desk", content=raw, headers={
        "x-desk-signature": base64.b64encode(signature).decode(), "content-type": "application/json"
    }).raise_for_status().json()


def run():
    env = dotenv_values(".env")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(env["DASHBOARD_SIGNING_SEED"]))
    ctx = build_paper_context()
    init_database(ctx.settings, create_tables=False)
    verified, last = {}, 0
    with httpx.Client(timeout=10) as client:
        while True:
            try:
                with SessionLocal() as s:
                    assert_environment(s, "PAPER")
                    ss = current_or_next_session(s, ctx.now())
                    packet = {"day": str(ss.day) if ss else "", "items": allocations(s, ss),
                              "prefs": {k:v for k,v in get_meta(s, "closing_preferences", {}).items()
                                        if k in ("tone", "order", "zone", "rank")},
                              "receipt": get_meta(s, "desk_receipt", {})}
                    if time.time()-last > 60:
                        packet["letters"] = letters(s, ctx, verified)
                        raw = json.dumps(packet)
                        for k,v in env.items():
                            if v and len(v)>7 and any(x in k for x in ("KEY","SECRET","TOKEN","SEED","PASSWORD","DATABASE_URL")) and v in raw:
                                raise ValueError("Refusing secret in letter")
                    s.rollback()
                    work = relay(client, key, packet)
                    if "letters" in packet:
                        last = time.time()
                    if work.get("command"):
                        handle(s, ctx, work["command"])
                time.sleep(1 if work.get("command") else 12)
            except Exception as exc:
                print("Paper dashboard sync unavailable",type(exc).__name__,flush=True)
                time.sleep(15)
