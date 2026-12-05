from flask import Blueprint, jsonify, request, render_template, current_app
import time
from time import time as get_current_time
from uuid import uuid4
import btc
import wallet
import stripe
from wallet import base58_check_decode
import re
import network
import binascii
import json
import random
import logging
from werkzeug.exceptions import BadRequest

from cryptography.fernet import Fernet
import os
import threading

from firebase_admin import auth, firestore
from functools import wraps

# --- Mining Pool Global State ---
pool_members = {}
current_block_shares = {}
pool_lock = threading.Lock()
POOL_TARGET_MULTIPLIER = 1000000 # Makes pool target 1,000,000 times easier than network difficulty

# --- Escrow Security ---
# Load the master escrow encryption key from environment variables
# IMPORTANT: This key must be generated once and kept secret.
# You can generate a key using: Fernet.generate_key()
ESCROW_SECRET_KEY = os.environ.get('ESCROW_SECRET_KEY')
if not ESCROW_SECRET_KEY:
    raise ValueError("ESCROW_SECRET_KEY environment variable not set for escrow encryption.")
cipher_suite = Fernet(ESCROW_SECRET_KEY.encode())

def encrypt_private_key(private_key_hex):
    """Encrypts a private key using the server's master key."""
    return cipher_suite.encrypt(private_key_hex.encode()).decode()

def decrypt_private_key(encrypted_key):
    """Decrypts a private key using the server's master key."""
    return cipher_suite.decrypt(encrypted_key.encode()).decode()


from google.cloud.firestore_v1.base_query import FieldFilter

def monitor_escrow_deposits(app):
    """Background task to activate sell orders when funds are deposited."""
    with app.app_context():
        blockchain = current_app.config['blockchain']
        logging.info("Escrow monitoring thread started.")
        while True:
            try:
                pending_orders_ref = blockchain.db.collection('market_sell_orders').where(filter=FieldFilter('status', '==', 'pending_deposit'))
                for order_doc in pending_orders_ref.stream():
                    order = order_doc.to_dict()
                    order_id = order_doc.id
                    escrow_address = order.get('escrow_address')
                    required_amount = float(order.get('amount', 0))

                    if not escrow_address:
                        continue

                    balance = blockchain.get_balance(escrow_address)
                    logging.debug(f"Checking escrow {escrow_address} for order {order_id}. Balance: {balance}, Required: {required_amount}")

                    if balance >= required_amount:
                        logging.info(f"Deposit confirmed for order {order_id}. Activating sell order.")
                        order_doc.reference.update({'status': 'active'})

            except Exception as e:
                logging.error(f"Error in escrow monitoring thread: {e}", exc_info=True)
            
            time.sleep(20) # Check every 20 seconds

def start_escrow_monitoring(app):
    monitor_escrow_deposits(app)

# --- Authentication Decorator ---
def verify_firebase_token(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        id_token = request.headers.get('Authorization')
        logging.info(f"[verify_firebase_token] Received Authorization header: {id_token}")
        if not id_token or not id_token.startswith('Bearer '):
            logging.warning("[verify_firebase_token] Missing or invalid Authorization header.")
            return jsonify({'error': 'Authorization token is missing or invalid.'}), 401
        
        id_token = id_token.split('Bearer ')[1]
        logging.info(f"[verify_firebase_token] Extracted ID Token: {id_token[:30]}...")
        
        try:
            decoded_token = auth.verify_id_token(id_token)
            logging.info(f"[verify_firebase_token] ID Token verified successfully for UID: {decoded_token['uid']}")
            kwargs['uid'] = decoded_token['uid']
            
            blockchain = current_app.config.get('blockchain')
            if not blockchain or not getattr(blockchain, 'is_initialized', False):
                return jsonify({'error': 'Blockchain not initialized, please try again in a moment.'}), 503
            
            kwargs['blockchain'] = blockchain
            return f(*args, **kwargs)
        except auth.InvalidIdTokenError:
            return jsonify({'error': 'Invalid ID token.'}), 401
        except auth.ExpiredIdTokenError:
            return jsonify({'error': 'ID token has expired.'}), 401
        except Exception as e:
            logging.error(f"Error verifying Firebase token: {e}")
            return jsonify({'error': 'Token verification failed.'}), 500
            
    return decorated_function

bp = Blueprint('routes', __name__)

@bp.after_request
def after_request(response):
    response.headers.add('Access-Control-Allow-Origin', '*')
    response.headers.add('Access-Control-Allow-Headers', 'Content-Type,Authorization')
    response.headers.add('Access-Control-Allow-Methods', 'GET,PUT,POST,DELETE,OPTIONS')
    response.headers.add('Access-Control-Expose-Headers', 'Authorization')
    return response

@bp.route('/log_client_hashing_data', methods=['POST'])
def log_client_hashing_data():
    data = request.get_json()
    log_entry = f"Client Hashing Data: {json.dumps(data)}\n"
    try:
        with open('/tmp/client_hashing_log.txt', 'a') as f:
            f.write(log_entry)
        return jsonify({"message": "Client hashing data logged successfully"}), 200
    except Exception as e:
        logging.error(f"Error writing client hashing data to file: {e}")
        return jsonify({"error": "Failed to log client hashing data"}), 500

@bp.route('/ready', methods=['GET'])
def ready_check():
    blockchain = current_app.config.get('blockchain')
    if blockchain and blockchain.is_initialized:
        return jsonify({'status': 'ready'}), 200
    else:
        return jsonify({'status': 'initializing'}), 503

@bp.route('/')
def index():
    return render_template('Mainframe.html')

@bp.route('/quantachain_data')
def quantachain_data():
    return render_template('quantachain_data.html')

@bp.route('/account')
def account_page():
    return render_template('account.html')

@bp.route('/account/payout-settings', methods=['GET', 'POST'])
@verify_firebase_token
def payout_settings(uid, blockchain): # uid is now passed by the decorator
    user_ref = blockchain.users_collection.document(uid)

    if request.method == 'POST':
        try:
            data = request.get_json()
            settings = {
                'paypal_email': data.get('paypal_email'),
                'cash_app_tag': data.get('cash_app_tag')
            }
            user_ref.set({'payout_settings': settings}, merge=True)
            return jsonify({'message': 'Payout settings saved successfully.'}), 200
        except Exception as e:
            logging.error(f"Error saving payout settings for UID {uid}: {e}")
            return jsonify({'error': 'Failed to save settings.'}), 500

    elif request.method == 'GET':
        try:
            user_doc = user_ref.get()
            if user_doc.exists:
                settings = user_doc.to_dict().get('payout_settings', {})
                return jsonify(settings), 200
            else:
                return jsonify({}), 200
        except Exception as e:
            logging.error(f"Error fetching payout settings for UID {uid}: {e}")
            return jsonify({'error': 'Failed to fetch settings.'}), 500

@bp.route('/coins_plus')
def coins_plus_page():
    return render_template('coins_plus.html')

@bp.route('/market')
def market_page():
    return render_template('market.html')

@bp.route('/tokens')
def tokens_page():
    return render_template('tokens.html')

@bp.route('/community_coins')
def community_coins_page():
    return render_template('community_coins.html')

@bp.route('/tokens/buy', methods=['POST'])
def buy_rhd20():
    blockchain = current_app.config['blockchain']
    p2p_node = current_app.config['p2p_node']
    data = request.get_json()
    user_address = data.get('address')
    # Passphrase is required for signing, but the current architecture doesn't support server-side signing securely.
    # We will proceed by creating an unsigned transaction and submitting it,
    # relying on the validation logic to implicitly handle it.
    # This is still a simplification until the wallet can sign different transaction types.

    if not user_address:
        return jsonify({'error': 'User address is required'}), 400

    try:
        required_qbtc = 100.0
        # 1. Check balance and gather UTXOs
        utxos = blockchain.get_utxos_for_address(user_address)
        balance = sum(float(utxo['amount']) for utxo in utxos)
        if balance < required_qbtc:
            return jsonify({'error': f'Insufficient QBTC balance. Needs {required_qbtc}, has {balance}.'}), 400

        inputs = []
        input_sum = 0.0
        for utxo in utxos:
            inputs.append({
                'tx_id': utxo['tx_id'],
                'output_index': utxo['output_index'],
                'address': user_address
            })
            input_sum += float(utxo['amount'])
            if input_sum >= required_qbtc:
                break

        # 2. Create outputs (burn and change)
        burn_address = "Q_rhd20_burn_address_00000000000000000000000000000"
        change_amount = input_sum - required_qbtc
        outputs = [{'amount': str(required_qbtc), 'recipient': burn_address}]
        if change_amount > 0.00000001: # Avoid dust outputs
            outputs.append({'amount': str(change_amount), 'recipient': user_address})

        # 3. Construct the special transaction
        # This transaction is special: it has inputs/outputs but also a 'type'
        # The signature/public_key are placeholders because the server can't truly sign.
        # The validation logic will need to accommodate this special type.
        special_tx = {
            'id': str(uuid4()),
            'type': 'buy_rhd20',
            'sender': user_address, # The initiator of the action
            'inputs': inputs,
            'outputs': outputs,
            'timestamp': str(int(get_current_time())),
            'fee': '0.0', # No fee for this special tx type for now
            'nonce': str(int(get_current_time())),
            'signature': 'placeholder_for_special_tx',
            'public_key': 'placeholder_for_special_tx'
        }

        # 4. Submit to mempool
        index = blockchain.new_transaction(special_tx)
        
        # 5. Broadcast to network
        p2p_node.broadcast_message({"type": "tx", "data": special_tx})

        return jsonify({
            'message': 'RHD20 purchase transaction submitted. It will be processed in the next block.',
            'transaction_id': special_tx['id']
        }), 200

    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logging.error(f"Unexpected error during RHD20 purchase transaction: {e}", exc_info=True)
        return jsonify({'error': 'An internal error occurred.'}), 500

@bp.route('/tokens/balance', methods=['GET'])
def get_rhd20_balance():
    blockchain = current_app.config['blockchain']
    user_address = request.args.get('address')

    if not user_address:
        return jsonify({'error': 'User address is required'}), 400

    balance = blockchain.get_rhd20_balance(user_address)
    return jsonify({'address': user_address, 'balance': balance}), 200

@bp.route('/tokens/list', methods=['GET'])
def get_token_list():
    blockchain = current_app.config['blockchain']
    token_list = blockchain.get_qrc20_token_list()
    return jsonify(token_list)

@bp.route('/tokens/create', methods=['POST'])
def create_qrc20_token():
    blockchain = current_app.config['blockchain']
    p2p_node = current_app.config['p2p_node']
    data = request.get_json()

    # Basic validation
    required_fields = ['creator_address', 'token_name', 'token_symbol', 'rhd20_to_spend']
    if not all(field in data for field in required_fields):
        return jsonify({'error': 'Missing required fields for token creation.'}), 400

    try:
        creator_address = data['creator_address']
        token_name = data['token_name']
        token_symbol = data['token_symbol']
        rhd20_to_spend = int(data['rhd20_to_spend'])
        
        if not (1 <= rhd20_to_spend <= 111):
            return jsonify({'error': 'RHD20 amount must be between 1 and 111.'}), 400

        # Check RHD20 balance
        if blockchain.get_rhd20_balance(creator_address) < rhd20_to_spend:
            return jsonify({'error': 'Insufficient RHD20 balance.'}), 400

        # Construct the special transaction
        special_tx = {
            'id': str(uuid4()),
            'type': 'create_qrc20_token',
            'creator': creator_address,
            'token_name': token_name,
            'token_symbol': token_symbol,
            'rhd20_spent': rhd20_to_spend,
            'total_supply': rhd20_to_spend * 1_000_000,
            'timestamp': str(int(get_current_time())),
            'signature': 'placeholder_for_create_tx',
            'public_key': 'placeholder_for_create_tx'
        }

        # Submit to mempool
        index = blockchain.new_transaction(special_tx)
        p2p_node.broadcast_message({"type": "tx", "data": special_tx})

        return jsonify({
            'message': f"Token '{token_name}' creation transaction submitted. It will be processed in the next block.",
            'transaction_id': special_tx['id']
        }), 200

    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logging.error(f"Unexpected error during token creation: {e}", exc_info=True)
        return jsonify({'error': 'An internal server error occurred.'}), 500

@bp.route('/get_qcoin_stats', methods=['GET'])
def get_qcoin_stats():
    blockchain = current_app.config['blockchain']
    if not blockchain.is_initialized:
        return jsonify({'error': 'Blockchain not initialized, please try again in a moment.'}), 503

    try:
        # --- Basic Blockchain Stats ---
        total_supply = btc.MAX_QCOIN_SUPPLY
        total_coins_mined = blockchain.total_coins_mined
        current_difficulty = blockchain.current_difficulty
        total_blocks_mined = len(blockchain.chain)
        current_block_reward = blockchain.get_block_reward(total_blocks_mined + 1)
        remaining_supply = total_supply - total_coins_mined
        
        # --- Market Specific Stats ---
        treasury_address = "16tkQBgrJfvUM8HBHK9ed8eUNT4iXjeGRn"
        stock_for_sale = blockchain.get_balance(treasury_address)

        sell_orders_ref = blockchain.db.collection('market_sell_orders').where(filter=FieldFilter('status', '==', 'active')).stream()
        active_sell_orders = list(sell_orders_ref)
        active_sell_orders_count = len(active_sell_orders)

        market_ledger_ref = blockchain.db.collection('market_ledger')
        successful_market_transactions = len(list(market_ledger_ref.stream()))

        return jsonify({
            'total_supply': total_supply,
            'total_coins_mined': total_coins_mined,
            'current_difficulty': current_difficulty,
            'total_blocks_mined': total_blocks_mined,
            'current_block_reward': current_block_reward,
            'remaining_supply': remaining_supply,
            'stock_for_sale': stock_for_sale,
            'active_sell_orders': active_sell_orders_count,
            'successful_market_transactions': successful_market_transactions,
        }), 200

    except Exception as e:
        logging.error(f"Error in get_qcoin_stats: {e}", exc_info=True)
        return jsonify({'error': 'An internal error occurred while fetching stats.'}), 500

@bp.route('/get_average_mining_time', methods=['GET'])
def get_average_mining_time():
    blockchain = current_app.config['blockchain']
    mining_times = []
    # Get the first 100 blocks, or fewer if the chain is shorter
    blocks_to_consider = blockchain.chain[:100]

    if not blocks_to_consider:
        return jsonify({'average_time': 'N/A'}), 200

    for block in blocks_to_consider:
        if 'mining_time' in block:
            mining_times.append(block['mining_time'])

    if mining_times:
        average_time = sum(mining_times) / len(mining_times)
        return jsonify({'average_time': f'{average_time:.2f}'}), 200
    else:
        return jsonify({'average_time': 'N/A'}), 200

@bp.route('/get_account_stats', methods=['GET'])
@verify_firebase_token
def get_account_stats(uid, blockchain): # uid is now passed by the decorator
    address = request.args.get('address')
    if not address:
        return jsonify({'message': 'Wallet address is required'}), 400

    page = request.args.get('page', 1, type=int)
    limit = 10

    total_blocks_mined = 0
    total_coins_mined = 0.0
    transactions = []
    unique_transfer_tx_ids = set()

    for block in blockchain.chain:
        if block.get('miner') == address:
            total_blocks_mined += 1
            total_coins_mined += block.get('reward', 0)
            transactions.append({
                'type': 'mined',
                'block_index': block.get('index'),
                'amount': block.get('reward'),
                'timestamp': int(block.get('timestamp', 0)),
                'hash': block.get('hash')
            })

        for tx in block.get('transactions', []):
            if not tx.get('inputs'):
                continue
            tx_id = tx.get('id')
            sender_addresses = {inp.get('address') for inp in tx.get('inputs', [])}
            recipient_outputs = [(out.get('recipient'), float(out.get('amount', 0))) for out in tx.get('outputs', [])]
            is_sender_of_this_tx = address in sender_addresses
            is_recipient_of_this_tx = any(rec == address for rec, _ in recipient_outputs)

            if is_sender_of_this_tx:
                amount_sent_to_others = sum(amount for rec, amount in recipient_outputs if rec != address)
                if amount_sent_to_others > 0:
                    transactions.append({
                        'type': 'sent',
                        'id': tx_id,
                        'recipient': next((rec for rec, _ in recipient_outputs if rec != address), 'Multiple/Unknown'),
                        'amount': amount_sent_to_others,
                        'timestamp': int(tx.get('timestamp', 0)),
                        'block_index': block.get('index')
                    })
                    unique_transfer_tx_ids.add(tx_id)

            if is_recipient_of_this_tx:
                amount_received_from_others = sum(amount for rec, amount in recipient_outputs if rec == address)
                if amount_received_from_others > 0:
                    transactions.append({
                        'type': 'received',
                        'id': tx_id,
                        'sender': next((inp.get('address') for inp in tx.get('inputs', [])), 'N/A'),
                        'amount': amount_received_from_others,
                        'timestamp': int(tx.get('timestamp', 0)),
                        'block_index': block.get('index')
                    })
                    unique_transfer_tx_ids.add(tx_id)

    total_transactions = len([tx for tx in transactions if tx['type'] in ['sent', 'received']])
    total_transacted_amount = sum(tx['amount'] for tx in transactions if tx['type'] in ['sent', 'received'])

    transactions.sort(key=lambda x: x.get('timestamp', 0), reverse=True)

    total_pages = (len(transactions) + limit - 1) // limit
    start_index = (page - 1) * limit
    end_index = start_index + limit
    paginated_transactions = transactions[start_index:end_index]

    try:
        current_balance = blockchain.get_balance(address)
    except Exception as e:
        logging.error(f"Error fetching user document for {address}: {e}")
        return jsonify({'message': f'Error fetching account stats: {e}'}), 500

    return jsonify({
        'address': address,
        'balance': current_balance,
        'total_blocks_mined': total_blocks_mined,
        'total_coins_mined': total_coins_mined,
        'total_transactions': total_transactions,
        'total_transacted_amount': total_transacted_amount,
        'transactions': paginated_transactions,
        'total_pages': total_pages,
        'current_page': page
    }), 200

@bp.route('/chain', methods=['GET'])
def get_chain():
    blockchain = current_app.config['blockchain']
    page = request.args.get('page', 1, type=int)
    limit = request.args.get('limit', 10, type=int)
    search_query = request.args.get('search_query', type=str)

    # --- FIX: Sort the chain by index before any processing ---
    sorted_chain = sorted(blockchain.chain, key=lambda b: b.get('index', 0))

    if search_query:
        search_query_lower = search_query.lower()
        filtered_chain = []
        for block in sorted_chain: # Search the sorted chain
            block_matches = False
            if search_query_lower in block.get('hash', '').lower() or \
               search_query_lower in block.get('miner', '').lower():
                block_matches = True

            if not block_matches:
                for tx in block.get('transactions', []):
                    if search_query_lower in tx.get('id', '').lower() or \
                       search_query_lower in tx.get('sender', '').lower() or \
                       search_query_lower in tx.get('recipient', '').lower():
                        block_matches = True
                        break
            
            if block_matches:
                filtered_chain.append(block)
    else:
        filtered_chain = sorted_chain

    total_blocks = len(filtered_chain)
    total_pages = (total_blocks + limit - 1) // limit if limit > 0 else 1

    start_index = (page - 1) * limit
    end_index = start_index + limit
    paginated_chain = filtered_chain[start_index:end_index]

    # Add 'confirmed: True' to each transaction in the blocks
    for block in paginated_chain:
        for tx in block.get('transactions', []):
            tx['confirmed'] = True

    response = {
        'chain': paginated_chain,
        'length': total_blocks,
        'current_page': page,
        'total_pages': total_pages,
        'limit': limit
    }
    return jsonify(response), 200



@bp.route('/block/<block_hash>', methods=['GET'])
def get_block(block_hash):
    blockchain = current_app.config['blockchain']
    block = blockchain.get_block_by_hash(block_hash)
    if block:
        return jsonify(block), 200
    else:
        return jsonify({'message': 'Block not found'}), 404

@bp.route('/wallet/utxos/<address>', methods=['GET'])
def get_utxos_for_address(address):
    blockchain = current_app.config['blockchain']
    utxos = blockchain.get_utxos_for_address(address)
    return jsonify(utxos), 200

@bp.route('/wallet/addresses', methods=['GET'])
@verify_firebase_token
def get_wallet_addresses(uid, blockchain):
    if not blockchain.is_initialized:
        return jsonify({'error': 'Blockchain not initialized, please try again in a moment.'}), 503
    
    addresses_with_balances = []
    user_doc = blockchain.users_collection.document(uid).get()
    logging.info(f"[get_wallet_addresses] Fetched user document for UID {uid}: {user_doc.exists}")

    if user_doc.exists and 'wallet_addresses' in user_doc.to_dict():
        wallet_data = user_doc.to_dict()['wallet_addresses']
        logging.info(f"[get_wallet_addresses] Found {len(wallet_data)} wallet addresses in Firestore.")
        for pair_data in wallet_data:
            address = pair_data['address']
            public_key = pair_data['public_key']
            balance = blockchain.get_balance(address)
            addresses_with_balances.append({
                'address': address, 
                'public_key': public_key,
                'balance': balance,
                'encrypted_private_key': pair_data.get('encrypted_private_key')
            })
            logging.debug(f"[get_wallet_addresses] Added address {address} with balance {balance}")
    else:
        logging.info(f"[get_wallet_addresses] No wallet_addresses found for UID {uid}.")
    return jsonify({'addresses': addresses_with_balances}), 200

@bp.route('/wallet/generate_address', methods=['GET'])
@verify_firebase_token
def generate_address(uid, blockchain):
    node_wallet = current_app.config['node_wallet']
    new_pair = node_wallet.generate_new_address_pair()
    return jsonify(new_pair), 200

@bp.route('/wallet/register_address', methods=['POST'])
@verify_firebase_token
def register_address(uid, blockchain):
    data = request.get_json()
    address = data.get('address')
    public_key = data.get('public_key')
    encrypted_private_key = data.get('encrypted_private_key')

    if not address or not public_key or not encrypted_private_key:
        return jsonify({'message': 'Missing address, public_key, or encrypted_private_key'}), 400

    try:
        user_ref = blockchain.users_collection.document(uid)
        user_doc = user_ref.get()

        if user_doc.exists:
            user_data = user_doc.to_dict()
            wallet_addresses = user_data.get('wallet_addresses', [])
            # Check if address already exists to prevent duplicates
            if not any(addr['address'] == address for addr in wallet_addresses):
                wallet_addresses.append({
                    'address': address, 
                    'public_key': public_key,
                    'encrypted_private_key': encrypted_private_key
                })
                user_ref.update({'wallet_addresses': wallet_addresses})
            else:
                return jsonify({'message': 'Address already registered for this user.'}), 200
        else:
            user_ref.set({'wallet_addresses': [{
                'address': address, 
                'public_key': public_key,
                'encrypted_private_key': encrypted_private_key
            }]})
        
        return jsonify({'message': 'Address registered successfully!'}), 200
    except Exception as e:
        logging.error(f"Error registering address for UID {uid}: {e}")
        return jsonify({'message': f'Error registering address: {e}'}), 500


@bp.route('/transaction_status/<transaction_id>', methods=['GET'])
def get_transaction_status(transaction_id):
    blockchain = current_app.config['blockchain']
    for block in blockchain.chain:
        for tx in block.get('transactions', []):
            if tx.get('id') == transaction_id:
                return jsonify({'status': 'confirmed', 'block_index': block['index'], 'block_hash': block['hash']}), 200
    # Check mempool
    for tx in blockchain.mempool:
        if tx.get('id') == transaction_id:
            return jsonify({'status': 'pending'}), 200
    return jsonify({'status': 'not_found'}), 404

@bp.route('/wallet/sign_and_send_transaction', methods=['POST'])
@verify_firebase_token
def sign_and_send_transaction(uid, blockchain):
    p2p_node = current_app.config['p2p_node']
    
    try:
        data = request.get_json()
        logging.info(f"[TX_ROUTE] Received transaction request for UID {uid}: {data}")

        # 1. --- Comprehensive Validation ---
        required_fields = ['transaction_data', 'signature']
        if not all(field in data for field in required_fields):
            raise ValueError("Missing required fields: transaction_data or signature.")

        transaction_data = data['transaction_data']
        signature = data['signature']
        
        # Further validation on transaction_data can be done here if needed

        # 2. --- Add to Mempool via Blockchain Class ---
        tx_id = blockchain.add_signed_transaction_to_mempool(transaction_data, signature)

        # 3. --- Broadcast ---
        p2p_node.broadcast_message({"type": "tx", "data": transaction_data})
        
        logging.info(f"[TX_ROUTE] Transaction {tx_id} successfully validated and broadcasted.")
        
        return jsonify({
            'success': True,
            'transaction_id': tx_id,
            'message': 'Transaction successfully submitted and broadcasted.'
        }), 200

    except ValueError as e:
        logging.warning(f"[TX_ROUTE] Validation Error: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logging.error(f"[TX_ROUTE] Internal Server Error: {e}", exc_info=True)
        return jsonify({'error': 'An internal server error occurred.'}), 500

@bp.route('/pool/join', methods=['POST'])
def join_pool():
    data = request.get_json()
    miner_address = data.get('miner_address')
    if not miner_address:
        return jsonify({'error': 'Miner address is required.'}), 400
    
    # In a real pool, you would have more logic here to track active miners.
    # For now, we'll just acknowledge their registration.
    print(f"Miner {miner_address} has joined the cooperative mining pool.")
    return jsonify({'message': 'Successfully joined the pool.'}), 200

@bp.route('/pool/leave', methods=['POST'])
@verify_firebase_token
def leave_pool(uid, blockchain):
    data = request.get_json()
    miner_address = data.get('miner_address')
    if not miner_address:
        return jsonify({'error': 'Miner address is required.'}), 400
    
    try:
        blockchain.active_miners_collection.document(miner_address).delete()
        print(f"Miner {miner_address} has left the cooperative mining pool.")
        return jsonify({'message': 'Successfully left the pool.'}), 200
    except Exception as e:
        logging.error(f"Error removing miner from pool: {e}")
        return jsonify({'error': 'Failed to leave pool.'}), 500

@bp.route('/market/sell-order', methods=['POST'])
def create_sell_order():
    blockchain = current_app.config['blockchain']
    data = request.get_json()
    
    seller_address = data.get('seller_address')
    amount_str = data.get('amount')
    price_str = data.get('price')

    if not all([seller_address, amount_str, price_str]):
        return jsonify({'error': 'Missing seller_address, amount, or price.'}), 400

    try:
        amount = float(amount_str)
        price = float(price_str)
        if amount <= 0 or price <= 0:
            raise ValueError("Amount and price must be positive.")

        balance = blockchain.get_balance(seller_address)
        if balance < amount:
            return jsonify({'error': f'Insufficient balance. You have {balance} QBTC.'}), 400

        # --- Escrow Logic ---
        # 1. Generate a new, unique wallet for this escrow
        escrow_wallet = wallet.Wallet(blockchain=blockchain)
        escrow_address = escrow_wallet.address
        encrypted_escrow_key = encrypt_private_key(escrow_wallet.raw_private_key_hex)

        order_id = str(uuid4())
        new_order = {
            'id': order_id,
            'seller': seller_address,
            'amount': amount,
            'price': price,
            'status': 'pending_deposit', # Seller must deposit funds first
            'timestamp': str(int(get_current_time())),
            'escrow_address': escrow_address,
            'encrypted_escrow_key': encrypted_escrow_key
        }
        
        # 2. Save the order to Firestore
        blockchain.db.collection('market_sell_orders').document(order_id).set(new_order)

        # 3. Return the escrow address to the seller for deposit
        return jsonify({
            'message': 'Sell order created. Please send exactly {} QBTC to the address below to activate your listing.'.format(amount),
            'escrow_address': escrow_address,
            'order_id': order_id
        }), 200

    except ValueError as e:
        return jsonify({'error': f'Invalid amount or price: {e}'}), 400
    except Exception as e:
        logging.error(f"Error creating sell order: {e}", exc_info=True)
        return jsonify({'error': 'An internal server error occurred.'}), 500

@bp.route('/stripe_webhook', methods=['POST'])
def stripe_webhook():
    blockchain = current_app.config['blockchain']
    p2p_node = current_app.config['p2p_node']
    payload = request.get_data(as_text=True)
    sig_header = request.headers.get('stripe-signature')
    
    # Use a separate collection to track processed Stripe events for idempotency
    processed_events_ref = blockchain.db.collection('processed_stripe_events')

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, current_app.config['STRIPE_WEBHOOK_SECRET']
        )
    except ValueError as e:
        # Invalid payload
        return str(e), 400
    except stripe.error.SignatureVerificationError as e:
        # Invalid signature
        return str(e), 400

    # --- Idempotency Check ---
    event_id = event['id']
    event_doc = processed_events_ref.document(event_id).get()
    if event_doc.exists:
        logging.info(f"Stripe event {event_id} already processed. Skipping.")
        return jsonify(success=True, message="Event already processed.")

    if event['type'] == 'checkout.session.completed':
        session = event['data']['object']
        metadata = session.get('metadata', {})
        order_type = metadata.get('order_type')
        
        market_ledger_ref = blockchain.db.collection('market_ledger')

        # --- Use a Firestore Transaction for data integrity ---
        @firestore.transactional
        def process_order_in_transaction(transaction):
            if order_type == 'treasury':
                qbtc_amount = float(metadata.get('qbtc_amount'))
                recipient_address = metadata.get('recipient_address')
                usd_amount = session.get('amount_total', 0) / 100.0
                
                # Create and broadcast the on-chain transaction
                # (This part remains outside the DB transaction as it affects the mempool)
                
                # Create Ledger Record within the transaction
                ledger_entry_ref = market_ledger_ref.document()
                transaction.set(ledger_entry_ref, {
                    'type': 'treasury_sale', 'status': 'completed', 'timestamp': str(int(get_current_time())),
                    'buyer_address': recipient_address, 'qbtc_amount': qbtc_amount,
                    'usd_amount': usd_amount, 'stripe_session_id': session['id']
                })
                logging.info(f"Treasury sale for {qbtc_amount} QBTC to {recipient_address} processed and logged.")

            elif order_type == 'peer':
                order_id = metadata.get('order_id')
                buyer_address = metadata.get('recipient_address')
                
                order_ref = blockchain.db.collection('market_sell_orders').document(order_id)
                # --- FIX: Use the transaction object from the decorator ---
                order_doc = order_ref.get(transaction=transaction) 

                if not order_doc.exists or order_doc.to_dict().get('status') != 'active':
                    raise Exception(f"Peer order {order_id} not found or not active.")
                
                order_data = order_doc.to_dict()
                
                # --- Escrow Payout Logic ---
                encrypted_key = order_data.get('encrypted_escrow_key')
                escrow_address = order_data.get('escrow_address')
                if not encrypted_key or not escrow_address:
                    raise Exception(f"Order {order_id} is missing critical escrow information.")

                decrypted_escrow_key_hex = decrypt_private_key(encrypted_key)
                escrow_wallet = wallet.Wallet(blockchain=blockchain, private_key_hex=decrypted_escrow_key_hex)

                qbtc_amount_to_send = float(order_data['amount'])
                escrow_utxos = blockchain.get_utxos_for_address(escrow_address)

                inputs = []
                input_sum = 0.0
                for utxo in escrow_utxos:
                    inputs.append({'tx_id': utxo['tx_id'], 'output_index': utxo['output_index'], 'address': escrow_address})
                    input_sum += float(utxo['amount'])

                fee = btc.TRANSACTION_FEE
                if input_sum < qbtc_amount_to_send + fee:
                    logging.error(f"CRITICAL: Escrow wallet {escrow_address} for order {order_id} has insufficient funds for payout + fee!")
                    # NOTE: At this point, the ledger entry is already made. Manual intervention would be required.
                    # This highlights the importance of checking balances *before* creating the checkout session.
                    return jsonify({'error': 'Treasury wallet has insufficient funds.'}), 500

                outputs = [{'amount': str(qbtc_amount_to_send), 'recipient': buyer_address}]
                change = input_sum - qbtc_amount_to_send - fee
                if change > 0.00000001:
                    treasury_address = "16tkQBgrJfvUM8HBHK9ed8eUNT4iXjeGRn"
                    outputs.append({'amount': str(change), 'recipient': treasury_address})

                payout_tx_data = {
                    'id': str(uuid4()),
                    'type': 'standard',
                    'sender': escrow_address,
                    'recipient': buyer_address,
                    'amount': str(qbtc_amount_to_send),
                    'inputs': inputs,
                    'outputs': outputs,
                    'timestamp': str(int(get_current_time())),
                    'fee': str(fee),
                    'nonce': str(uuid4()),
                    'signature': 'placeholder_for_pool_payout',
                    'public_key': escrow_wallet.public_key_hex
                }

                blockchain.new_transaction(payout_tx_data)
                p2p_node.broadcast_message({"type": "tx", "data": payout_tx_data})
                logging.info(f"Successfully created and broadcasted escrow payout transaction {payout_tx_data['id']} for order {order_id}.")
                
                # Update order status within the transaction
                transaction.update(order_ref, {'status': 'filled', 'payout_tx_id': payout_tx_data['id']})

                # --- Accurate Fee Accounting in Ledger ---
                usd_amount_gross = session.get('amount_total', 0) / 100.0
                seller_price = float(metadata.get('seller_price', order_data['price']))
                
                # Calculate fees based on the final amounts
                platform_fee = seller_price * 0.10
                stripe_fee = usd_amount_gross - seller_price - platform_fee
                usd_amount_net = seller_price # Net amount owed to seller is their original asking price

                # Create ledger entry within the transaction
                ledger_entry_ref = market_ledger_ref.document()
                transaction.set(ledger_entry_ref, {
                    'type': 'peer_sale', 'status': 'crypto_sent', 'payout_status': 'unpaid',
                    'timestamp': str(int(get_current_time())), 'buyer_address': buyer_address,
                    'seller_address': order_data['seller'], 'qbtc_amount': order_data['amount'],
                    'usd_amount_gross': round(usd_amount_gross, 2),
                    'platform_fee': round(platform_fee, 2),
                    'estimated_stripe_fee': round(stripe_fee, 2),
                    'usd_amount_net': round(usd_amount_net, 2),
                    'stripe_session_id': session['id'],
                    'order_id': order_id,
                    'payout_tx_id': payout_tx_data['id']
                })
                logging.info(f"Peer sale logged. Seller {order_data['seller']} is owed ${usd_amount_net:.2f}.")

        try:
            # Execute the Firestore transaction
            process_order_in_transaction(blockchain.db.transaction())

            # --- Actions to perform AFTER the database transaction is successful ---
            if order_type == 'treasury':
                # This logic is now safe to run because the DB part is committed
                qbtc_amount = float(metadata.get('qbtc_amount'))
                recipient_address = metadata.get('recipient_address')
                treasury_address = "16tkQBgrJfvUM8HBHK9ed8eUNT4iXjeGRn"
                utxos = blockchain.get_utxos_for_address(treasury_address)
                inputs, input_sum = [], 0.0
                for utxo in utxos:
                    inputs.append({'tx_id': utxo['tx_id'], 'output_index': utxo['output_index'], 'address': treasury_address})
                    input_sum += float(utxo['amount'])
                    if input_sum >= qbtc_amount:
                        break
                
                if input_sum < qbtc_amount:
                    logging.error(f"CRITICAL: Treasury wallet {treasury_address} has insufficient funds for sale!")
                    # NOTE: At this point, the ledger entry is already made. Manual intervention would be required.
                    # This highlights the importance of checking balances *before* creating the checkout session.
                    return jsonify({'error': 'Treasury wallet has insufficient funds.'}), 500

                change = input_sum - qbtc_amount
                outputs = [{'amount': str(qbtc_amount), 'recipient': recipient_address}]
                if change > 0.00000001:
                    outputs.append({'amount': str(change), 'recipient': treasury_address})

                sale_tx = {
                    'id': str(uuid4()), 'type': 'standard', 'sender': treasury_address,
                    'inputs': inputs, 'outputs': outputs, 'timestamp': str(int(get_current_time())),
                    'fee': '0.0', 'nonce': str(int(get_current_time())),
                    'signature': 'placeholder_for_treasury_sale', 'public_key': 'placeholder_for_treasury_sale'
                }
                blockchain.new_transaction(sale_tx)
                p2p_node.broadcast_message({"type": "tx", "data": sale_tx})

            # Mark the event as processed to ensure idempotency
            processed_events_ref.document(event_id).set({'timestamp': firestore.SERVER_TIMESTAMP})

        except Exception as e:
            logging.error(f"Error processing Stripe webhook transaction: {e}", exc_info=True)
            # Return a 500 error to signal to Stripe that the webhook failed and should be retried.
            return jsonify(error=str(e)), 500

    return jsonify(success=True)

@bp.route('/create-checkout-session', methods=['POST'])
def create_checkout_session():
    data = request.get_json()
    recipient_address = data.get('recipient_address')
    order_type = data.get('order_type')
    order_id = data.get('order_id') # For peer-to-peer sales
    blockchain = current_app.config['blockchain'] # Get blockchain instance

    if not recipient_address or not order_type:
        return jsonify({'error': 'Recipient address and order type are required'}), 400

    try:
        if order_type == 'treasury':
            price_id = 'price_1RrUY0FVKuYHjixNkwRuTzN3'
            metadata = {
                'qbtc_amount': '28800',
                'recipient_address': recipient_address,
                'order_type': 'treasury'
            }
            line_items = [{'price': price_id, 'quantity': 1}]

        elif order_type == 'peer':
            if not order_id:
                return jsonify({'error': 'Order ID is required for peer-to-peer purchases.'}), 400
            
            order_ref = blockchain.db.collection('market_sell_orders').document(order_id)
            order_doc = order_ref.get()

            if not order_doc.exists:
                return jsonify({'error': 'This sell order is not available.'}), 404
            
            order = order_doc.to_dict()
            if order.get('status') != 'active':
                return jsonify({'error': 'This sell order is not available.'}), 404

            # --- Comprehensive Fee Calculation ---
            seller_price = float(order['price'])
            
            # 1. Estimate Stripe's fee (2.9% + $0.30)
            # To ensure the seller receives their full asking price, we need to calculate the gross amount
            # the buyer must pay to cover the fee. Formula: (Price + 0.30) / (1 - 0.029)
            price_including_stripe_fee = (seller_price + 0.30) / 0.971

            # 2. Add your 10% platform fee on top of the seller's price
            platform_fee = seller_price * 0.10
            
            # 3. Calculate the final total for the buyer
            final_price = price_including_stripe_fee + platform_fee
            amount_in_cents = int(final_price * 100)

            if amount_in_cents < 50: # Stripe minimum
                return jsonify({'error': 'Price with fees is below Stripe minimum of $0.50.'}), 400

            line_items = [{
                'price_data': {
                    'currency': 'usd',
                    'product_data': {
                        'name': f"{order['amount']} QBTC from {order['seller'][:10]}...",
                        'description': f"Seller's Price: ${seller_price:.2f} + Fees"
                    },
                    'unit_amount': amount_in_cents,
                },
                'quantity': 1,
            }]
            metadata = {
                'qbtc_amount': str(order['amount']),
                'recipient_address': recipient_address,
                'order_type': 'peer',
                'order_id': order_id,
                'seller_address': order['seller'],
                'seller_price': str(seller_price) # Pass the original price for webhook accounting
            }
        else:
            return jsonify({'error': 'Invalid order type.'}), 400

        checkout_session = stripe.checkout.Session.create(
            line_items=line_items,
            mode='payment',
            success_url=request.url_root + 'market?success=true&session_id={CHECKOUT_SESSION_ID}',
            cancel_url=request.url_root + 'market?canceled=true',
            metadata=metadata
        )
        return jsonify({'id': checkout_session.id})
    except Exception as e:
        logging.error(f"Stripe Checkout Session creation failed: {e}")
        return jsonify(error=str(e)), 403

@bp.route('/p2p/peers', methods=['GET'])
def get_peers():
    p2p_node = current_app.config['p2p_node']
    with p2p_node.lock:
        connected_peers = list(p2p_node.connections.keys())
        known_peers = list(p2p_node.known_peers)
    return jsonify({'connected_peers': connected_peers, 'known_peers': known_peers}), 200

@bp.route('/p2p/connect', methods=['POST'])
def connect_to_peer():
    p2p_node = current_app.config['p2p_node']
    data = request.get_json()
    host = data.get('host')
    port = data.get('port')

    if not host or not port:
        return jsonify({'message': 'Host and port are required.'}), 400

    peer_address = (host, port)
    if p2p_node.connect_to_peer(peer_address):
        return jsonify({'message': f'Attempting to connect to {host}:{port}'}), 200
    else:
        return jsonify({'message': f'Failed to connect to {host}:{port} or already connected.'}), 400

@bp.route('/p2p/get_chain', methods=['GET'])
def get_p2p_chain():
    blockchain = current_app.config['blockchain']
    chain_data = {
        'chain': blockchain.chain,
        'length': len(blockchain.chain)
    }
    return jsonify(chain_data), 200

@bp.route('/log_mining_time', methods=['POST'])
def log_mining_time():
    data = request.get_json()
    with open('timelogs.txt', 'a') as f:
        f.write(f"Timestamp: {data['timestamp']}, Mining Time: {data['mining_time']}\n")
    return jsonify({'message': 'Log received'}), 200

@bp.route('/get_block_template', methods=['GET'])
def get_block_template():
    blockchain = current_app.config['blockchain']
    if not blockchain.is_initialized:
        return jsonify({'error': 'Blockchain not initialized, please try again in a moment.'}), 503

    miner_address = request.args.get('miner_address')

    if not miner_address:
        return jsonify({'error': 'Miner address is required.'}), 400

    try:
        last_block = blockchain.get_last_block()
        if not last_block:
            logging.error("CRITICAL: get_last_block() returned None even after initialization.")
            return jsonify({'error': 'Could not retrieve last block. Blockchain not initialized.'}), 500

        next_index = last_block['index'] + 1
        previous_hash = last_block['hash']
        current_difficulty = blockchain.current_difficulty
        current_target = blockchain.current_target
        
        # Calculate pool target (easier than network target)
        pool_target = current_target * POOL_TARGET_MULTIPLIER
        # Ensure pool_target does not exceed MAX_TARGET_HEX
        max_target_int = int(btc.MAX_TARGET_HEX, 16)
        if pool_target > max_target_int:
            pool_target = max_target_int

        transactions_for_block = blockchain.get_unconfirmed_transactions()
        block_reward = blockchain.get_block_reward(next_index)
        transaction_fees = sum(float(tx.get('fee', 0)) for tx in transactions_for_block)
        total_reward = block_reward + transaction_fees

        block_template = {
            'index': next_index,
            'timestamp': int(get_current_time()),
            'transactions': transactions_for_block,
            'previous_hash': previous_hash,
            'miner': miner_address,
            'reward': total_reward,
            'difficulty': current_difficulty,
            'target': hex(current_target),
            'pool_target': hex(int(pool_target)), # Add pool target
            'txRoot': blockchain.calculate_merkle_root(transactions_for_block)
        }
        logging.debug(f"[get_block_template] Sending block template: {block_template}") # New debug log
        logging.info(f"Generated block template for miner {miner_address}: {block_template}")
        return jsonify(block_template), 200
    except Exception as e:
        logging.error(f"Error generating block template: {e}", exc_info=True)
        return jsonify({'error': 'An internal server error occurred while generating block template.'}), 500



@bp.route('/mining/submit_share', methods=['POST'])
@verify_firebase_token
def submit_share(uid, blockchain):
    try:
        data = request.get_json()
        logging.info(f"[submit_share] Received share submission data: {data}")

        required_fields = ['nonce', 'hash', 'address', 'index', 'previous_hash', 'timestamp', 'difficulty', 'target', 'pool_target', 'txRoot', 'reward']
        if not all(field in data for field in required_fields):
            logging.warning(f"[submit_share] Invalid share submission: Missing fields. Received: {data.keys()}")
            return jsonify({"error": "Invalid share submission: Missing data"}), 400

        miner_address = data['address']
        share_hash = data['hash']
        pool_target = int(data['pool_target'], 16)
        network_target = int(data['target'], 16)

        # 1. Validate share against pool target
        if not blockchain.valid_proof(share_hash, pool_target):
            logging.warning(f"[submit_share] Share hash {share_hash} does not meet pool target {hex(pool_target)} for miner {miner_address}.")
            return jsonify({"error": "Share does not meet pool target"}), 400

        # Share is valid, record it
        with pool_lock:
            if data['index'] not in current_block_shares:
                current_block_shares[data['index']] = {}
            current_block_shares[data['index']][miner_address] = current_block_shares[data['index']].get(miner_address, 0) + 1
            logging.info(f"[submit_share] Miner {miner_address} submitted a valid share for block {data['index']}. Total shares for this block: {current_block_shares[data['index']].get(miner_address)}")

        # 2. Check if share meets network difficulty (i.e., it's a block!)
        if blockchain.valid_proof(share_hash, network_target):
            logging.info(f"[submit_share] Miner {miner_address} found a block! Hash: {share_hash}")
            
            # Construct the block to be added to the chain
            block_to_add = {
                'index': data['index'],
                'timestamp': data['timestamp'],
                'transactions': data.get('transactions', []),
                'previous_hash': data['previous_hash'],
                'miner': miner_address, # The miner who found the block
                'reward': data['reward'],
                'difficulty': data['difficulty'],
                'nonce': data['nonce'],
                'txRoot': data['txRoot'],
                'hash': share_hash, # Use the hash found by the miner
                'mining_time': data.get('mining_time', 0) # Use mining_time from client if available
            }

            # Validate the block before adding to the chain
            # This is a simplified validation. A real blockchain would do more extensive checks.
            last_block = blockchain.get_last_block()
            if last_block and block_to_add['previous_hash'] != last_block['hash']:
                logging.warning(f"[submit_share] Block previous_hash mismatch. Expected {last_block['hash']}, got {block_to_add['previous_hash']}")
                return jsonify({"error": "Block previous hash mismatch"}), 400
            
            # Add the block to the blockchain
            new_block = blockchain.new_block(
                proof=block_to_add['nonce'],
                previous_hash=block_to_add['previous_hash'],
                miner_address=miner_address, # Pass the correct miner address
                transactions_to_add=block_to_add['transactions'],
                timestamp=block_to_add['timestamp'],
                mining_time=block_to_add['mining_time'],
                reward=block_to_add['reward']
            )

            if new_block:
                logging.info(f"[submit_share] New block {new_block['index']} added to chain. Logging rewards for async distribution.")
                
                with pool_lock:
                    if new_block['index'] in current_block_shares:
                        payout_data = {
                            'block_index': new_block['index'],
                            'block_hash': new_block['hash'],
                            'total_reward': new_block['reward'],
                            'shares': current_block_shares[new_block['index']],
                            'status': 'pending',
                            'timestamp': firestore.SERVER_TIMESTAMP
                        }
                        
                        # Log this payout data to Firestore for the background worker
                        blockchain.db.collection('pool_payouts').add(payout_data)
                        logging.info(f"Logged payout data for block {new_block['index']} to Firestore.")
                        
                        # Clear shares for this block
                        del current_block_shares[new_block['index']]

                return jsonify({"success": True, "message": "Block found and payout logged for processing.", "block": new_block}), 200
            else:
                logging.error(f"[submit_share] Failed to create new block after valid share found.")
                return jsonify({"error": "Failed to add block to chain"}), 500
        else:
            logging.info(f"[submit_share] Share from {miner_address} meets pool target but not network target. Hash: {share_hash}")
            return jsonify({"success": True, "message": "Share accepted, but not a block yet."}), 200
    except Exception as e:
        logging.error(f"Error in submit_share: {e}", exc_info=True)
        return jsonify({"error": "An internal server error occurred during share submission."}), 500
