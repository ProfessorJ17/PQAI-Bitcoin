# Q-Coin Blockchain Platform

A complete blockchain platform with Proof-of-Work mining, wallet management, and P2P marketplace functionality.

## 🏗️ Project Architecture

### **Frontend (Client-Side)**
- **`index.html`** - Main HTML structure with navigation tabs (Dashboard, Wallet, Mining, Marketplace, Transactions, QuantaChain)
- **`app.js`** - Main application controller managing authentication, navigation, and data loading
- **`mining.js`** - Mining manager handling Proof-of-Work operations
- **`wallet.js`** - Wallet management for generating addresses and sending transactions
- **`marketplace.js`** - P2P trading and treasury purchase functionality
- **`crypto.js`** - Cryptographic utilities for key generation and address creation
- **`miningWorker.js`** - Web Worker for background mining operations
- **`styles.css`** - Complete styling for the application

### **Backend (Server-Side)**
- **`main.py`** - Flask API server with blockchain logic, mining, and wallet management
- **`requirements.txt`** - Python dependencies (Flask, Firebase Admin, ECDSA, Base58)

### **Infrastructure & Deployment**
- **`start-local.ps1`** - Main startup script that orchestrates everything
- **`restart-api.ps1`** - Quick API restart script
- **`.venv/`** - Python virtual environment
- **`logs/`** - Application logs directory
- **`firebase-adminsdk.json`** - Firebase configuration

## 🔄 How Everything Works Together

### **1. Authentication Flow**
- Uses Firebase Authentication for user management
- Has a development fallback with hardcoded credentials (`moddarkrevolt@gmail.com`)
- Supports both email/password and Google Sign-In
- Maintains user sessions across browser reloads

### **2. Blockchain Implementation**
- **Genesis Block**: Creates initial premine wallets (QATOSHI, Treasury, Pool)
- **Proof-of-Work**: Simple SHA-256 mining with adjustable difficulty
- **UTXO Model**: Unspent Transaction Output system for tracking balances
- **Mempool**: Pending transactions waiting to be mined
- **Dynamic Difficulty**: Adjusts based on block time targets

### **3. Mining System**
- **Pool Mining**: Users can mine together and share rewards
- **Solo Mining**: Individual mining with direct rewards
- **Web Workers**: Background mining operations to avoid blocking UI
- **Share Submission**: Tracks mining contributions for fair payouts

### **4. Wallet Management**
- **Address Generation**: Creates Q-prefixed addresses using ECDSA
- **Key Encryption**: AES-GCM encryption for private keys
- **Balance Tracking**: Real-time balance updates via UTXO system
- **Transaction Creation**: Builds and signs transactions

## 🚀 Server Startup/Shutdown Process

### **Complete Startup (`start-local.ps1`)**

The startup script follows this sequence:

1. **🛑 STOP ALL SERVICES FIRST**
   ```powershell
   # Kills all Python processes from this project directory
   # Stops any running cloudflared tunnel
   # Ensures clean slate
   ```

2. **🔧 ENVIRONMENT SETUP**
   ```powershell
   # Sets Firebase Admin SDK path
   # Creates/updates Python virtual environment
   # Installs required dependencies
   ```

3. **🚀 START BACKEND API**
   ```powershell
   # Starts Flask server (main.py) on port 5000
   # Runs in background with virtual environment activated
   ```

4. **🌐 START FRONTEND SERVER**
   ```powershell
   # Starts Python HTTP server on port 5173
   # Serves static files (HTML, CSS, JS)
   ```

5. **🌍 START CLOUDFLARE TUNNEL**
   ```powershell
   # Creates public tunnel for external access
   # Maps to https://app.welcome-back.online
   ```

### **API Restart (`restart-api.ps1`)**

For quick backend updates:
1. Kills only the Python API process
2. Restarts the Flask server
3. Keeps frontend and tunnel running

### **Service Management**

- **Backend**: Flask API on port 5000 (handles blockchain operations)
- **Frontend**: Static server on port 5173 (serves the web app)
- **Tunnel**: Cloudflare tunnel for public access
- **Database**: Firebase Firestore for persistent storage
- **Logging**: Rotating log files in `logs/qcoin.log`

## 🎯 Key Features

- **Real-time Mining**: Web Workers for background mining
- **Dynamic Difficulty**: Adjusts based on block time targets
- **Pool Mining**: Fair reward distribution system
- **UTXO System**: Proper blockchain transaction model
- **Firebase Integration**: User authentication and data persistence
- **Responsive UI**: Modern web interface with real-time updates

## 🚧 What Needs to be Implemented

### **Critical Blockchain Features**
- [ ] **Transaction Mempool Integration**: Transactions need to be properly added to mempool when created
- [ ] **Block Mining with Transactions**: New blocks should include pending transactions from mempool
- [ ] **Balance Updates**: Account balances should update when transactions are mined into blocks
- [ ] **Transaction Confirmation**: UI should show transaction status (pending/confirmed)

### **Mining System Improvements**
- [ ] **Real Block Creation**: Mining should create actual blocks with transaction data
- [ ] **Reward Distribution**: Mining rewards should be properly distributed to miner addresses
- [ ] **Difficulty Adjustment**: Better difficulty algorithm for consistent block times
- [ ] **Mining Pool**: Proper pool mining with share verification

### **UI/UX Updates**
- [ ] **Real-time Stats**: Dashboard should show live blockchain data
- [ ] **Transaction History**: Proper transaction listing with status
- [ ] **Mining Progress**: Real-time mining statistics and progress
- [ ] **Wallet Sync**: Wallet balances should sync with blockchain state

### **Backend API Enhancements**
- [ ] **Transaction Processing**: Proper transaction validation and mempool management
- [ ] **Block Validation**: Verify block structure and transactions
- [ ] **State Persistence**: Better data persistence and recovery
- [ ] **Error Handling**: Improved error handling and user feedback

## 🛠️ Development Setup

### **Prerequisites**
- Python 3.8+
- PowerShell (Windows)
- Firebase Admin SDK key
- Cloudflare Tunnel (optional)

### **Quick Start**
1. Clone the repository
2. Place your `firebase-adminsdk.json` in the project root
3. Start API and frontend:
   ```powershell
   .\start-local.ps1
   ```
4. Start the Cloudflare named tunnel with your token and config:
   ```powershell
   cloudflared --config "$env:USERPROFILE\.cloudflared\config.yml" tunnel run --token "<YOUR_TUNNEL_TOKEN>"
   ```
5. Open `http://localhost:5173` (local) or `https://app.welcome-back.online` (public)

### **API Restart**
- Use `.\restart-api.ps1` for quick backend updates

## 📊 Current Status

The platform has a solid foundation with:
- ✅ Complete UI framework
- ✅ Authentication system
- ✅ Basic blockchain structure
- ✅ Mining interface
- ✅ Wallet generation
- ✅ Firebase integration

But needs work on:
- ❌ Transaction processing pipeline
- ❌ Real block mining
- ❌ Balance synchronization
- ❌ Real-time data updates

## 🔮 Next Steps

1. **Implement Transaction Mempool**: Get transactions properly queued for mining
2. **Fix Block Mining**: Ensure new blocks include pending transactions
3. **Update Balance System**: Sync wallet balances with blockchain state
4. **Improve UI Updates**: Real-time dashboard and transaction status
5. **Test Mining Flow**: Verify mining creates blocks and updates state
6. **Add Transaction Confirmation**: Show transaction status in UI

The system is designed to be a complete, self-contained blockchain platform that can run locally for development and be deployed publicly via Cloudflare tunnels. The startup script ensures everything stops cleanly before starting fresh, preventing port conflicts and ensuring consistent behavior.
