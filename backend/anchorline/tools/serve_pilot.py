"""Supervise the local Neon transport, private API, bounded pilot and dashboard publisher."""
import fcntl
import os
import signal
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
    env = dotenv_values(".env")
    if cfg.RUN_MODE != "PAPER" or not make_url(env["NEON_DATABASE_URL"]).host.endswith(".neon.tech"):
        raise SystemExit("Only the Neon paper pilot is supported")
    runtime = Path.cwd() / ".neon-runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    if make_url(cfg.DATABASE_URL).query.get("host") != str(runtime):
        raise SystemExit("Unexpected database transport")
    lock = (runtime / "supervisor").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    processes = {}
    services = {
        "transport": ["anchorline.tools.neon_socket"],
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
                if name == "pilot" and not cfg.PILOT_START_DATE <= utcnow().astimezone(NY).date() <= cfg.PILOT_END_DATE:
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
