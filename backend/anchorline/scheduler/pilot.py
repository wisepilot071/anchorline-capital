"""Run the paper pilot from the project root with PYTHONPATH=backend."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from anchorline.core.config import get_settings, PERMANENT
from anchorline.core.util import NY, utcnow


def main():
    os.umask(0o077)
    cfg = get_settings()
    if (cfg.RUN_MODE != "PAPER" or cfg.ALPACA_PAPER_BASE_URL != "https://paper-api.alpaca.markets"
            or cfg.AUTHORIZED_EMAIL_SENDER != PERMANENT.authorized_sender
            or cfg.DAILY_REPORT_RECIPIENT != PERMANENT.report_recipient):
        raise SystemExit("Unexpected pilot configuration")
    import fcntl
    lock = Path("/tmp/anchorline-pilot.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    children = {}
    services = {"master": [], "risk": ["critical,execution"], "mail": ["email,reporting"],
                "research": ["research"], "system": ["system,learning"]}
    def stop(*_):
        raise SystemExit()
    signal.signal(signal.SIGTERM, stop)
    try:
        while cfg.PILOT_START_DATE <= utcnow().astimezone(NY).date() <= cfg.PILOT_END_DATE:
            for name, queues in services.items():
                if name in children and children[name].poll() is None:
                    continue
                args = (["anchorline.workers.worker", "--poll", "5", "--queues", *queues] if queues
                        else ["anchorline.scheduler.master"])
                children[name] = subprocess.Popen([sys.executable, "-m", *args],
                                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print("Started", name, flush=True)
                time.sleep(2)
            time.sleep(10)
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()


if __name__ == "__main__":
    main()
