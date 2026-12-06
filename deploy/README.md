# Deploying PQAI-Bitcoin to a GCP VM (24/7 node)

Goal: the chain keeps running when your PC is off. The VM becomes the
**primary** node; your PC (or a second VM) can run as a **follower**
replica for redundancy.

## One-time setup

```bash
# on the VM (Ubuntu 22.04/24.04), as a user with sudo:
git clone https://github.com/ProfessorJ17/PQAI-Bitcoin.git /opt/pqbit
sudo bash /opt/pqbit/deploy/setup_vm.sh
sudo useradd -r -s /usr/sbin/nologin pqbit || true
sudo chown -R pqbit:pqbit /opt/pqbit
```

## Secrets (never in git — copy manually)

From your PC, scp these into `/opt/pqbit/` on the VM:

```
pqbit/.env                    # Stripe keys, PQB_APP_URL, NODE_TOKEN, ROLE
pqbit/mainframe-e3b13-firebase-adminsdk-*.json   # Firebase Admin SDK
data/genesis_vault.json       # premine/treasury keys — BACK UP FIRST
```

```bash
# from your PC (Git Bash):
scp pqbit/.env pqbit/mainframe-e3b13-firebase-adminsdk-fbsvc-f49d24aa6b.json \
    user@VM_IP:/tmp/
scp data/genesis_vault.json user@VM_IP:/tmp/
# then on the VM move them into place:
#   /tmp/.env -> /opt/pqbit/pqbit/.env
#   /tmp/*adminsdk*.json -> /opt/pqbit/
#   /tmp/genesis_vault.json -> /opt/pqbit/data/
```

## .env for the VM primary

```
PQBIT_ROLE=primary
PQBIT_APP_URL=https://pqb-api.yourdomain.com
PQBIT_NODE_TOKEN=<long-random-string>   # follower snapshot auth
STRIPE_SECRET_KEY=sk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PRICE_RHD=price_...
PQB_BTC_TREASURY=bc1q...
```

## Start

```bash
sudo systemctl start pqbit
sudo systemctl status pqbit
```

## nginx + TLS

```bash
sudo cp /opt/pqbit/deploy/nginx-pqb.conf /etc/nginx/sites-available/pqb
# edit server_name, then:
sudo ln -s /etc/nginx/sites-available/pqb /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d pqb-api.yourdomain.com
```

## Follower replica (optional second node)

On ANY second machine/VM, same code, but `.env` says:

```
PQBIT_ROLE=follower
PQBIT_PEERS=https://pqb-api.yourdomain.com
PQBIT_NODE_TOKEN=<same token>
PQBIT_DB_PATH=/opt/pqbit/data/pqbit_chain_follower.db   # separate file!
```

First boot downloads the snapshot automatically, then stays in sync.
It serves the full read API (explorer, balances, tx lookup) and forwards
txs/shares to the primary. If the primary dies, point DNS/tunnel at the
follower — it has the complete ledger (promotion to primary = change
ROLE and restart; it resumes settling from the last epoch).

## Miner

`PQBMiner.exe --api https://pqb-api.yourdomain.com --miner PQB... --threads 4`
— works identically against the VM.

## Second mesh node (automatic failover — recommended over manual promote)

Mesh mode removes the manual `PQBIT_ROLE` flip: the lowest live
`NODE_ID` holds the writer lease each epoch and hands off
automatically. Run node B on a **separate failure domain** — different
machine, ideally different network/power (a Raspberry Pi, old laptop,
free-tier VM, or friend's server all qualify; do NOT run it on the same
PC or same home ISP if you want real outage protection).

Setup (any OS with Python 3.11+):

```bash
git clone https://github.com/ProfessorJ17/PQAI-Bitcoin.git && cd PQAI-Bitcoin
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # Windows
# .venv/bin/pip install -r requirements.txt                            # Linux
cp pqbit/.env.example pqbit/.env   # then fill in real values
cp pqbit_node.env.example pqbit_node.env
```

`pqbit_node.env` minimum for a mesh peer:

```
PQBIT_MESH=1
PQBIT_PEERS=https://pqb.caimeo-ai.online
PQBIT_NODE_TOKEN=<same token as primary>   # needed for snapshot bootstrap
# PQBIT_NODE_ID=PQB-node-b                  # optional, auto-generated
```

Run: `python pqbit_node.py` (or under `pqbit_watchdog.py` for
auto-restart). First boot with an empty DB pulls `/p2p/snapshot` from a
peer, then joins incremental sync. Verify: `GET /api/pqbit/p2p/state`
shows `writer` = whichever node currently holds the lease; kill the
writer and confirm the other node's `writer` field flips within ~15 s
and blocks keep being produced.

Notes:
- `data/genesis_vault.json` is only needed to *create* a genesis — a
  joining node does not need it (it inherits chain state via snapshot).
  Keep vault + `.env` backed up via `python pqbit_backup.py` on each host.
- For transport privacy between nodes prefer a private path
  (Tailscale/WireGuard/LAN IPs) in `PQBIT_PEERS`; plain HTTPS works but
  peer gossip/write-forwarding is observable on the public tunnel.
- Mesh peers do NOT need inbound ports — they make outbound requests
  only, same as the follower design.
