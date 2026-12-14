# Operator Onboarding — PQ-Bitcoin Mesh Node

*For the second (and subsequent) node operators. Read §0 before touching
anything — it changes what "decentralized" means today.*

## 0. Honest security model — read first

The mesh/lease code gives you **liveness distribution**, not yet
**forgery distribution**:

- The writer lease rotates block production every ~3s across eligible
  nodes — a dead operator is replaced automatically. ✅ real benefit
- Block validity requires `WRITER_THRESHOLD` distinct signatures from
  `PQBIT_WRITER_PUBKEYS`, but `_sign_block` signs **only with keys held
  in the local `genesis_vault.json`** — there is no cross-node
  cosigning protocol yet.
- Consequence: every producing node must hold ≥`WRITER_THRESHOLD`
  authorized secrets **locally**. With 2 operators and threshold=2,
  both nodes must hold both keys → each operator can forge alone.
  With threshold=1 and N operator keys, **any single operator key can
  forge a valid block** — the chain's forgery resistance equals its
  most-compromisable operator.

**Bottom line:** adding operators today improves uptime/failover, not
trust. Genuine M-of-N block production needs a cosigning step (lease
winner collects peer sigs before sealing) — tracked as future work.
Do not tell partners otherwise.

## 1. What you need

- A machine you control (Linux VM or Windows box), Python 3.12+
- Repo access: `github.com/ProfessorJ17/PQAI-Bitcoin`
- A reachable URL/port for peers to contact you (`PQBIT_PUBLIC_URL`)
- The shared `PQBIT_MESH_SECRET` (out-of-band, ask the primary operator)
- ~30 minutes

## 2. Install

```bash
git clone https://github.com/ProfessorJ17/PQAI-Bitcoin.git pqbit
cd pqbit
pip install -r requirements.txt
```

Copy `pqbit_node.env.example` → `pqbit_node.env` (or create `pqbit/.env`) with:

```ini
PQBIT_MESH=1
PQBIT_PEERS=https://<primary-node-url>        # seed peer(s), comma-sep
PQBIT_GENESIS_HASH=<block-0 hash from primary> # REQUIRED — snapshot
                                            # bootstrap rejects any DB
                                            # whose genesis doesn't match
PQBIT_MESH_SECRET=<shared-secret-from-primary>
PQBIT_PUBLIC_URL=https://<your-public-url>    # CANONICAL mesh URL —
                                            # writer proofs are bound to
                                            # this exact string; peers
                                            # must dial this URL and it
                                            # must be what you gossip.
                                            # All nodes must run the
                                            # url-bound-proof code (v1.8+)
PQBIT_PORT=5000                               # or your port
PQBIT_NODE_ID=                                # empty = auto-generate (recommended)
PQBIT_DB_PATH=                                # default data/pqbit_chain.db

# Writer keys — SET AFTER the key ceremony in §4
PQBIT_WRITER_PUBKEYS=<comma-separated authorized pubkeys>
PQBIT_WRITER_THRESHOLD=1                      # see §0 — threshold>1 needs
                                            # every node to hold that many
                                            # keys locally
PQBIT_WRITER_SIGSET=ML-DSA-87
PQBIT_WRITER_SIG_FROM=0
```

Never commit `.env` or `data/genesis_vault.json`.

## 3. First boot — automatic bootstrap

```bash
python pqbit_app.py        # or: pythonw pqbit_app.py (Windows)
```

On an empty DB the node contacts `PQBIT_PEERS`, downloads a chain
snapshot, **verifies the genesis hash pin**, then starts syncing blocks
(~2s interval). Watch the log for:

```
[p2p] bootstrap ... snapshot verified
```

Verify it's live:

```bash
curl http://localhost:5000/health
curl http://localhost:5000/api/pqbit/chain/stats   # height should match primary
curl http://localhost:5000/api/pqbit/p2p/peers     # you should see the primary
```

## 4. Writer-key ceremony (coordinate with primary)

Each operator generates their own writer keypair — **secrets never leave
your machine**:

```bash
# on YOUR node, authenticated as admin:
curl -X POST http://localhost:5000/api/pqbit/admin/writers/generate \
  -H "Authorization: Bearer <firebase-or-PQK1-token>" \
  -H "Content-Type: application/json" \
  -d '{"name":"opB_writer1"}'
# -> returns the PUBLIC key; the secret stays in data/genesis_vault.json
```

(If you can't call admin APIs, generate offline with
`python -c "from pqbit import admin_send, crypto; ..."` — ask the primary
for the exact snippet; the vault format is `writers.<name> =
{public_key, secret_key, sigset}`.)

Then, **out-of-band** (Signal/Keybase, not this chat):

1. Each operator sends the other their writer **pubkey(s)** only.
2. Both sides set `PQBIT_WRITER_PUBKEYS=pubA,pubB` (full set, identical
   on every node — it's consensus config) and restart.
3. `PQBIT_WRITER_THRESHOLD`: see §0. For liveness-only distribution use
   `1`. Do **not** set 2 expecting distributed trust — it requires both
   keys on every node.

## 5. Verification checklist

- [ ] `GET /api/pqbit/chain/stats` — height matches primary ±2
- [ ] `GET /api/pqbit/p2p/verify` — `ok:true` (or known 3,600 dust only)
- [ ] `GET /api/pqbit/p2p/peers` — both nodes listed as alive
- [ ] Watch `/api/pqbit/p2p/peers` `writer` field over ~30s — it should
      **rotate** between node_ids as the lease moves each epoch
- [ ] Stop the primary (`taskkill`/`systemctl stop`) — your node should
      keep settling within ~2 epochs; restart it — it should demote and
      re-sync, no fork
- [ ] Submit a test tx from your wallet — confirms in next block

## 6. Ongoing ops

- **Backups:** `data/genesis_vault.json` (writer keys!) + `pqbit/.env` +
  `PQBIT_MESH_SECRET` — losing the vault = losing writer keys.
  `pqbit_backup.py` exists for DB snapshots.
- **Upgrades:** pull, restart. Mesh peers tolerate version skew; block
  producer sigs are excluded from block hashes so upgrades don't fork.
- **Monitoring:** settlement lag (`/chain/stats` epoch vs wall clock),
  `/p2p/verify` conservation, peer count in `/p2p/peers`.
- **Auto-start (Windows):** the node must come back after reboots even
  when nobody logs in. Run once, elevated:
  `powershell -ExecutionPolicy Bypass -File deploy\windows\install_pqb_tasks.ps1`
  It registers `PQB-Node`, `PQB-Node-Keepalive`, `PQB-Monitor`,
  `PQB-Tunnel` with **S4U** logon (run whether or not logged on; no
  password stored) + boot triggers, and makes them battery-proof.
  Alternative if S4U is unavailable: enable Windows auto-logon — the
  existing InteractiveToken tasks then fire at logon.
- **Linux:** `deploy/pqbit.service` (systemd) already starts at boot;
  enable with `systemctl enable pqbit`.

## 7. What you are NOT getting (yet)

- Forgery resistance shared across operators (needs block cosigning —
  see §0)
- Reward share — PoP pays *miners* (hash work), not mesh nodes; writer
  nodes earn nothing directly
- Slashing/ejecting a malicious operator — a compromised writer key can
  produce invalid-but-signed blocks until the authorized set is rotated
  (env change + restart on all nodes)
