"""Supervise the private API, paper pilot and dashboard publisher."""
import fcntl
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url
from anchorline.core.config import get_settings
from anchorline.core.util import NY, utcnow


def main():
    os.umask(0o077)
    cfg = get_settings()
    if cfg.RUN_MODE != "PAPER" or cfg.ALPACA_PAPER_BASE_URL != "https://paper-api.alpaca.markets":
        raise SystemExit("Only paper mode is supported")
    url = make_url(cfg.DATABASE_URL)
    runtime = Path.cwd() / ".neon-runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    local = url.get_backend_name() == "sqlite"
    if local:
        path = Path.cwd() / "anchorline_local.db"
        if (url.database != str(path) or url.query or path.is_symlink() or not path.is_file()
                or path.stat().st_mode & 0o077 or Path(".env").stat().st_mode & 0o077):
            raise SystemExit("Expected the private, existing local paper ledger")
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            marker = db.execute("SELECT value FROM system_meta WHERE key='environment'").fetchone()
            if marker != ("PAPER",) or db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise SystemExit("Local ledger failed validation")
        db.close()
    else:
        env = dotenv_values(".env")
        if (not make_url(env["NEON_DATABASE_URL"]).host.endswith(".neon.tech")
                or url.query.get("host") != str(runtime)):
            raise SystemExit("Unexpected database transport")
    lock = (runtime / "supervisor").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    processes = {}
    services = {
        **({} if local else {"transport": ["anchorline.tools.neon_socket"]}),
        "api": ["uvicorn", "anchorline.api.app:get_app", "--factory", "--host", "127.0.0.1",
                "--port", "8100", "--no-access-log"],
        "pilot": ["anchorline.scheduler.pilot"],
        "publisher": ["anchorline.tools.publish_dashboard", "--loop"],
    }

    def stop(*_):
        raise SystemExit()

    signal.signal(signal.SIGTERM, stop)
    try:
        while True:
            for name, args in services.items():
                if name == "pilot" and not cfg.PILOT_START_DATE <= utcnow().astimezone(NY).date() <= cfg.trading_end:
                    continue
                if name in processes and processes[name].poll() is None:
                    continue
                child_env = dict(os.environ)
                if name == "api":
                    child_env["OPEN_DASHBOARD_ACCESS"] = "true"
                processes[name] = subprocess.Popen([sys.executable, "-m", *args], env=child_env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print(name, processes[name].pid, flush=True)
                time.sleep(4 if name == "api" else 2)
            time.sleep(10)
    finally:
        for proc in reversed(list(processes.values())):
            if proc.poll() is None:
                proc.terminate()


if __name__ == "__main__":
    main()
