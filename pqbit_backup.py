"""PQB node backup — chain snapshot + secrets bundle, rotated, optional AES.

Run manually:   python pqbit_backup.py
Scheduled:      schtasks /create /tn "PQB-Backup" /sc hourly /tr "python C:\\BitCoin\\pqbit_backup.py"

Produces in data/backups/ (gitignored):
  pqbit_chain-<ts>.db   consistent SQLite snapshot (online backup API —
                        safe while the node is running)
  pqbit_secrets-<ts>.zip.enc   .env + genesis_vault.json + node_id,
                        AES-256-GCM encrypted when a key is available

Key handling: PQBIT_BACKUP_KEY env var, else data/backup.key (auto-
generated on first run, mode 600-ish). HONEST LIMIT: a key stored on the
same disk only protects against casual exposure — for real protection
copy the .enc bundle AND backup.key to a different machine/cloud.
Rotation keeps the newest KEEP backups of each kind.
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import time
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
OUT = os.path.join(DATA, "backups")
KEEP = int(os.environ.get("PQBIT_BACKUP_KEEP", "48"))  # ~2 days hourly


def _key():
    k = os.environ.get("PQBIT_BACKUP_KEY", "").strip()
    if k:
        return hashlib.sha256(k.encode()).digest()
    kp = os.path.join(DATA, "backup.key")
    if os.path.exists(kp):
        with open(kp, "rb") as f:
            return hashlib.sha256(f.read().strip()).digest()
    import secrets
    os.makedirs(DATA, exist_ok=True)
    raw = secrets.token_hex(32)
    with open(kp, "w") as f:
        f.write(raw)
    try:
        os.chmod(kp, 0o600)
    except OSError:
        pass
    print(f"[backup] generated {kp} — back this up separately!")
    return hashlib.sha256(raw.encode()).digest()


def _encrypt(blob: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, blob, None)


def snapshot_db(db_path: str, dest: str):
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest)
    src.backup(dst)
    dst.close()
    src.close()


def main():
    from pqbit import config, envload
    envload.load_env(os.path.join(BASE, "pqbit", ".env"))
    os.makedirs(OUT, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")

    # 1) chain snapshot — consistent even while node is live (WAL-safe)
    db_path = config.DB_PATH
    if os.path.exists(db_path):
        dest = os.path.join(OUT, f"pqbit_chain-{ts}.db")
        snapshot_db(db_path, dest)
        print(f"[backup] chain snapshot -> {dest} "
              f"({os.path.getsize(dest)} bytes)")
    else:
        print("[backup] WARNING: no chain DB at", db_path)

    # 2) secrets bundle (encrypted) — .env, vault keys, node id
    items = []
    for p in (os.path.join(BASE, "pqbit", ".env"),
              config.VAULT_PATH,
              os.path.join(DATA, "node_id"),
              os.path.join(DATA, "backup.key")):
        if os.path.exists(p):
            items.append(p)
    if items:
        buf = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        buf.close()
        try:
            with zipfile.ZipFile(buf.name, "w", zipfile.ZIP_DEFLATED) as z:
                for p in items:
                    z.write(p, os.path.basename(p))
            with open(buf.name, "rb") as f:
                blob = f.read()
            enc = _encrypt(blob, _key())
            dest = os.path.join(OUT, f"pqbit_secrets-{ts}.zip.enc")
            with open(dest, "wb") as f:
                f.write(enc)
            print(f"[backup] secrets bundle -> {dest} "
                  f"({len(items)} files, AES-256-GCM)")
        finally:
            try:
                os.unlink(buf.name)
            except OSError:
                pass

    # 3) rotation
    for pat in ("pqbit_chain-*.db", "pqbit_secrets-*.zip.enc"):
        files = sorted(
            (os.path.join(OUT, f) for f in os.listdir(OUT)
             if f.startswith(pat.split("*")[0])
             and f.endswith(pat.split("*")[1])),
            key=os.path.getmtime)
        for old in files[:-KEEP]:
            try:
                os.unlink(old)
            except OSError:
                pass
    print(f"[backup] done — kept last {KEEP} of each kind in {OUT}")


if __name__ == "__main__":
    sys.exit(main())
