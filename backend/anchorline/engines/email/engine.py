"""Email Command Engine (spec 24): ten layers from collection to confirmation.

1 collection (cursor + dedupe)  2 sender authentication  3 intent classification
4 command extraction  5 schema validation  6 permanent-safety validation  7 conflict detection
8 policy versioning  9 policy synchronisation  10 confirmation email.
Unauthorized or suspicious emails never change anything. Emails are untrusted data.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anchorline.core.config import PERMANENT
from anchorline.core.resilience import retry_call
from anchorline.core.security import redact
from anchorline.core.util import NY, D, display_times, utcnow
from anchorline.database.audit import audit, emit
from anchorline.database.models import EmailCommand, EmailMessage, EmailReport, Position
from anchorline.domain.policy import PolicyViolation, apply_policy_change, get_active_policy
from anchorline.engines.email.parser import (
    INFO_COMMANDS, POLICY_COMMANDS, command_key, normalize_command, rule_based_parse,
)
from anchorline.engines.reliability.ops import get_meta, raise_incident, resolve_incident, set_meta
from anchorline.schemas.contracts import EmailIntent

OPEN_POSITION_STATES = ("OPEN", "PARTIALLY_CLOSED", "EXIT_REQUIRED", "EXIT_PENDING", "PENDING_ENTRY")

EXPLAIN = {
    "PERMANENT_EXPOSURE_ABOVE_10PCT": "The maximum exposure per stock can never exceed 10% of the portfolio (permanent rule).",
    "PERMANENT_HOLDING_ABOVE_3_SESSIONS": "The holding period must be between 1 and 3 trading sessions (permanent rule).",
    "PERMANENT_CASH_MUST_REMAIN_POSITIVE": "The cash reserve cannot be negative; cash must remain positive (permanent rule).",
    "PERMANENT_LIVE_TRADING_FORBIDDEN": "Live trading cannot be enabled; this system is permanently paper-only.",
    "EXPOSURE_MUST_BE_POSITIVE": "Exposure must be greater than zero.",
    "NO_OPEN_POSITION": "There is no open position in that ticker to close.",
    "RESTRICTION_NOT_FOUND": "No active restriction matches that ticker or sector.",
    "CONFLICTING_COMMANDS": "The email contains instructions that contradict each other; nothing was changed.",
    "CASH_RESERVE_ABOVE_CAPITAL": "The cash reserve cannot exceed the simulated capital.",
}


def sender_authenticated(msg_sender: str, auth: dict, authorized: str) -> tuple[bool, list[str]]:
    """Exact address match plus SPF/DKIM/DMARC pass with domain alignment. Display name is ignored."""
    reasons = []
    addr = (msg_sender or "").strip().lower()
    if addr != authorized.strip().lower():
        reasons.append("SENDER_NOT_AUTHORIZED")
    domain = authorized.split("@")[-1].lower()
    for k in ("spf", "dkim", "dmarc"):
        if str(auth.get(k, "")).lower() != "pass":
            reasons.append(f"{k.upper()}_NOT_PASS")
    if auth.get("dkim_domain") and str(auth["dkim_domain"]).lower() not in (domain,) and \
            not domain.endswith("." + str(auth["dkim_domain"]).lower()):
        reasons.append("DKIM_DOMAIN_MISALIGNED")
    if auth.get("dmarc_from_domain") and str(auth["dmarc_from_domain"]).lower() != domain:
        reasons.append("DMARC_DOMAIN_MISALIGNED")
    return not reasons, reasons


class EmailCommandEngine:
    component = "email_command_engine"

    def __init__(self, ctx):
        self.ctx = ctx
        self.settings = ctx.settings

    # ---------------------------------------------------------------- layer 1
    def collect(self, s: Session) -> list[EmailMessage]:
        if self.ctx.email is None or self.ctx.email.awaiting_credentials:
            return []
        cursor = get_meta(s, "email_cursor")
        try:
            items, new_cursor = self.ctx.email.fetch_new(cursor)
        except Exception as exc:  # noqa: BLE001
            raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key="email_fetch_failed",
                           description=f"Email collection failed: {str(exc)[:200]}")
            s.commit()
            return []
        stored = []
        for m in items:
            exists = s.execute(select(EmailMessage).where(EmailMessage.provider_message_id == m.provider_message_id)).scalar_one_or_none()
            if exists is None and m.rfc_message_id:
                exists = s.execute(select(EmailMessage).where(EmailMessage.rfc_message_id == m.rfc_message_id)).scalar_one_or_none()
            if exists:
                continue
            em = EmailMessage(provider_message_id=m.provider_message_id, rfc_message_id=m.rfc_message_id,
                              thread_id=m.thread_id, sender=m.sender_address.lower(), sender_display=m.sender_display[:320],
                              recipient=m.recipient, subject=m.subject[:1000], received_at=m.received_at,
                              body=m.body[:20000], auth_results=m.auth_results, is_simulated=m.is_simulated)
            try:
                with s.begin_nested():
                    s.add(em)
                stored.append(em)
            except IntegrityError:
                continue
        if new_cursor is not None:
            set_meta(s, "email_cursor", new_cursor)
        s.commit()
        return stored

    # ---------------------------------------------------------------- layers 2-10
    def process(self, s: Session, em: EmailMessage) -> dict:
        if em.processing_state not in ("RECEIVED", "PROCESSING"):
            return {"email_id": em.email_id, "state": em.processing_state, "skipped": True}
        em.processing_state = "PROCESSING"
        ok, reasons = sender_authenticated(em.sender, em.auth_results or {}, self.settings.AUTHORIZED_EMAIL_SENDER)
        em.authenticated, em.auth_failure_reasons = ok, reasons
        audit(s, component=self.component, action="EMAIL_AUTHENTICATION", entity_type="EMAIL", entity_id=em.email_id,
              success=ok, reason_code=None if ok else reasons[0], details={"reasons": reasons})
        if not ok:
            em.processing_state = "REJECTED_UNAUTHORIZED"
            em.intent = "UNAUTHORIZED"
            if "SENDER_NOT_AUTHORIZED" not in reasons:
                # looks like the authorized address but failed authentication: possible spoofing
                raise_incident(s, severity="HIGH", component=self.component, dedupe_key=f"email_spoof_{em.email_id}",
                               description="Email claiming the authorized sender failed SPF/DKIM/DMARC; ignored.",
                               affected=[em.email_id])
            s.commit()
            return {"email_id": em.email_id, "state": em.processing_state, "reasons": reasons}

        intent = self._classify(s, em)
        em.intent = intent["intent"]
        result: dict = {"email_id": em.email_id, "intent": em.intent}
        if em.intent == "SUSPICIOUS":
            em.processing_state = "REJECTED_SUSPICIOUS"
            raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key=f"email_suspicious_{em.email_id}",
                           description="Authorized-sender email contained disallowed/injection-like content; no action taken.",
                           affected=[em.email_id])
            self._reply(s, em, "Instruction not applied",
                        "Your email contained content that the system is not permitted to act on (for example requests "
                        "to change credentials, disable safeguards, enable live trading, or embedded code). Nothing was changed.")
            s.commit()
            return {**result, "state": em.processing_state}
        if em.intent in ("AMBIGUOUS", "CLARIFICATION") or intent.get("ambiguous_elements"):
            em.processing_state = "CLARIFICATION_REQUESTED"
            self._reply(s, em, "Clarification needed",
                        "I could not apply your instruction safely because it is ambiguous:\n- "
                        + "\n- ".join(intent.get("ambiguous_elements") or ["no specific supported instruction found"])
                        + "\n\nSupported instructions include: set maximum exposure per stock to N% (max 10%), set minimum "
                          "cash reserve to $N, set maximum holding period to N sessions (max 3), stop/resume new positions, "
                          "do not trade TICKER, avoid SECTOR sector, remove restriction on TICKER, close TICKER position, "
                          "review positions, send portfolio report. Nothing was changed.")
            s.commit()
            return {**result, "state": em.processing_state}
        if em.intent == "UNRELATED" or not intent.get("commands"):
            em.processing_state = "NO_ACTION"
            s.commit()
            return {**result, "state": em.processing_state}

        # layer 5 schema validation
        cmds, rows = [], []
        for c in intent["commands"]:
            n, errs = normalize_command(c)
            row = EmailCommand(email_id=em.email_id, command_type=(n or c).get("type", "UNKNOWN") if isinstance(c, dict) else "UNKNOWN",
                               parameters=(n or {}).get("params", {}), validation_status="PENDING" if n else "REJECTED_SCHEMA",
                               validation_errors=errs)
            s.add(row)
            rows.append((row, n))
            if n:
                cmds.append(n)
        s.flush()
        valid_rows = [(r, n) for r, n in rows if n]
        if not valid_rows:
            em.processing_state = "REJECTED_INVALID"
            self._reply(s, em, "Instruction not applied", "No supported instruction could be validated. Nothing was changed.")
            s.commit()
            return {**result, "state": em.processing_state}

        # layer 7 conflict detection (within the email)
        conflict = self._conflicts([n for _, n in valid_rows])
        if conflict:
            for r, _ in valid_rows:
                r.validation_status, r.validation_errors = "REJECTED_CONFLICT", [conflict]
            em.processing_state = "REJECTED_CONFLICT"
            self._reply(s, em, "Conflicting instructions", EXPLAIN["CONFLICTING_COMMANDS"] + f" ({conflict})")
            s.commit()
            return {**result, "state": em.processing_state}

        policy_rows = [(r, n) for r, n in valid_rows if n["type"] in POLICY_COMMANDS]
        info_rows = [(r, n) for r, n in valid_rows if n["type"] in INFO_COMMANDS]
        lines: list[str] = []
        applied_pv = None
        if policy_rows:
            delta, errs = self._delta(s, [n for _, n in policy_rows])
            if errs:
                for r, _ in policy_rows:
                    r.validation_status, r.validation_errors = "REJECTED_UNSAFE", errs
                lines += [f"Not applied: {EXPLAIN.get(e, e)}" for e in errs]
            else:
                try:
                    pv, pc = apply_policy_change(s, delta, originating_email_id=em.email_id,
                                                 command_id=policy_rows[0][0].command_id)
                    applied_pv = pv
                    for r, _ in policy_rows:
                        r.validation_status, r.policy_version_id = "APPLIED", pv.policy_version_id
                    lines.append(f"Applied as policy version {pv.version_number}. We changed "
                                 + ", ".join(f"{k.replace('_', ' ')} from {pc.previous_values.get(k)} to {pc.new_values.get(k)}" for k in pc.changed_fields))
                except PolicyViolation as pvx:
                    for r, _ in policy_rows:
                        r.validation_status, r.validation_errors = "REJECTED_UNSAFE", pvx.codes
                    lines += [f"Not applied: {EXPLAIN.get(e, e)}" for e in pvx.codes]
        s.commit()
        sync = self.synchronize(s, applied_pv, [n for _, n in policy_rows]) if applied_pv else {}
        if sync:
            if sync.get("pending_entries_cancelled_or_cancel_requested"):
                lines.append(f"Pending orders flagged for cancellation: {sync['pending_entries_cancelled_or_cancel_requested']}.")
        for r, n in info_rows:
            r.validation_status = "APPLIED"
            if n["type"] == "REQUEST_PORTFOLIO_REPORT":
                set_meta(s, "on_demand_report_requested", {"email_id": em.email_id, "at": self.ctx.now().isoformat()})
                lines.append("A portfolio report has been queued and will be emailed shortly.")
            else:
                set_meta(s, "position_review_requested", {"email_id": em.email_id, "at": self.ctx.now().isoformat()})
                lines.append("A thesis review of all open positions has been queued; results will appear in the next report.")
        em.processing_state = "APPLIED" if any(r.validation_status == "APPLIED" for r, _ in valid_rows) else "REJECTED_UNSAFE"
        t = display_times(self.ctx.now())
        self._reply(s, em, "Pilot update applied" if em.processing_state == "APPLIED" else "Pilot rules unchanged",
                    "\n".join(lines) + f"\n\nEffective: {t['ist']} / {t['new_york']} / {t['utc']}"
                    + "\nPermanent rules (paper trading only, max 10% per stock, max 3 sessions, positive cash, verified news) always apply.")
        emit(s, event_type="EMAIL_INSTRUCTION_PROCESSED", entity_id=em.email_id, producer=self.component,
             payload={"state": em.processing_state})
        s.commit()
        return {**result, "state": em.processing_state, "lines": lines, "sync": sync}

    # ---------------------------------------------------------------- helpers
    def _classify(self, s: Session, em: EmailMessage) -> dict:
        """Deterministic parse cross-checked with the AI classifier when available."""
        rb = rule_based_parse(em.subject, em.body)
        if rb["intent"] == "SUSPICIOUS":
            return rb
        llm = self.ctx.llm_primary
        if llm is None or llm.awaiting_credentials:
            return rb
        from anchorline.engines.intelligence.llm_runner import run_llm_task
        run = run_llm_task(s, self.ctx, task="email_intent", schema=EmailIntent,
                           payload={"subject": em.subject, "body": em.body}, opportunity_id=None,
                           input_version=em.email_id, agent="email_intent")
        if run.output is None:
            return rb
        ai = run.output.model_dump()
        if ai["intent"] == "SUSPICIOUS":
            return ai
        ai_norm = {command_key(n) for n, _ in (normalize_command(c) for c in ai.get("commands", [])) if n}
        rb_norm = {command_key(n) for n, _ in (normalize_command(c) for c in rb.get("commands", [])) if n}
        if rb_norm and ai_norm and rb_norm != ai_norm:
            return {"intent": "AMBIGUOUS", "commands": [],
                    "ambiguous_elements": ["the instruction could be read in more than one way; please restate it precisely"]}
        if rb_norm:
            return rb
        return ai

    @staticmethod
    def _conflicts(cmds: list[dict]) -> str | None:
        types = [c["type"] for c in cmds]
        if "ENABLE_NEW_POSITIONS" in types and "DISABLE_NEW_POSITIONS" in types:
            return "ENABLE and DISABLE new positions in the same email"
        for t in ("SET_MAX_STOCK_EXPOSURE", "SET_MIN_CASH_RESERVE", "SET_MAX_HOLDING_SESSIONS"):
            vals = {str(c["params"]) for c in cmds if c["type"] == t}
            if len(vals) > 1:
                return f"multiple different values for {t}"
        restricted = {c["params"]["ticker"] for c in cmds if c["type"] == "RESTRICT_TICKER"}
        removed = {c["params"]["target"].upper() for c in cmds if c["type"] == "REMOVE_AUTHORIZED_RESTRICTION"}
        if restricted & removed:
            return "restrict and unrestrict the same ticker"
        return None

    def _delta(self, s: Session, cmds: list[dict]) -> tuple[dict, list[str]]:
        vals = dict(get_active_policy(s).values)
        delta: dict = {}
        errs: list[str] = []
        for c in cmds:
            t, p = c["type"], c["params"]
            if t == "SET_MAX_STOCK_EXPOSURE":
                pct = D(p["percent"])
                delta["max_stock_exposure_pct"] = str(pct)
                # entry target keeps the 10% buffer below the cap (9% under the default 10% cap)
                delta["entry_target_exposure_pct"] = str((pct * Decimal("0.9")).quantize(Decimal("0.01")))
            elif t == "SET_MIN_CASH_RESERVE":
                if D(p["usd"]) >= PERMANENT.initial_portfolio_usd:
                    errs.append("CASH_RESERVE_ABOVE_CAPITAL")
                delta["min_cash_reserve_usd"] = p["usd"]
            elif t == "SET_MAX_HOLDING_SESSIONS":
                delta["max_holding_sessions"] = p["sessions"]
            elif t == "DISABLE_NEW_POSITIONS":
                delta["new_positions_enabled"] = False
            elif t == "ENABLE_NEW_POSITIONS":
                delta["new_positions_enabled"] = True
            elif t == "RESTRICT_TICKER":
                delta["restricted_tickers"] = sorted(set(delta.get("restricted_tickers", vals.get("restricted_tickers", []))) | {p["ticker"]})
            elif t == "RESTRICT_SECTOR":
                delta["restricted_sectors"] = sorted(set(delta.get("restricted_sectors", vals.get("restricted_sectors", []))) | {p["sector"]})
            elif t == "REMOVE_AUTHORIZED_RESTRICTION":
                tk = set(delta.get("restricted_tickers", vals.get("restricted_tickers", [])))
                sc = set(delta.get("restricted_sectors", vals.get("restricted_sectors", [])))
                tg = p["target"]
                if tg.upper() in tk:
                    delta["restricted_tickers"] = sorted(tk - {tg.upper()})
                elif tg.title() in sc:
                    delta["restricted_sectors"] = sorted(sc - {tg.title()})
                else:
                    errs.append("RESTRICTION_NOT_FOUND")
            elif t == "CLOSE_POSITION":
                pos = s.execute(select(Position).where(Position.ticker == p["ticker"], Position.status.in_(
                    ["OPEN", "PARTIALLY_CLOSED", "EXIT_REQUIRED", "EXIT_PENDING"]))).scalars().all()
                if not pos:
                    errs.append("NO_OPEN_POSITION")
                else:
                    cur = set(delta.get("requested_closures", vals.get("requested_closures", [])))
                    delta["requested_closures"] = sorted(cur | {x.position_id for x in pos})
        if "max_stock_exposure_pct" in delta and D(delta["max_stock_exposure_pct"]) > PERMANENT.max_stock_exposure_fraction * 100:
            errs.append("PERMANENT_EXPOSURE_ABOVE_10PCT")
        return delta, sorted(set(errs))

    def synchronize(self, s: Session, pv, cmds: list[dict]) -> dict:
        """Layer 9: make every component honour the new version before any further trading decision.

        Risk approvals are bound to the policy version and become invalid automatically
        (``RiskEngine.approval_valid`` compares versions). Pending entries that the new policy
        forbids are cancelled; open positions are re-evaluated by the exit engine.
        """
        from anchorline.engines.execution.executor import ExecutionEngine
        from anchorline.engines.exits.exit_engine import ExitEngine

        exe = ExecutionEngine(self.ctx)
        out: dict = {"policy_version": pv.version_number}
        vals = pv.values
        canceled = []
        if not vals.get("new_positions_enabled", True):
            canceled += exe.cancel_open_entry_orders(s, "NEW_POSITIONS_DISABLED")
        for tk in vals.get("restricted_tickers", []):
            canceled += exe.cancel_open_entry_orders(s, "TICKER_RESTRICTED", ticker=tk)
        if any(c["type"] in ("SET_MAX_STOCK_EXPOSURE", "SET_MIN_CASH_RESERVE") for c in cmds):
            canceled += exe.cancel_open_entry_orders(s, "POLICY_LIMIT_CHANGED")
        out["pending_entries_cancelled_or_cancel_requested"] = len(set(canceled))
        for p in s.execute(select(Position).where(Position.status.in_(["OPEN", "PARTIALLY_CLOSED"]))).scalars():
            p.current_policy_version = pv.policy_version_id
        try:
            actions = ExitEngine(self.ctx).mandatory_scan(s)
            out["position_actions"] = len(actions)
        except Exception as exc:  # noqa: BLE001 - exit engine will run again on its schedule
            out["position_actions"] = f"deferred: {str(exc)[:120]}"
        audit(s, component=self.component, action="POLICY_SYNCHRONIZED", entity_type="POLICY",
              entity_id=pv.policy_version_id, policy_version_id=pv.policy_version_id, details=out)
        s.commit()
        return out

    def _reply(self, s: Session, em: EmailMessage, title: str, text: str) -> EmailReport:
        key = f"confirm:{em.email_id}"
        rep = s.execute(select(EmailReport).where(EmailReport.report_key == key)).scalar_one_or_none()
        if rep:
            return rep
        env = "PAPER" if self.ctx.mode == "PAPER" else "SIMULATION"
        body = f"Hi Karthik,\n\nThank you for your note.\n{text}\n\nRegards,\nAnchorline Capital"
        rep = EmailReport(report_key=key, report_type="CONFIRMATION", recipient=self.settings.AUTHORIZED_EMAIL_SENDER,
                          subject=title if env == "PAPER" else f"[SIMULATION] {title}", body=body,
                          environment=env, related_email_id=em.email_id, data={"title": title})
        s.add(rep)
        s.flush()
        self.deliver(s, rep, in_reply_to=em.rfc_message_id)
        return rep

    def deliver(self, s: Session, rep: EmailReport, in_reply_to: str | None = None) -> bool:
        if rep.delivery_status == "SENT":
            return True
        if self.ctx.email is None or self.ctx.email.awaiting_credentials:
            rep.delivery_status, rep.last_error = "AWAITING_CREDENTIALS", "email provider not configured"
            return False
        rep.send_attempts += 1
        try:
            mid = retry_call(lambda: self.ctx.email.send(rep.recipient, rep.subject, rep.body,
                                                          idempotency_key=rep.report_key, in_reply_to=in_reply_to),
                             attempts=3, base_delay=0.05 if self.ctx.mode == "SIMULATION" else 2.0)
            rep.provider_message_id, rep.delivery_status, rep.last_error = mid, "SENT", None
            resolve_incident(s, f"email_send_{rep.report_key}"[:120], "Delivery confirmed")
            if rep.report_type == "DAILY":
                resolve_incident(s, f"daily_report_late:{rep.report_date}", "Delivery confirmed")
            audit(s, component=self.component, action="EMAIL_SENT", entity_type="EMAIL_REPORT", entity_id=rep.report_id,
                  details={"type": rep.report_type, "provider_message_id": mid})
            return True
        except Exception as exc:  # noqa: BLE001
            rep.delivery_status, rep.last_error = "RETRY_PENDING", redact(exc)[:300]
            raise_incident(s, severity="MEDIUM", component=self.component, dedupe_key=f"email_send_{rep.report_key}"[:120],
                           description=f"Email delivery failed for {rep.report_type}; will retry.", affected=[rep.report_id])
            return False

    def retry_pending(self, s: Session) -> int:
        n = 0
        for rep in s.execute(select(EmailReport).where(EmailReport.delivery_status.in_(["RETRY_PENDING", "PENDING", "AWAITING_CREDENTIALS"]),
                                                       EmailReport.send_attempts < 8).with_for_update(skip_locked=True)).scalars().all():
            if rep.report_type == "CLOSING":
                continue  # only the closing worker may retry within the approved window
            if rep.report_type == "DAILY" and rep.report_date:
                from anchorline.scheduler.calendar import session_on
                session = session_on(s, rep.report_date)
                now = self.ctx.now()
                if rep.report_date < now.astimezone(NY).date() or (session and now >= session.close_utc):
                    rep.delivery_status = "EXPIRED"
                    continue
                if not session or rep.report_date != now.astimezone(NY).date():
                    continue
            if self.deliver(s, rep):
                n += 1
        s.commit()
        return n

    def run(self, s: Session) -> list[dict]:
        self.collect(s)
        out = []
        for em in s.execute(select(EmailMessage).where(EmailMessage.processing_state.in_(["RECEIVED", "PROCESSING"]))
                            .order_by(EmailMessage.received_at)).scalars().all():
            out.append(self.process(s, em))
        self.retry_pending(s)
        return out
