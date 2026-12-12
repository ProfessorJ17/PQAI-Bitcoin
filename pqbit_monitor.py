"""PQB node monitor — run every 5 min via Task Scheduler (PQB-Monitor).

Checks, in order:
  1. local node   http://localhost:5000/health
  2. public edge  https://pqb.caimeo-ai.online/health  (cloudflared tunnel)

Recovery actions (idempotent, safe to run any time):
  - local health failing >= LOCAL_FAIL_THRESHOLD times in a row ->
    kill the node PID from data/node.pid; the watchdog respawns it.
    If the watchdog itself is gone, relaunch it (with miner args).
  - local OK but public failing >= PUBLIC_FAIL_THRESHOLD -> tunnel is
    the problem: try restarting the cloudflared-pqb service (needs an
    elevated task — failure is logged, not fatal).

Alerting: every DOWN/RECOVERED transition appends to data/monitor.log
and, when PQBIT_ALERT_WEBHOOK is set in pqbit/.env, POSTs a small JSON
payload {"text": "..."} — works with Discord/Slack-compatible webhooks
and ntfy.sh-style endpoints.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from pqbit import envload  # noqa: E402

envload.load_env(os.path.join(BASE, "pqbit", ".env"))

DATA = os.path.join(BASE, "data")
LOG = os.path.join(DATA, "monitor.log")
STATE = os.path.join(DATA, "monitor_state.json")
PIDFILE = os.path.join(DATA, "node.pid")

LOCAL_URL = os.environ.get("PQBIT_MONITOR_LOCAL",
                           "http://localhost:5000/health")
PUBLIC_URL = os.environ.get(
    "PQBIT_MONITOR_PUBLIC", "https://pqb.caimeo-ai.online/health")
ALERT_WEBHOOK = os.environ.get("PQBIT_ALERT_WEBHOOK", "").strip()
LOCAL_FAIL_THRESHOLD = 2     # ~10 min of local failure before restart
PUBLIC_FAIL_THRESHOLD = 3    # ~15 min of tunnel failure before action


def _log(msg):
    os.makedirs(DATA, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"local_fails": 0, "public_fails": 0,
                "local_down": False, "public_down": False}


def _save_state(s):
    try:
        tmp = STATE + ".tmp"
        json.dump(s, open(tmp, "w"))
        os.replace(tmp, STATE)
    except OSError:
        pass


def _alert(text):
    _log(f"ALERT: {text}")
    if not ALERT_WEBHOOK:
        return
    try:
        req = urllib.request.Request(
            ALERT_WEBHOOK,
            data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        _log(f"alert webhook failed: {e}")


def _get(url, timeout):
    try:
        # explicit certifi CA bundle: this box's OpenSSL default path
        # (Common Files\SSL\cert.pem) is absent/stale and rejects the
        # current ISRG chain as 'expired' while Schannel/curl are fine
        import ssl, certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
        https = urllib.request.HTTPSHandler(context=ctx)
        opener = urllib.request.build_opener(https)
        req = urllib.request.Request(
            url, headers={"User-Agent": "PQB-Monitor/1.0"})
        with opener.open(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _pids_matching(*needles):
    """PIDs of python processes whose command line contains a needle."""
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" "
             "| Select-Object ProcessId,CommandLine | ConvertTo-Json"],
            timeout=30).decode("utf-8", "replace")
        procs = json.loads(out)
        if isinstance(procs, dict):
            procs = [procs]
    except Exception:
        return []
    pids = []
    for p in procs or []:
        cl = str(p.get("CommandLine") or "")
        if any(n in cl for n in needles):
            pids.append(int(p["ProcessId"]))
    return pids


def _kill_pid(pid):
    try:
        subprocess.check_output(
            ["taskkill", "/PID", str(pid), "/F"], timeout=15)
        return True
    except Exception:
        return False


def _restart_node():
    """Kill node -> watchdog respawns it. If watchdog is also dead,
    relaunch the whole watchdog (it owns node+miner)."""
    wd_pids = _pids_matching("pqbit_watchdog.py")
    node_pids = _pids_matching("pqbit_app.py")
    for pid in node_pids:
        _log(f"killing node pid={pid}")
        _kill_pid(pid)
    if not wd_pids:
        _log("watchdog not running — relaunching")
        subprocess.Popen(
            [sys.executable.replace("python.exe", "pythonw.exe"),
             os.path.join(BASE, "pqbit_watchdog.py"),
             "--miner", "PQBP9RNDTspDx7iDrgYc91z3dgBiM6SQeqmx",
             "--threads", "1"],
            cwd=BASE,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        _log(f"watchdog alive (pid={wd_pids[0]}) — will respawn node")


def _restart_tunnel():
    try:
        subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Restart-Service cloudflared-pqb -ErrorAction Stop"],
            timeout=60)
        _log("cloudflared-pqb service restarted")
    except Exception as e:
        _log(f"tunnel restart failed (needs elevation?): {e}")


def main():
    os.makedirs(DATA, exist_ok=True)
    s = _load_state()
    local_ok = _get(LOCAL_URL, 10)
    public_ok = _get(PUBLIC_URL, 20) if local_ok else False

    # ---- local node ----
    if local_ok:
        # alert recovery only on a real down->up transition — a single
        # failed check followed by success shouldn't page anyone
        if s["local_down"]:
            _alert("PQB node RECOVERED (local /health ok)")
        s["local_fails"] = 0
        s["local_down"] = False
    else:
        s["local_fails"] += 1
        if s["local_fails"] >= LOCAL_FAIL_THRESHOLD \
                and not s["local_down"]:
            s["local_down"] = True
            _alert(f"PQB node DOWN — local /health failed "
                   f"{s['local_fails']} checks; restarting")
            _restart_node()
        elif s["local_fails"] % 6 == 0:
            _log(f"local still failing ({s['local_fails']} checks)")

    # ---- public tunnel ----
    if local_ok and public_ok:
        if s["public_down"]:
            _alert("PQB tunnel RECOVERED (public /health ok)")
        s["public_fails"] = 0
        s["public_down"] = False
    elif local_ok:
        s["public_fails"] += 1
        if s["public_fails"] >= PUBLIC_FAIL_THRESHOLD \
                and not s["public_down"]:
            s["public_down"] = True
            _alert(f"PQB tunnel DOWN — node healthy locally but "
                   f"{PUBLIC_URL} unreachable; restarting cloudflared")
            _restart_tunnel()
        elif s["public_fails"] % 6 == 0:
            _log(f"public still failing ({s['public_fails']} checks)")

    _save_state(s)
    status = "OK" if (local_ok and public_ok) else \
        ("LOCAL-DOWN" if not local_ok else "TUNNEL-DOWN")
    _log(f"check: local={'ok' if local_ok else 'FAIL'} "
         f"public={'ok' if public_ok else 'FAIL'} -> {status}")


if __name__ == "__main__":
    main()
