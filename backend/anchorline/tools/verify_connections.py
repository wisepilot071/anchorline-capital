"""Genuine, read-only connection tests for every configured provider (spec 41: "how to verify the
connection"). Prints provider / status / auth / verified / missing variable NAMES only — never a
secret value, never a response body. Places no orders and sends no email.

    RUN_MODE=PAPER python -m anchorline.tools.verify_connections            # print only
    RUN_MODE=PAPER python -m anchorline.tools.verify_connections --persist  # also record in provider_health

Exit code 0 only when every MANDATORY provider has a verified connection.
"""
from __future__ import annotations

import argparse
import sys

# provider name -> mandatory for genuine paper operation
MANDATORY = {"alpaca_paper_broker": True, "alpaca_market_data": True, "alpaca_news": True, "sec_edgar": True,
             "sec_company_facts": False, "primary_llm": True, "secondary_llm": False, "trafilatura_http": True,
             "firecrawl": False, "gmail": True}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--persist", action="store_true", help="record results in the provider_health table")
    a = ap.parse_args(argv)

    from anchorline.core.config import get_settings
    from anchorline.core.context import build_context
    settings = get_settings()
    if settings.RUN_MODE != "PAPER":
        print("RUN_MODE is SIMULATION: simulated providers are not genuine integrations; nothing to verify.")
        return 2
    ctx = build_context(settings)
    rows, ok = [], True
    for p in ctx.providers():
        try:
            st = p.health_check()
        except Exception as exc:  # noqa: BLE001 - a crashing check is a failed check
            st = p.status
            st.status, st.last_error_class, st.connection_verified = "UNAVAILABLE", type(exc).__name__, False
        mandatory = MANDATORY.get(p.name, False)
        if mandatory and not st.connection_verified:
            ok = False
        rows.append((p.name, "mandatory" if mandatory else "optional", st.status, st.auth_status,
                     "yes" if st.connection_verified else "NO", ",".join(st.missing_credentials) or "-",
                     st.last_error_class or "-"))
    head = ("provider", "need", "status", "auth", "verified", "missing variables", "last error class")
    widths = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        print("  ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)))
    if a.persist:
        from anchorline.database.base import SessionLocal, init_engine
        from anchorline.engines.reliability.ops import persist_provider_health
        init_engine(settings.DATABASE_URL)
        s = SessionLocal()
        persist_provider_health(s, ctx, run_checks=False)
        s.commit()
        s.close()
    print("\nRESULT:", "all mandatory providers verified" if ok else "one or more MANDATORY providers NOT verified")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
