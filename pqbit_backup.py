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

Offsite upload (optional): set these in pqbit/.env or the environment —
works with Cloudflare R2 or any S3-compatible bucket (Backblaze B2,
Wasabi, MinIO):

  PQBIT_BACKUP_S3_ENDPOINT=https://<accountid>.r2.cloudflarestorage.com
  PQBIT_BACKUP_S3_BUCKET=pqb-backups
  PQBIT_BACKUP_S3_KEY=<access key id>
  PQBIT_BACKUP_S3_SECRET=<secret>
  PQBIT_BACKUP_S3_REGION=auto        # optional, default "auto"

Requires `pip install boto3`. If unset or boto3 missing, local backups
still run and a notice is printed. Uploaded objects keep the same
filenames under the bucket (optionally under PQBIT_BACKUP_S3_PREFIX).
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
        return hashlib.sha3_256(k.encode()).digest()
    kp = os.path.join(DATA, "backup.key")
    if os.path.exists(kp):
        with open(kp, "rb") as f:
            return hashlib.sha3_256(f.read().strip()).digest()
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
    return hashlib.sha3_256(raw.encode()).digest()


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

    # 2) secrets bundle (encrypted) — .env, vault keys, node id.
    # backup.key is deliberately EXCLUDED: when no PQBIT_BACKUP_KEY env
    # is set, the bundle key derives from backup.key itself — shipping it
    # inside the ciphertext would make the AES-GCM protection worthless
    # (key travels with the locked box). Store backup.key separately.
    items = []          # (src_path, arcname)
    _tmp_files = []
    # .env is bundled FILTERED: every PQBIT_*SEED* signing secret is
    # stripped so a leaked backup can't yield key material that was
    # deliberately kept off disk — escrow members (PQBIT_ESCROW_*_SEED),
    # vault-multisig member B (PQBIT_<WALLET>_B_SEED), and M-of-N admin
    # keys (PQBIT_ADMIN_*_SEED). Without this, .env + genesis_vault.json
    # in one bundle silently defeats every multisig separation. The live
    # node keeps them; restore requires the seeds recorded offline / as
    # OS env vars.
    env_path = os.path.join(BASE, "pqbit", ".env")
    if os.path.exists(env_path):
        try:
            import re as _re
            raw = open(env_path, encoding="utf-8").read().splitlines(True)
            kept = [l for l in raw
                    if not _re.match(r"\s*PQBIT_\w*SEED\w*\s*=", l)]
            stripped = len(raw) - len(kept)
            fd, tmp = tempfile.mkstemp(suffix=".env",
                                       prefix="pqbit_env_")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("".join(kept))
            _tmp_files.append(tmp)
            items.append((tmp, ".env"))
            if stripped:
                print(f"[backup] stripped {stripped} seed line(s) "
                      "from .env copy — store seeds offline")
        except Exception as e:
            print(f"[backup] .env filter failed, skipping .env: {e}")
    for p in (config.VAULT_PATH,
              os.path.join(DATA, "node_id")):
        if os.path.exists(p):
            items.append((p, os.path.basename(p)))
    # Firebase admin SDK service-account keys live at repo root (gitignored);
    # losing them locks the legacy SPA out of Auth/Firestore admin ops.
    import glob
    for p in glob.glob(os.path.join(BASE, "*-firebase-adminsdk-*.json")):
        items.append((p, os.path.basename(p)))
    if items:
        buf = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        buf.close()
        try:
            with zipfile.ZipFile(buf.name, "w", zipfile.ZIP_DEFLATED) as z:
                for src, arc in items:
                    z.write(src, arc)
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
            for t in _tmp_files:
                try:
                    os.unlink(t)
                except OSError:
                    pass

    # 3) offsite upload (S3-compatible: R2 / B2 / Wasabi / MinIO)
    endpoint = os.environ.get("PQBIT_BACKUP_S3_ENDPOINT", "").strip()
    bucket = os.environ.get("PQBIT_BACKUP_S3_BUCKET", "").strip()
    if endpoint and bucket:
        try:
            import boto3
            from botocore.config import Config
            s3 = boto3.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=os.environ.get(
                    "PQBIT_BACKUP_S3_KEY", ""),
                aws_secret_access_key=os.environ.get(
                    "PQBIT_BACKUP_S3_SECRET", ""),
                region_name=os.environ.get(
                    "PQBIT_BACKUP_S3_REGION", "auto"),
                config=Config(signature_version="s3v4",
                              connect_timeout=10, read_timeout=30,
                              retries={"max_attempts": 2}))
            prefix = os.environ.get(
                "PQBIT_BACKUP_S3_PREFIX", "pqbit").strip("/")
            uploaded = 0
            for f in sorted(os.listdir(OUT)):
                if not (f.startswith("pqbit_chain-")
                        or f.startswith("pqbit_secrets-")):
                    continue
                # upload only this run's files (name contains ts)
                if ts not in f:
                    continue
                p = os.path.join(OUT, f)
                key = f"{prefix}/{f}"
                s3.upload_file(p, bucket, key)
                uploaded += 1
            print(f"[backup] offsite: uploaded {uploaded} object(s) "
                  f"to s3://{bucket}/{prefix}/")
        except ImportError:
            print("[backup] offsite skipped: boto3 not installed "
                  "(pip install boto3)")
        except Exception as e:
            print(f"[backup] offsite upload FAILED: {e} "
                  "(local backups unaffected)")
    else:
        print("[backup] offsite not configured "
              "(set PQBIT_BACKUP_S3_* to enable)")

    # 4) rotation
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
