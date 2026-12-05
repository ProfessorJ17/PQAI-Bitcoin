"""Tiny .env loader — no dependency. Loads KEY=VALUE lines into os.environ
without overriding vars already set. Used for PQB_BTC_TREASURY,
STRIPE_*, POOL_ADMIN_UID, etc.
"""
import os


def load_env(path: str) -> int:
    n = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
                    n += 1
    except OSError:
        pass
    return n
