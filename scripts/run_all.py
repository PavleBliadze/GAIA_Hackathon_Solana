"""Start all six services (Ctrl+C stops them). Logs go to logs/<service>.log.
    python scripts/run_all.py            # start with fresh data (registration starts over every run)
    python scripts/run_all.py --keep     # start and keep the data from the previous run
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

ORDER = ["merchant", "payments", "wall", "firewall", "agent", "gateway"]


def busy_ports() -> list[str]:
    import socket
    out = []
    for s in ORDER:
        with socket.socket() as sock:
            sock.settimeout(0.3)
            if sock.connect_ex(("127.0.0.1", PORTS[s])) == 0:
                out.append(f"{s} :{PORTS[s]}")
    return out


def main() -> None:
    busy = busy_ports()
    if busy:
        print("Already in use: " + ", ".join(busy) + ".\nAn earlier run is probably still going; stop it first (Ctrl+C there, "
              "or end its python.exe processes), then start again.")
        sys.exit(1)
    subprocess.check_call([sys.executable, str(ROOT / "scripts" / "gen_keys.py")])  # no-op unless a shop key is missing
    if "--keep" not in sys.argv:
        for f in (ROOT / "data").glob("*.db*"):
            f.unlink()
    (ROOT / "logs").mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    env.setdefault("OJK_ENABLE_LAB", "1")  # explicit local demo launcher; standalone services default to off
    executable = sys.executable
    if os.name == "nt":
        # Avoid the venv launcher child so shutdown controls the actual server process.
        executable = sys._base_executable
        env["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(Path(sys.prefix) / "Lib/site-packages")))
    procs = []
    for s in ORDER:
        log = open(ROOT / "logs" / f"{s}.log", "a", encoding="utf-8")
        p = subprocess.Popen([executable, "-m", "uvicorn", f"apps.{s}.main:app", "--host", "127.0.0.1", "--port", str(PORTS[s])],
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
    print("\n  Admin app:  http://localhost:8000/admin\n  User app:   http://localhost:8000/app\n  Security:   http://localhost:8000/security\n  Lab:        http://localhost:8000/lab\nCtrl+C to stop.", flush=True)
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
            stop_tree(p)


def stop_tree(p: subprocess.Popen) -> None:
    """Servers are direct interpreter children (no venv launcher or reload worker)."""
    if p.poll() is None:
        p.terminate()
        p.wait(timeout=10)


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    main()
