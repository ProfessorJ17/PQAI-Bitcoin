# --- gemini.md ---
# Expert Configuration for Software Engineering & Cloud Infrastructure

# Use the most capable and stable model for complex reasoning.
model: gemini-2.5-pro

generationConfig:
  # CRITICAL: Set a low temperature to prioritize correctness and determinism.
  # This reduces "creative" but incorrect code and ensures idiomatic style.
  temperature: 0.2

  # Set the maximum possible output length to prevent truncated code or configs.
  # A half-finished script is a useless script.
  maxOutputTokens: 8192

# Adjust safety settings for technical content. Code generation, especially
# around networking and security, can sometimes trigger default filters.
# This setting still blocks high-harm content but is more permissive for
# professional, technical discussions. Use responsibly.
safetySettings:
  - category: HARM_CATEGORY_HARASSMENT
    threshold: BLOCK_MEDIUM_AND_ABOVE
  - category: HARM_CATEGORY_HATE_SPEECH
    threshold: BLOCK_MEDIUM_AND_ABOVE
  - category: HARM_CATEGORY_SEXUALLY_EXPLICIT
    threshold: BLOCK_MEDIUM_AND_ABOVE
  - category: HARM_CATEGORY_DANGEROUS_CONTENT
    threshold: BLOCK_MEDIUM_AND_ABOVE

## Project Context: Q-Coin Blockchain Application

*   **Project Name:** Q-Coin: A Custom Blockchain Project
*   **Description:** A full-stack, Python Flask-based blockchain and cryptocurrency application deployed on Google Cloud Platform. It features user authentication (Firebase), a UTXO-based ledger, wallet management with Base58Check addresses, cooperative mining pool, a peer-to-peer network for consensus, and a market with Stripe integration for buying/selling Q-Coin. The project also supports token creation (QRC-20 standard).
*   **Key Technologies:** Python (Flask, Waitress), Google Cloud Platform (Compute Engine, Firestore), Nginx, Systemd, Firebase Authentication, Stripe, ECDSA (secp256k1), Tkinter (for the desktop miner).
*   **Deployment Environment:** Google Cloud Compute Engine VM (qcoin-vm) in `us-central1-a`.
*   **Primary Application Entry Point:** `/home/modda/BitCoin/BitCoin/main.py` (managed by `qcoin.service`).
*   **Web Server:** Nginx, proxying requests to the Waitress WSGI server running the Flask application.

## Project Internals & Architecture

The Q-Coin project is a monolithic application composed of several key modules that work together to form a complete blockchain ecosystem.

### Core Components:

*   **`main.py` / `app.py`**: The main entry point for the Flask web application. It initializes all other components, including the blockchain, P2P node, and registers the API routes. `main.py` is configured for production using the `waitress` WSGI server.
*   **`btc.py`**: The heart of the blockchain. The `Blockchain` class in this module manages the chain's state, including the list of blocks, the mempool of unconfirmed transactions, and the UTXO set for tracking balances. It handles all core logic such as block creation, transaction validation, difficulty adjustment, and communication with the Firestore database for persistence.
*   **`wallet.py`**: Defines the `Wallet` class, which is responsible for all cryptographic operations. This includes generating and managing ECDSA key pairs, deriving public keys, creating Base58Check-encoded addresses (similar to Bitcoin), and signing/verifying transactions.
*   **`network.py`**: Implements the peer-to-peer networking layer. The `Node` class allows instances of the application to connect to each other, broadcast new blocks and transactions, and maintain consensus by resolving chain conflicts (favoring the longest valid chain).
*   **`app/routes.py`**: Contains all the Flask API endpoints. This is the interface between the frontend and the backend blockchain logic. It handles requests for everything from fetching chain data and user balances to submitting new transactions and mined blocks.
*   **`miner.py`**: A standalone desktop mining client built with Tkinter. It provides a GUI for users to log in, manage their wallets, and participate in the mining process by fetching block templates from the main node's API and submitting solved shares/blocks.
*   **`templates/`**: A directory of HTML files that form the web-based user interface for the project. This includes a main dashboard, account and wallet management pages, a marketplace, and pages for interacting with the token ecosystem.

### Key Functionalities & Workflows:

1.  **User Interaction**: Users can interact with the Q-Coin network through either the web interface (served by Flask from the `templates` directory) or the standalone `miner.py` desktop application.
2.  **Authentication**: User accounts are managed through Firebase Authentication. Users log in with an email and password, and the application uses Firebase ID tokens to secure its API endpoints.
3.  **Transaction Lifecycle**:
    *   A user initiates a transaction through the UI.
    *   The frontend calls the `/wallet/sign_and_send_transaction` API endpoint.
    *   The server fetches the user's UTXOs, constructs the transaction, signs it (after decrypting the user's private key with their passphrase), and validates it.
    *   The valid transaction is added to the mempool in the `Blockchain` object.
    *   The `network` node broadcasts the new transaction to its peers.
4.  **Mining Process**:
    *   A miner (using the web UI or desktop client) requests a block template from the `/get_block_template` endpoint.
    *   The server provides the miner with the necessary data, including transactions from the mempool and the current difficulty target.
    *   The miner performs the proof-of-work calculation (hashing the block header with different nonces).
    *   When a hash that meets the pool's (easier) target is found, the miner submits it as a "share" to the `/mining/submit_share` endpoint. This proves the miner is working.
    *   If a hash meets the network's (harder) target, it's a valid block. The share submission endpoint will then validate the block and add it to the chain.
    *   The `network` node broadcasts the newly mined block to all peers to achieve consensus.
5.  **Marketplace**:
    *   Users can buy Q-Coin directly from a treasury address using Stripe.
    *   Users can also create sell orders, which locks their Q-Coin in a temporary escrow address.
    *   Other users can then purchase from these sell orders, also via Stripe.
    *   A webhook (`/stripe_webhook`) handles successful payments, triggering the on-chain transfer of Q-Coin from the treasury or escrow to the buyer.

## Operational Guidelines for Gemini CLI

### Custom Prompts & Task Automation

To streamline development and debugging, use the following prompt patterns:

*   **VM Management:**
    *   "Generate a `gcloud compute scp` command to transfer `[local_file_path]` to `qcoin-vm` at `[remote_path]`."
    *   "Generate a `gcloud compute ssh` command to execute `[shell_command]` on `qcoin-vm`."
    *   "How do I stop/start/restart the `qcoin` service on the VM?"
    *   "Show me the `journalctl` logs for the `qcoin` service for the last `[X]` minutes."
    *   "Explain the purpose of `[file_path]` in the Q-Coin project."

*   **Code & Feature Development:**
    *   "Refactor `[function_name]` in `[file_path]` to improve `[aspect, e.g., readability, performance]`."
    *   "Add a new API endpoint in `app/routes.py` for `[feature_description]`."
    *   "How can I implement `[specific_blockchain_concept, e.g., a new transaction type, a different consensus mechanism]`?"
    *   "Write unit tests for `[file_path]` focusing on `[function/class]`."

*   **Debugging & Troubleshooting:**
    *   "Analyze the `journalctl` output in `pc.txt` and suggest a fix for the `qcoin` service error."
    *   "What could cause a '502 Bad Gateway' error in this setup, and how do I diagnose it?"
    *   "Help me debug the `[login/wallet/mining/transaction]` flow."

### Testing Strategy

*   **Unit Tests:** Prioritize writing unit tests for critical functions in `btc.py`, `wallet.py`, `network.py`, and `app/routes.py`.
*   **Integration Tests:** Verify end-to-end flows (e.g., user registration, block mining, transaction processing).
*   **Manual Testing:** Always perform manual checks on the deployed application after significant changes, focusing on the affected features.

### Deployment & Monitoring

*   **Deployment Process:**
    1.  Transfer local changes to `/tmp` on the VM using `gcloud compute scp`.
    2.  Move files to their final destination (`/home/modda/BitCoin/BitCoin/` or `templates/`) and set ownership using `gcloud compute ssh`.
    3.  Restart the `qcoin` service using `sudo systemctl restart qcoin`.
    4.  Verify service status and logs using `journalctl -u qcoin`.
*   **Monitoring:** Regularly check `journalctl` logs for `qcoin.service` and Nginx logs for any errors or warnings. Monitor VM resource usage (CPU, memory) via Google Cloud Console.

### Security Best Practices

*   **Input Validation:** Always validate all user inputs on the server-side.
*   **Error Handling:** Implement robust error handling to prevent information leakage and ensure graceful degradation.
*   **Secret Management:** Ensure API keys, private keys, and other sensitive information are stored securely (e.g., environment variables, Google Secret Manager) and never hardcoded or committed to version control.
*   **Least Privilege:** Configure IAM roles and service accounts with the minimum necessary permissions.
*   **Regular Audits:** Periodically review code and configurations for security vulnerabilities.