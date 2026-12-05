"""Start all five services (Ctrl+C stops them). Logs go to logs/<service>.log.
    python scripts/run_all.py            # start
    python scripts/run_all.py --reset    # wipe local databases first (fresh seed)
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from packages.contracts.config import PORTS  # noqa: E402

ORDER = ["merchant", "payments", "wall", "agent", "gateway"]


def main() -> None:
    if not (ROOT / "secrets" / "public" / "keys.json").exists():
        subprocess.check_call([sys.executable, str(ROOT / "scripts" / "gen_keys.py")])
    if "--reset" in sys.argv:
        for f in (ROOT / "data").glob("*.db*"):
            f.unlink()
    (ROOT / "logs").mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    procs = []
    for s in ORDER:
        log = open(ROOT / "logs" / f"{s}.log", "a", encoding="utf-8")
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", f"apps.{s}.main:app", "--host", "127.0.0.1", "--port", str(PORTS[s])],
                             cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        procs.append((s, p))
    deadline = time.time() + 40
    pending = set(ORDER)
    while pending and time.time() < deadline:
        for s in list(pending):
            try:
                if httpx.get(f"http://127.0.0.1:{PORTS[s]}/health", timeout=1).status_code == 200:
                    pending.discard(s)
            except httpx.HTTPError:
                pass
        time.sleep(0.5)
    for s, p in procs:
        state = "DOWN (see logs/%s.log)" % s if s in pending else "up"
        print(f"  {s:<9} :{PORTS[s]}  {state}")
    print("\nOpen http://localhost:8000  (lab: http://localhost:8000/lab). Ctrl+C to stop.", flush=True)
    try:
        while all(p.poll() is None for _, p in procs):
            time.sleep(1)
        for s, p in procs:
            if p.poll() is not None:
                print(f"{s} exited with {p.returncode}; see logs/{s}.log")
    except KeyboardInterrupt:
        pass
    finally:
        for _, p in procs:
            p.terminate()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    main()
