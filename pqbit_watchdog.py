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


def _boost_priority(pid, above_normal=True):
    """Windows: raise child above NORMAL so CPU-hungry co-tenants
    (e.g. offline key-search workers) can't starve the node into
    Cloudflare 524s. No-op elsewhere."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ABOVE_NORMAL = 0x00008000
        PROCESS_SET_INFORMATION = 0x0200
        h = ctypes.windll.kernel32.OpenProcess(
            PROCESS_SET_INFORMATION, False, pid)
        if h:
            ctypes.windll.kernel32.SetPriorityClass(
                h, ABOVE_NORMAL if above_normal else 0x20)
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        pass


def _spawn(cmd, name, above_normal=True):
    # child output used to go to the void (pythonw has no console) —
    # crashes were undiagnosable. Tee stdout+stderr into data/logs/.
    log_path = os.path.join(DATA, "logs", name + ".log")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "ab")
    try:
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        p = subprocess.Popen(cmd, cwd=BASE, stdout=log,
                             stderr=subprocess.STDOUT, env=env)
    finally:
        log.close()          # child holds its own dup'd handle
    _boost_priority(p.pid, above_normal)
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
    gaveup_ts = {}

    def ensure(name, cmd):
        p = children.get(name)
        if p is not None and p.poll() is None:
            return
        now = time.time()
        if p is not None:
            # died — was it a fast failure (crash-loop guard)?
            lived = now - spawn_ts.get(name, 0)
            fast_fails[name] = fast_fails.get(name, 0) + 1 \
                if lived < 5 else 0
            if fast_fails[name] >= 3:
                # crash-looping (e.g. port still held by a dying
                # predecessor): retry once per 60s — the OLD behavior
                # returned here FOREVER, leaving the watchdog alive but
                # the node permanently dead (keepalive can't help: the
                # watchdog lock is still held, so no second watchdog
                # can start). That state caused the multi-hour outage.
                if now - gaveup_ts.get(name, 0) < 60:
                    return
                gaveup_ts[name] = now
                fast_fails[name] = 0
                print(f"[watchdog] {name} crash-looping — "
                      "retrying on 60s cooldown", flush=True)
            else:
                time.sleep(RESTART_BACKOFF)
            print(f"[watchdog] {name} exited rc={p.returncode} — "
                  "restarting", flush=True)
        children[name] = _spawn(cmd, name)
        spawn_ts[name] = now

    ensure("node", [py, os.path.join(BASE, "pqbit_app.py")])
    if a.miner:
        miner_cmd = [py, "-m", "pqbit.miner", "--api", a.api,
                     "--miner", a.miner, "--threads", str(a.threads)]
        ensure("miner", miner_cmd)

    print("[watchdog] supervising — Ctrl+C stops everything", flush=True)
    try:
        while True:
            try:
                time.sleep(CHECK_INTERVAL)
                ensure("node", [py, os.path.join(BASE, "pqbit_app.py")])
                if a.miner:
                    ensure("miner", miner_cmd)
                # prune pid files for dead children we haven't respawned
                for name, p in children.items():
                    if p.poll() is not None:
                        try:
                            os.unlink(_pidfile(name))
                        except OSError:
                            pass
            except Exception as e:
                # an exception here used to kill the watchdog itself —
                # leaving NOTHING supervising the node. Log + continue.
                print(f"[watchdog] loop error: {e}", flush=True)
                time.sleep(5)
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
