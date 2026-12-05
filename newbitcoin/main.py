import os
import time
import hashlib
import random
import logging
import traceback
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
import ecdsa
import base58
import sys

from flask import Flask, jsonify, request, g
from flask_cors import CORS
from firebase_admin import credentials as fb_credentials, initialize_app as fb_initialize_app, auth as fb_auth, firestore as fb_fs
from google.cloud import firestore
from werkzeug.exceptions import HTTPException

app = Flask(__name__)

# --- Production-Ready CORS Configuration ---
# Based on the user's correct diagnosis, this configures CORS to handle
# preflight requests and allow credentials from specific, trusted origins.
origins = [
    "https://app.welcome-back.online",
    "http://localhost:5173"
]
CORS(
    app,
    origins=origins,
    supports_credentials=True,
    methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"]
)

# --- Logging setup (rotating file + console) ---
logs_dir = os.path.join(os.path.dirname(__file__), 'logs')
os.makedirs(logs_dir, exist_ok=True)
log_path = os.path.join(logs_dir, 'qcoin.log')

app.logger.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s %(levelname)s %(message)s')

# File handler
file_handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=5, encoding='utf-8')
file_handler.setFormatter(formatter)
file_handler.setLevel(logging.INFO)
if not any(isinstance(h, RotatingFileHandler) for h in app.logger.handlers):
    app.logger.addHandler(file_handler)

# Console handler (inherits root; ensure format)
console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)
console_handler.setLevel(logging.INFO)
if not any(isinstance(h, logging.StreamHandler) for h in app.logger.handlers):
    app.logger.addHandler(console_handler)

@app.before_request
def _log_request_start():
    request._start_ts = time.time()

@app.after_request
def _log_request_end(response):
    try:
        duration_ms = int((time.time() - getattr(request, '_start_ts', time.time())) * 1000)
        uid = 'unauth'
        auth = request.headers.get('Authorization', '')
        if auth.startswith('Bearer '):
            uid = auth.split(' ', 1)[1][:8]
        app.logger.info(
            "REQ %s %s %s %s %dms",
            request.method,
            request.path,
            uid,
            response.status_code,
            duration_ms,
        )
    except Exception:
        app.logger.warning('Failed to log request: %s', traceback.format_exc())
    return response

@app.errorhandler(Exception)
def _handle_exception(e):
    # Let HTTPExceptions (e.g., 404) pass through with their status
    if isinstance(e, HTTPException):
        return e
    app.logger.error('Unhandled error: %s\n%s', str(e), traceback.format_exc())
    return jsonify({"message": "internal error"}), 500

# --- Firebase Admin (Auth + Firestore) ---
db = None
try:
    # Build an absolute path to the SDK file relative to this script's location
    project_dir = os.path.abspath(os.path.dirname(__file__))
    cred_path = os.path.join(project_dir, 'firebase-adminsdk.json')

    if not os.path.exists(cred_path):
        raise ValueError(f"Could not find firebase-adminsdk.json at expected path: {cred_path}")

    fb_initialize_app(fb_credentials.Certificate(cred_path))
    db = fb_fs.client()
    app.logger.info('Firebase Admin initialized successfully.')
except Exception as e:
    app.logger.error(f"FATAL: Firebase Admin failed to initialize: {e}")
    # In a real app, you might exit here or have a more robust way to signal a critical failure.
    sys.exit(1)

# --- Threading Lock for shared state ---
state_lock = threading.Lock()

# In-memory state for non-persistent data
state = {
    "mempool": [],               # list of tx dicts (unconfirmed)
    "blocks": [],                # list of block dicts (confirmed)
    "orders": [],                # simple marketplace orders
    "last_height": -1,
    "pool_shares": 0,
    "pool_miner_shares": {},     # uid -> shares
    "difficulty": 2,             # target easier PoW for ~few seconds locally
    "block_reward": 2.0,
    "pool_payout_period_sec": 60,
    # In-memory persistence for local/dev mode
    "users": {},                 # uid -> { addresses: [address] }
    "address_pubkey": {},        # address -> publicKey
    "utxos": {},                 # utxo_id -> { txid, vout, address, asset, amount, spent }
    "balances": {},              # address -> float (derived, best-effort)
}

DEFAULT_ASSET = 'QCOIN'
DEFAULT_FEE = 0.001
# User-provided address for miner payouts and fees
# For generating the Pool address from a passphrase
MINER_PASSPHRASE = ']1&Ctg)yHa]{n3|iR9P!t2NK'

def generate_address_from_passphrase(passphrase):
    # Use SHA-256 to create a deterministic private key from the passphrase
    private_key_seed = hashlib.sha256(passphrase.encode('utf-8')).digest()

    # Create the signing key
    signing_key = ecdsa.SigningKey.from_string(private_key_seed, curve=ecdsa.SECP256k1)

    # Get the verifying key (public key)
    verifying_key = signing_key.get_verifying_key()
    public_key_compressed = verifying_key.to_string("compressed")

    # Follow the P2PKH address generation steps
    # 1. SHA-256 hash of the public key
    pub_key_hash = hashlib.sha256(public_key_compressed).digest()

    # 2. RIPEMD-160 hash of the SHA-256 hash
    ripemd160_hash = hashlib.new('ripemd160', pub_key_hash).digest()

    # 3. Add version byte (0x00 for mainnet)
    versioned_hash = b'\x00' + ripemd160_hash

    # 4. Double SHA-256 for checksum
    checksum = hashlib.sha256(hashlib.sha256(versioned_hash).digest()).digest()[:4]

    # 5. Append checksum to versioned hash
    address_bytes = versioned_hash + checksum

    # 6. Base58 encode the result and prepend 'Q'
    return f"Q{base58.b58encode(address_bytes).decode('utf-8')}"

# Generate the official miner payout address
MINER_PAYOUT_ADDRESS = generate_address_from_passphrase(MINER_PASSPHRASE)
FEE_ADDRESS = MINER_PAYOUT_ADDRESS # All fees go to the pool

PAYOUT_AMOUNT_PER_PERIOD = 20.0

# Premine configuration
PREMINE_WALLETS = {
    "QATOSHI": "QB93ED8E7DA7852D045FA9A28E1E767F9D22DF285",
    "Treasury": "Q92005DC66750FB475ABE0672D0704DB88BE5E657",
    "Pool": MINER_PAYOUT_ADDRESS
}
TOTAL_SUPPLY = 21_000_000
PREMINE_PERCENTAGE = 0.03301
PREMINE_AMOUNT = TOTAL_SUPPLY * PREMINE_PERCENTAGE

QATOSHI_PREMINE = 11000
POOL_PREMINE = 1000000
TREASURY_PREMINE = PREMINE_AMOUNT - QATOSHI_PREMINE - POOL_PREMINE

def _uid_from_auth_header() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth.split(" ", 1)[1]
        # Verify Firebase ID token if Admin is available
        try:
            decoded = fb_auth.verify_id_token(token)
            return decoded.get('uid') or 'dev-user'
        except Exception:
            # Dev bypass: use token prefix as uid for local-only testing
            return (token[:32] or 'dev-user')
    return "dev-user"

def _persist_wallet(uid: str, address: str, public_key: str | None = None):
    if db:
        try:
            doc_ref = db.collection('users').document(uid).collection('wallets').document(address)
            doc_ref.set({
                'address': address,
                'publicKey': public_key,
                'balance': _sum_utxos_for_address(address),
                'createdAt': int(time.time() * 1000)
            }, merge=True)
            app.logger.info(f"Persisted wallet {address} for user {uid} to Firestore.")
            return
        except Exception:
            app.logger.warning('Failed to persist wallet to Firestore, falling back to in-memory: %s', traceback.format_exc())

    # In-memory fallback
    with state_lock:
        state['users'].setdefault(uid, {'addresses': []})
        if address not in state['users'][uid]['addresses']:
            state['users'][uid]['addresses'].append(address)
        if public_key:
            state['address_pubkey'][address] = public_key

def _load_wallets(uid: str):
    if db:
        try:
            docs = db.collection('users').document(uid).collection('wallets').stream()
            wallets = []
            for d in docs:
                w = d.to_dict() or {}
                wallets.append({
                    'address': w.get('address') or d.id,
                    'balance': float(w.get('balance', 0))
                })

            # For the dev user, ensure premine wallets are always present from Firestore
            if uid == 'dev-user':
                premine_addresses = {
                    PREMINE_WALLETS["QATOSHI"],
                    PREMINE_WALLETS["Treasury"],
                    PREMINE_WALLETS["Pool"]
                }
                user_wallet_addresses = {w['address'] for w in wallets}

                missing_premine_wallets = premine_addresses - user_wallet_addresses
                for addr in missing_premine_wallets:
                     wallets.append({
                        'address': addr,
                        'balance': _sum_utxos_for_address(addr)
                    })

            return wallets
        except Exception:
            app.logger.warning('Failed to load wallets from Firestore, falling back to in-memory: %s', traceback.format_exc())

    # In-memory fallback
    with state_lock:
        addresses = state['users'].get(uid, {}).get('addresses', [])
        return [{'address': addr, 'balance': state['balances'].get(addr, 0.0)} for addr in addresses]


def _sum_utxos_for_address(address: str, asset: str = DEFAULT_ASSET) -> float:
    if db:
        try:
            q = db.collection('utxos').where('address', '==', address).where('asset', '==', asset).where('spent', '==', False)
            total = 0.0
            for d in q.stream():
                u = d.to_dict() or {}
                total += float(u.get('amount') or 0)
            return total
        except Exception:
            app.logger.warning('Failed to sum UTXOs from Firestore, falling back to in-memory: %s', traceback.format_exc())

    # In-memory fallback: compute from unspent UTXOs
    with state_lock:
        total = 0.0
        for u in state['utxos'].values():
            try:
                if (not u.get('spent')) and u.get('address') == address and (u.get('asset') or DEFAULT_ASSET) == asset:
                    total += float(u.get('amount') or 0)
            except Exception:
                continue
        return total

def _persist_tx_and_utxos(tx: dict):
    """Persist a confirmed transaction to storage.
    Attempts Firestore first (if available), and always applies an in-memory update for local/dev mode.
    Idempotent for in-memory updates.
    """
    if db:
        try:
            transaction = db.transaction()
            _run_persist_tx_and_utxos(transaction, tx)
        except Exception:
            app.logger.warning('Failed to persist tx/utxos to Firestore, applying in-memory only: %s', traceback.format_exc())

    # In-memory application
    try:
        txid = tx.get('hash') or hashlib.sha256(repr(tx).encode()).hexdigest()
        inputs = tx.get('inputs') or []
        outputs = tx.get('outputs') or []
        with state_lock:
            # Spend inputs
            for i in inputs:
                in_id = f"{i.get('txid')}_{int(i.get('vout') or 0)}"
                u = state['utxos'].get(in_id)
                if u and not u.get('spent'):
                    u['spent'] = True
                    # Update derived balances map (best-effort)
                    addr = u.get('address')
                    try:
                        if addr:
                            state['balances'][addr] = _sum_utxos_for_address(addr)
                    except Exception:
                        pass

            # Create outputs
            vout = 0
            for o in outputs:
                out_id = f"{txid}_{vout}"
                if out_id not in state['utxos']:
                    state['utxos'][out_id] = {
                        'txid': txid,
                        'vout': vout,
                        'address': o.get('address'),
                        'asset': o.get('asset') or DEFAULT_ASSET,
                        'amount': float(o.get('amount') or 0),
                        'spent': False,
                    }
                    addr = o.get('address')
                    try:
                        if addr:
                            state['balances'][addr] = _sum_utxos_for_address(addr)
                    except Exception:
                        pass
                vout += 1
    except Exception:
        app.logger.warning('Failed to apply in-memory tx/utxos: %s', traceback.format_exc())

@firestore.transactional
def _run_persist_tx_and_utxos(transaction, tx):
    txid = tx.get('hash')
    # Spend inputs
    for i in (tx.get('inputs') or []):
        in_id = f"{i.get('txid')}_{int(i.get('vout') or 0)}"
        in_ref = db.collection('utxos').document(in_id)
        doc = transaction.get(in_ref)
        if doc.exists:
            transaction.update(in_ref, {'spent': True, 'spentBy': txid})
    # Outputs
    vout = 0
    for o in (tx.get('outputs') or []):
        out_id = f"{txid}_{vout}"
        out_ref = db.collection('utxos').document(out_id)
        transaction.set(out_ref, {
            'txid': txid,
            'vout': vout,
            'address': o.get('address'),
            'asset': o.get('asset') or DEFAULT_ASSET,
            'amount': float(o.get('amount') or 0),
            'spent': False
        })
        vout += 1
    # Tx doc
    tx_ref = db.collection('transactions').document(txid)
    transaction.set(tx_ref, {
        'hash': txid,
        'inputs': tx.get('inputs') or [],
        'outputs': tx.get('outputs') or [],
        'amount': float(tx.get('amount') or 0),
        'asset': tx.get('asset') or DEFAULT_ASSET,
        'timestamp': int(tx.get('timestamp') or time.time()*1000),
        'type': tx.get('type') or 'tx'
    }, merge=True)

def _select_utxos(address: str, required: float, asset: str = 'QCOIN'):
    inputs = []
    total = 0.0
    if db:
        try:
            q = db.collection('utxos').where('address', '==', address).where('asset', '==', asset).where('spent', '==', False).limit(500)
            for d in q.stream():
                u = d.to_dict() or {}
                inputs.append({'txid': u.get('txid'), 'vout': int(u.get('vout') or 0), 'amount': float(u.get('amount') or 0), 'address': address, 'asset': asset})
                total += float(u.get('amount') or 0)
                if total >= required:
                    break
            return inputs, total
        except Exception:
            app.logger.warning('UTXO selection from Firestore failed, falling back to in-memory: %s', traceback.format_exc())

    # In-memory greedy selection (no ordering guarantees)
    with state_lock:
        # Collect unspent UTXOs for this address/asset
        candidates = [u for u in state['utxos'].values() if (not u.get('spent')) and u.get('address') == address and (u.get('asset') or DEFAULT_ASSET) == asset]
        # Sort by amount ascending (minimize change)
        candidates.sort(key=lambda u: float(u.get('amount') or 0))
        for u in candidates:
            inputs.append({
                'txid': u.get('txid'),
                'vout': int(u.get('vout') or 0),
                'amount': float(u.get('amount') or 0),
                'address': address,
                'asset': asset
            })
            total += float(u.get('amount') or 0)
            if total >= required:
                break
    return inputs, total

def _get_payout_address(uid: str) -> str | None:
    if db:
        try:
            docs = list(db.collection('users').document(uid).collection('wallets').limit(1).stream())
            if docs:
                w = docs[0].to_dict() or {}
                return w.get('address') or docs[0].id
        except Exception:
            app.logger.warning('Failed to get payout address from Firestore, falling back to in-memory: %s', traceback.format_exc())

    # In-memory fallback
    with state_lock:
        addrs = state['users'].get(uid, {}).get('addresses', [])
        return addrs[0] if addrs else None

def _create_genesis_block():
    with state_lock:
        if any(b.get('height') == 0 for b in state['blocks']):
            return # Genesis block already exists

        app.logger.info("Creating Genesis Block...")

        genesis_outputs = [
            {'address': PREMINE_WALLETS["QATOSHI"], 'amount': QATOSHI_PREMINE, 'asset': DEFAULT_ASSET},
            {'address': PREMINE_WALLETS["Pool"], 'amount': POOL_PREMINE, 'asset': DEFAULT_ASSET},
            {'address': PREMINE_WALLETS["Treasury"], 'amount': TREASURY_PREMINE, 'asset': DEFAULT_ASSET}
        ]

        genesis_tx = {
            'hash': hashlib.sha256(f"GENESIS_TX_{time.time()}".encode()).hexdigest(),
            'outputs': genesis_outputs,
            'inputs': [],
            'type': 'genesis'
        }

        # Persist wallets for premine addresses
        _persist_wallet('dev-user', PREMINE_WALLETS["QATOSHI"])
        _persist_wallet('dev-user', PREMINE_WALLETS["Treasury"])
        _persist_wallet('dev-user', PREMINE_WALLETS["Pool"])


        genesis_block = {
            "hash": "0" * 64, # Genesis block has a special hash
            "height": 0,
            "timestamp": int(time.time() * 1000),
            "prevHash": "0" * 64,
            "merkleRoot": hashlib.sha256(repr(genesis_tx).encode()).hexdigest(),
            "reward": 0,
            "txCount": 1,
            "txs": [genesis_tx],
        }

        state["blocks"].append(genesis_block)
        state["last_height"] = 0

        # Persist UTXOs for genesis once
        _persist_tx_and_utxos(genesis_tx)

        app.logger.info(f"Genesis Block created. Total premine: {PREMINE_AMOUNT}")


def _process_pool_payouts() -> dict:
    with state_lock:
        available = _sum_utxos_for_address(MINER_PAYOUT_ADDRESS)
        total_shares = sum((state['pool_miner_shares'] or {}).values())

        amount_to_distribute = min(available - DEFAULT_FEE, PAYOUT_AMOUNT_PER_PERIOD)

        if amount_to_distribute <= 0 or total_shares <= 0:
            return {'paid': 0, 'available': available, 'totalShares': total_shares, 'reason': 'Nothing to pay out'}

        outputs = []
        for uid, shares in (state['pool_miner_shares'] or {}).items():
            addr = _get_payout_address(uid)
            if not addr or shares <= 0:
                continue
            amt = amount_to_distribute * (float(shares) / float(total_shares))
            if amt > 0:
                outputs.append({'address': addr, 'amount': round(amt, 8), 'asset': DEFAULT_ASSET})

        if not outputs:
            return {'paid': 0, 'available': available, 'totalShares': total_shares, 'reason': 'No valid payout addresses or shares.'}

        total_out = sum(o['amount'] for o in outputs)
        required = total_out + DEFAULT_FEE
        inputs, total_in = _select_utxos(MINER_PAYOUT_ADDRESS, required)

        if total_in < required:
            return {'paid': 0, 'available': available, 'totalShares': total_shares, 'error': 'insufficient funds for payout tx'}

        outputs.append({'address': FEE_ADDRESS, 'amount': DEFAULT_FEE, 'asset': DEFAULT_ASSET})
        change = round(total_in - required, 8)
        if change > 0:
            outputs.append({'address': MINER_PAYOUT_ADDRESS, 'amount': change, 'asset': DEFAULT_ASSET})

        tx = {
            'hash': hashlib.sha256(f"POOL_PAYOUT_{time.time()}_{random.random()}".encode()).hexdigest(),
            'inputs': inputs,
            'outputs': outputs,
            'amount': total_out,
            'asset': DEFAULT_ASSET,
            'timestamp': int(time.time() * 1000),
            'type': 'pool_payout'
        }
        _persist_tx_and_utxos(tx)

        state['pool_miner_shares'] = {}
        app.logger.info(f"Processed payouts. Paid: {total_out}, TXID: {tx['hash']}")
        return {'paid': total_out, 'txid': tx['hash'], 'outputs': len(outputs) - (1 if change > 0 else 0) -1, 'totalShares': total_shares}

def payout_scheduler():
    app.logger.info("Payout scheduler started.")
    with app.app_context():
        with state_lock:
            state['next_payout_timestamp'] = int(time.time() + state.get("pool_payout_period_sec", 60))

    while True:
        sleep_duration = state.get("pool_payout_period_sec", 60)
        time.sleep(sleep_duration)
        try:
            with app.app_context():
                app.logger.info("Running scheduled payout processing.")
                result = _process_pool_payouts()
                with state_lock:
                     state['next_payout_timestamp'] = int(time.time() + state.get("pool_payout_period_sec", 60))
                app.logger.info(f"Payout result: {result}")
        except Exception as e:
            app.logger.error(f"Error in payout scheduler: {e}\n{traceback.format_exc()}")

@app.get("/api/health")
def health():
    return jsonify({"status": "ok", "time": int(time.time())})

@app.get("/api/hello")
def hello():
    return jsonify({"message": "Hello, World!"})

@app.get("/api/dashboard")
def dashboard():
    uid = _uid_from_auth_header()
    wallets = _load_wallets(uid)
    total_balance = sum(w.get('balance', 0.0) for w in wallets)
    return jsonify({
        "totalBalance": total_balance,
        "miningRewards": 0.0,
        "marketValue": 0.0,
        "blockHeight": state["last_height"],
    })

# Chain explorer endpoints used by the UI
@app.get("/api/chain/stats")
def chain_stats():
    if db:
        try:
            total_tx = len(list(db.collection('transactions').stream()))

            q = db.collection('utxos').where('spent', '==', False)
            total_supply = sum(float(u.to_dict().get('amount', 0)) for u in q.stream())

            return jsonify({"height": state["last_height"], "totalTx": total_tx, "supply": total_supply})
        except Exception:
            app.logger.warning('Failed to get chain stats from Firestore, falling back to in-memory: %s', traceback.format_exc())

    # In-memory fallback
    with state_lock:
        total_tx = len(state["mempool"]) + sum(len(b.get("txs", [])) for b in state["blocks"])
        supply = sum(state["balances"].values())
        return jsonify({"height": state["last_height"], "totalTx": total_tx, "supply": supply})


@app.get("/api/chain/blocks")
def chain_blocks():
    limit = int(request.args.get("limit", 10))
    before_h = request.args.get("before_height")
    blocks = list(state["blocks"])  # newest last
    if before_h is not None:
        try:
            h = int(before_h)
        except ValueError:
            h = None
        if h is not None:
            blocks = [b for b in blocks if b.get("height", 0) < h]
    return jsonify(list(reversed(blocks[-limit:])))

@app.get("/api/chain/transactions")
def chain_transactions():
    limit = int(request.args.get("limit", 10))
    txs = []
    for b in state["blocks"]:
        for tx in b.get("txs", []):
            txs.append({
                "hash": tx.get("hash"),
                "timestamp": tx.get("timestamp", int(time.time() * 1000)),
                "inputs": tx.get("inputs", []),
                "outputs": tx.get("outputs", []),
                "amount": tx.get("amount", 0),
                "type": tx.get("type", "tx"),
            })
    txs.extend(state["mempool"])
    return jsonify(list(reversed(txs[-limit:])))

# Alias expected by some UI code
@app.get("/api/transactions")
def transactions_alias():
    return chain_transactions()

@app.get("/api/mining/stats")
def mining_stats():
    with state_lock:
        return jsonify({
            "difficulty": state.get("difficulty"),
            "activeMiners": len(state.get("pool_miner_shares", {})),
            "poolBalance": _sum_utxos_for_address(MINER_PAYOUT_ADDRESS),
            "nextPayout": state.get("next_payout_timestamp", 0)
        })

@app.get("/api/wallets")
def wallets():
    uid = _uid_from_auth_header()
    return jsonify(_load_wallets(uid))

@app.post("/api/wallet/register_public")
def wallet_register_public():
    uid = _uid_from_auth_header()
    data = request.get_json(silent=True) or {}
    address = data.get("address")
    pub = data.get("publicKey")
    if not address:
        return jsonify({"message": "address required"}), 400
    _persist_wallet(uid, address, pub)
    return jsonify({"address": address})

@app.post("/api/wallet/generate")
def wallet_generate():
    # This endpoint now only supports in-memory fallback if Firestore is down
    uid = _uid_from_auth_header()
    rnd = hashlib.sha256(f"{time.time()}-{random.random()}".encode()).hexdigest()[:40].upper()
    address = f"Q{rnd}"
    _persist_wallet(uid, address, None)
    # Return placeholder encrypted key blob
    return jsonify({
        "address": address,
        "encryptedPrivateKey": {
            "v": 1,
            "algo": "AES-GCM",
            "iterations": 250000,
            "salt": "",
            "iv": "",
            "data": ""
        }
    })

@app.get("/api/wallet/<address>/balance")
def wallet_balance(address: str):
    return jsonify({"balance": _sum_utxos_for_address(address, DEFAULT_ASSET)})

# Transaction endpoints
@app.post("/api/transaction/create")
def tx_create():
    data = request.get_json(silent=True) or {}
    from_addr = data.get("fromAddress") or data.get("from")
    to_addr = data.get("toAddress") or data.get("to")
    amount = float(data.get("amount") or 0)
    asset = data.get('asset') or DEFAULT_ASSET
    fee = float(data.get('fee') or DEFAULT_FEE)
    if not from_addr or not to_addr or amount <= 0:
        return jsonify({"message": "invalid tx params"}), 400
    inputs = []
    if db:
        try:
            q = db.collection('utxos').where('address', '==', from_addr).where('asset', '==', asset).where('spent', '==', False).limit(100)
            total_in = 0.0
            for d in q.stream():
                u = d.to_dict() or {}
                inputs.append({
                    'txid': u.get('txid'),
                    'vout': int(u.get('vout') or 0),
                    'amount': float(u.get('amount') or 0),
                    'address': from_addr,
                    'asset': asset
                })
                total_in += float(u.get('amount') or 0)
                if total_in >= (amount + fee):
                    break
            if total_in < (amount + fee):
                return jsonify({'message': 'insufficient funds'}), 400
        except Exception:
            app.logger.warning('UTXO selection failed; using placeholder: %s', traceback.format_exc())
    if not inputs:
        inputs = [{"txid": None, "vout": 0, "amount": amount + fee, "address": from_addr, 'asset': asset}]

    # Build outputs: recipient, fee, and change if any
    outputs = [{"address": to_addr, "amount": amount, 'asset': asset}]
    # Fee output
    outputs.append({"address": FEE_ADDRESS, "amount": fee, 'asset': asset})
    # Change
    total_in_calc = sum(float(i.get('amount') or 0) for i in inputs)
    change = round(total_in_calc - amount - fee, 12)
    if change > 0:
        outputs.append({"address": from_addr, "amount": change, 'asset': asset})
    tx = {
        "inputs": inputs,
        "outputs": outputs,
        "fromAddress": from_addr,
        "toAddress": to_addr,
        "amount": amount,
        "asset": asset,
        "fee": fee,
        "timestamp": int(time.time() * 1000),
        "version": 1
    }
    return jsonify(tx)

@app.post("/api/transaction/send")
def tx_send():
    data = request.get_json(silent=True) or {}
    signed = data.get("signedTransaction") or {}
    txid = hashlib.sha256(repr(signed).encode()).hexdigest()
    signed["hash"] = txid
    signed["timestamp"] = signed.get("timestamp", int(time.time() * 1000))
    with state_lock:
        state["mempool"].append(signed)
    # Do NOT persist UTXOs here. Only persist after the tx is included in a mined block.
    return jsonify({"hash": txid, "status": "mempool"})

# Mining endpoints (toy PoW)
@app.post("/api/mining/start")
def mining_start():
    # Accept and store optional miner prefs (not used further in stub)
    prefs = request.get_json(silent=True) or {}
    app.logger.info("Mining start requested: %s", prefs)
    return jsonify({"ok": True})

@app.post("/api/mining/stop")
def mining_stop():
    app.logger.info("Mining stop requested")
    return jsonify({"ok": True})

@app.get("/api/mining/template")
def mining_template():
    height = state["last_height"] + 1
    prev_hash = state["blocks"][-1]["hash"] if state["blocks"] else "0" * 64
    # simple merkle: hash of mempool repr
    merkle = hashlib.sha256(repr(state["mempool"]).encode()).hexdigest()
    # Allow client to suggest miner address for solo mode
    miner = request.args.get('miner') or MINER_PAYOUT_ADDRESS
    template = {
        "height": height,
        "prevHash": prev_hash,
        "difficulty": state["difficulty"],
        "merkleRoot": merkle,
        "coinbase": miner,
        "timestamp": int(time.time() * 1000)
    }
    return jsonify(template)

@app.post("/api/mining/submit_block")
def mining_submit_block():
    payload = request.get_json(silent=True) or {}
    template = payload.get("template", {})
    provided_hash = (payload.get("hash") or "").lower()
    # Accept worker-provided hash if it meets the target prefix, since worker includes a timestamp we can't reconstruct
    difficulty = int(template.get("difficulty", state.get("difficulty", 2)))
    if not (isinstance(provided_hash, str) and provided_hash.startswith("0" * max(1, difficulty))):
        return jsonify({"message": "invalid pow"}), 400

    current_reward = 2.0

    # Retarget every 10 blocks to target ~6s using simple EMA
    target_sec = float(payload.get('targetBlockTimeSec') or 6.0)
    if target_sec < 2.0: target_sec = 2.0
    with state_lock:
        state["last_height"] = max(state["last_height"], int(template.get("height", 0)))
        # Include all mempool txs as confirmed in this block
        confirmed_txs = state["mempool"][:]
        # Create a coinbase transaction paying the miner address
        miner_addr = template.get("coinbase") or MINER_PAYOUT_ADDRESS
        coinbase_tx = {
            'hash': hashlib.sha256(f"COINBASE_{time.time()}_{random.random()}".encode()).hexdigest(),
            'inputs': [],
            'outputs': [
                {'address': miner_addr, 'amount': current_reward, 'asset': DEFAULT_ASSET}
            ],
            'amount': current_reward,
            'asset': DEFAULT_ASSET,
            'timestamp': int(time.time() * 1000),
            'type': 'coinbase'
        }

        block = {
            "hash": provided_hash,
            "height": state["last_height"],
            "timestamp": int(time.time() * 1000),
            "prevHash": template.get("prevHash"),
            "merkleRoot": template.get("merkleRoot"),
            "reward": current_reward,
            "txCount": len(confirmed_txs) + 1,
            "txs": [coinbase_tx] + confirmed_txs,
        }
        state["blocks"].append(block)
        state["mempool"].clear()

        # Dynamic Difficulty Adjustment
        if len(state["blocks"]) >= 2:
            prev_block = state["blocks"][-2]
            time_diff = (block['timestamp'] - prev_block['timestamp']) / 1000.0

            target_time = 6.0
            adjustment_factor = 0.05 # Slow and steady adjustment

            if time_diff < target_time:
                # Block was too fast, increase difficulty
                state['difficulty'] = min(state['difficulty'] + 1, 10) # Capped at 10 for safety
            elif time_diff > target_time:
                # Block was too slow, decrease difficulty
                state['difficulty'] = max(state['difficulty'] * (1.0 - adjustment_factor), 1) # Never below 1

            app.logger.info(f"Block Time: {time_diff:.2f}s, New Difficulty: {state['difficulty']:.4f}")

    # Persist confirmed txs (coinbase first)
    try:
        _persist_tx_and_utxos(coinbase_tx)
        for tx in confirmed_txs:
            _persist_tx_and_utxos(tx)
    except Exception:
        app.logger.warning('Failed to persist block transactions in-memory/db: %s', traceback.format_exc())

    return jsonify({"accepted": True, "reward": current_reward, "height": state["last_height"]})

@app.post("/api/mining/submit_share")
def mining_submit_share():
    with state_lock:
        state["pool_shares"] += 1
        uid = _uid_from_auth_header()
        state["pool_miner_shares"][uid] = state["pool_miner_shares"].get(uid, 0) + 1
    return jsonify({"ok": True})

@app.post('/api/pool/process_payouts')
def pool_process_payouts():
    # In production, secure this route (admin-only) and/or run on a schedule
    result = _process_pool_payouts()
    return jsonify(result)

# Marketplace (stubs)
@app.get("/api/market/price")
def market_price():
    return jsonify({"price": 0.10})

@app.get("/api/market/stats")
def market_stats():
    return jsonify({"volume24h": 0, "orders": len(state["orders"])})

@app.get("/api/market/orders")
def market_orders():
    return jsonify(state["orders"])

@app.post("/api/market/create-order")
def market_create_order():
    data = request.get_json(silent=True) or {}
    oid = hashlib.sha256(f"{time.time()}-{random.random()}".encode()).hexdigest()[:16]
    order = {
        "id": oid,
        "amount": float(data.get("amount") or 0),
        "price": float(data.get("price") or 0),
        "seller": _uid_from_auth_header(),
    }
    with state_lock:
        state["orders"].append(order)
    return jsonify(order)

@app.post("/api/market/cancel-order")
def market_cancel_order():
    data = request.get_json(silent=True) or {}
    oid = data.get("orderId") or data.get("id")
    with state_lock:
        state["orders"] = [o for o in state["orders"] if o.get("id") != oid]
    return jsonify({"ok": True})

@app.post("/api/market/treasury/create-checkout")
def market_treasury_checkout():
    # Stub checkout; in production, integrate Stripe and verify webhooks
    return jsonify({"checkoutUrl": "https://example.com/checkout"})

@app.post("/api/market/p2p/create-checkout")
def market_p2p_checkout():
    return jsonify({"checkoutUrl": "https://example.com/p2p-checkout"})


if __name__ == "__main__":
    # Start the payout scheduler thread, ensuring it runs after app setup
    scheduler_thread = threading.Thread(target=payout_scheduler, daemon=True)
    scheduler_thread.start()

    _create_genesis_block()

    # Associate premine wallets with the dev user for visibility
    with state_lock:
        dev_uid = 'dev-user'
        _persist_wallet(dev_uid, PREMINE_WALLETS["QATOSHI"])
        _persist_wallet(dev_uid, PREMINE_WALLETS["Treasury"])
        _persist_wallet(dev_uid, PREMINE_WALLETS["Pool"])

    port = int(os.environ.get("PORT", "5000"))
    # Force the server to listen on the IPv4 loopback interface only.
    # This creates an unambiguous connection target for cloudflared.
    app.run(host="127.0.0.1", port=port, debug=True)


