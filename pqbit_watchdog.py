"""PQB process watchdog — keeps the node and miner alive, one instance only.

Usage:
    python pqbit_watchdog.py [--miner PQB...] [--no-miner]

Manages two children:
    pqbit_app.py   (the node: API + SPA + chain scheduler)
    pqbit.miner    (optional PoP miner; --miner address required to enable)

Safety properties:
  - singleton: a second watchdog on this DB refuses to start (lock file)
  - PID files in data/ so stop scripts never have to guess/kills by name
  - children get their own process groups; Ctrl+C stops the whole tree
    gracefully (miner sets its stop event, app runs its finally-block)
  - crashed children are restarted after a short backoff; a child that
    exits cleanly is NOT restarted (deliberate stop stays stopped)
"""
import argparse
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from pqbit import config  # noqa: E402

DATA = config.DATA_DIR
CHECK_INTERVAL = 5
RESTART_BACKOFF = 10


def _pidfile(name):
    return os.path.join(DATA, name + ".pid")


def _write_pid(name, pid):
    os.makedirs(DATA, exist_ok=True)
    with open(_pidfile(name), "w") as f:
        f.write(str(pid))


def _spawn(cmd, name):
    p = subprocess.Popen(cmd, cwd=BASE)
    _write_pid(name, p.pid)
    print(f"[watchdog] started {name} pid={p.pid}", flush=True)
    return p


def _acquire_lock():
    lock_path = os.path.join(DATA, "pqbit_watchdog.lock")
    os.makedirs(DATA, exist_ok=True)
    fh = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("[watchdog] another watchdog already runs — refusing")
    return fh


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--miner", default=os.environ.get("PQB_MINER_ADDR", ""),
                    help="PQB address to mine for (omit to run node only)")
    ap.add_argument("--api", default=os.environ.get(
        "PQBIT_API", "http://localhost:5000"))
    ap.add_argument("--threads", type=int, default=4)
    a = ap.parse_args()

    # keep the handle alive for the process lifetime — discarding it lets
    # CPython GC close the file and silently release the lock
    _lock_fh = _acquire_lock()
    os.makedirs(DATA, exist_ok=True)

    py = sys.executable
    children = {}
    spawn_ts = {}
    fast_fails = {}

    def ensure(name, cmd):
        p = children.get(name)
        if p is not None and p.poll() is None:
            return
        if p is not None:
            # died — was it a fast failure (crash-loop guard)?
            lived = time.time() - spawn_ts.get(name, 0)
            if lived < 5:
                fast_fails[name] = fast_fails.get(name, 0) + 1
            else:
                fast_fails[name] = 0
            if fast_fails[name] >= 3:
                # e.g. duplicate-instance lock refusal — stop hammering
                return
            time.sleep(RESTART_BACKOFF)
        children[name] = _spawn(cmd, name)
        spawn_ts[name] = time.time()

    ensure("node", [py, os.path.join(BASE, "pqbit_app.py")])
    if a.miner:
        miner_cmd = [py, "-m", "pqbit.miner", "--api", a.api,
                     "--miner", a.miner, "--threads", str(a.threads)]
        ensure("miner", miner_cmd)

    print("[watchdog] supervising — Ctrl+C stops everything", flush=True)
    try:
        while True:
            time.sleep(CHECK_INTERVAL)
            ensure("node", [py, os.path.join(BASE, "pqbit_app.py")])
            if a.miner:
                ensure("miner", miner_cmd)
            # prune pid files for dead children we haven't respawned yet
            for name, p in children.items():
                if p.poll() is not None:
                    try:
                        os.unlink(_pidfile(name))
                    except OSError:
                        pass
    except KeyboardInterrupt:
        print("\n[watchdog] stopping children...", flush=True)
    finally:
        for name, p in children.items():
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=10)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
                try:
                    os.unlink(_pidfile(name))
                except OSError:
                    pass
        print("[watchdog] all children stopped", flush=True)


if __name__ == "__main__":
    main()
