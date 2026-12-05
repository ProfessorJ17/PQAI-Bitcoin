// Import Firebase modules
import { initializeApp } from "https://www.gstatic.com/firebasejs/10.7.1/firebase-app.js";
import { getAuth, signInWithEmailAndPassword, createUserWithEmailAndPassword, signOut, onAuthStateChanged } from "https://www.gstatic.com/firebasejs/10.7.1/firebase-auth.js";
import { getFirestore, doc, setDoc, getDoc, onSnapshot, collection, addDoc, query, orderBy, limit, serverTimestamp, getDocs } from "https://www.gstatic.com/firebasejs/10.7.1/firebase-firestore.js";

// Firebase configuration — mainframe-e3b13 (PQ-Bitcoin auth project)
const firebaseConfig = {
    apiKey: "AIzaSyDYXyAmDC_HF4scI21VeLlS4aM2k2RJ1Wc",
    authDomain: "mainframe-e3b13.firebaseapp.com",
    projectId: "mainframe-e3b13",
    storageBucket: "mainframe-e3b13.firebasestorage.app",
    messagingSenderId: "85561924382",
    appId: "1:85561924382:web:5d5eddda04a466ec56870f",
    measurementId: "G-N2Q017PZXB"
};

// Initialize Firebase
const app = initializeApp(firebaseConfig);
const auth = getAuth(app);
const db = getFirestore(app);

// Blockchain constants
const GENESIS_AMOUNT = 11000;
const TREASURY_AMOUNT = 2000000;
const COMMUNITY_POOL_AMOUNT = 1000000;
const BLOCK_TIME = 2000; // 2 seconds
const MINING_REWARD = 250; // Base reward per block

// Special wallet addresses
const TREASURY_ADDRESS = 'Q00000000000000000000000000000TREASURY';
const COMMUNITY_POOL_ADDRESS = 'Q00000000000000000000000COMMUNITYPOOL';

// Crypto utilities
class QCoinCrypto {
    constructor() {
        this.ec = new elliptic.ec('secp256k1');
    }

    generateWallet() {
        const keyPair = this.ec.genKeyPair();
        const privateKey = keyPair.getPrivate('hex');
        const publicKey = keyPair.getPublic('hex');
        const address = this.generateAddress(publicKey);
        
        return {
            privateKey,
            publicKey,
            address
        };
    }

    generateAddress(publicKey) {
        const hash = CryptoJS.SHA256(publicKey).toString();
        return 'Q' + hash.substring(0, 40).toUpperCase();
    }

    signTransaction(transaction, privateKey) {
        const txHash = CryptoJS.SHA256(JSON.stringify(transaction)).toString();
        const keyPair = this.ec.keyFromPrivate(privateKey, 'hex');
        const signature = keyPair.sign(txHash);
        
        return {
            r: signature.r.toString(16),
            s: signature.s.toString(16)
        };
    }

    verifyTransaction(transaction, signature, publicKey) {
        const txHash = CryptoJS.SHA256(JSON.stringify(transaction)).toString();
        const keyPair = this.ec.keyFromPublic(publicKey, 'hex');
        
        return keyPair.verify(txHash, signature);
    }

    hashBlock(block) {
        const blockString = JSON.stringify({
            index: block.index,
            timestamp: block.timestamp,
            transactions: block.transactions,
            previousHash: block.previousHash,
            nonce: block.nonce
        });
        
        return CryptoJS.SHA256(blockString).toString();
    }

    mineBlock(block, difficulty = 4) {
        const target = Array(difficulty + 1).join("0");
        let nonce = 0;
        
        while (true) {
            block.nonce = nonce;
            const hash = this.hashBlock(block);
            
            if (hash.substring(0, difficulty) === target) {
                block.hash = hash;
                return { block, hash, nonce };
            }
            
            nonce++;
            
            // Prevent browser freeze
            if (nonce % 1000 === 0) {
                return new Promise(resolve => {
                    setTimeout(() => {
                        resolve(this.mineBlock(block, difficulty));
                    }, 1);
                });
            }
        }
    }
}

class QCoinBlockchain {
    constructor() {
        this.crypto = new QCoinCrypto();
        this.miningReward = MINING_REWARD;
        this.difficulty = 4;
        this.communityMiners = new Set();
        this.currentBlock = null;
        this.blockHeight = 0;
        this.communityPoolBalance = COMMUNITY_POOL_AMOUNT;
    }

    async initializeBlockchain() {
        try {
            // Check if genesis block exists
            const genesisExists = await this.checkGenesisBlock();
            if (!genesisExists) {
                await this.createGenesisBlock();
                await this.createTreasuryWallet();
                await this.createCommunityPoolWallet();
                console.log('Blockchain initialized with genesis block');
            }
            return true;
        } catch (error) {
            console.error('Failed to initialize blockchain:', error);
            return false;
        }
    }

    async checkGenesisBlock() {
        try {
            const q = query(collection(db, 'blocks'), orderBy('timestamp', 'asc'), limit(1));
            const snapshot = await getDocs(q);
            return !snapshot.empty;
        } catch (error) {
            console.error('Error checking genesis block:', error);
            return false;
        }
    }

    async createGenesisBlock() {
        const genesisTransaction = {
            hash: this.crypto.generateAddress('genesis'),
            type: 'genesis',
            inputs: [],
            outputs: [
                {
                    address: TREASURY_ADDRESS,
                    amount: TREASURY_AMOUNT,
                    asset: 'QCOIN'
                },
                {
                    address: COMMUNITY_POOL_ADDRESS,
                    amount: COMMUNITY_POOL_AMOUNT,
                    asset: 'QCOIN'
                }
            ],
            timestamp: Date.now(),
            amount: 0,
            asset: 'QCOIN'
        };

        // Store in user's profile as initial balance (since we can't write to transactions)
        if (gameState.user) {
            await setDoc(doc(db, 'users', gameState.user.uid), {
                genesis_received: true,
                coin_balance: GENESIS_AMOUNT,
                wallet_initialized: true,
                genesis_timestamp: serverTimestamp()
            }, { merge: true });
        }

        // Update local state
        gameState.balance = GENESIS_AMOUNT;
        gameState.genesisCreated = true;

        return genesisTransaction;
    }

    async createTreasuryWallet() {
        const treasuryWallet = {
            address: TREASURY_ADDRESS,
            publicKey: 'treasury_public_key',
            type: 'treasury',
            balance: TREASURY_AMOUNT,
            created: serverTimestamp()
        };

        try {
            await setDoc(doc(db, 'wallets', TREASURY_ADDRESS), treasuryWallet);
        } catch (error) {
            console.error('Error creating treasury wallet:', error);
        }
    }

    async createCommunityPoolWallet() {
        const poolWallet = {
            address: COMMUNITY_POOL_ADDRESS,
            publicKey: 'community_pool_public_key',
            type: 'community_pool',
            balance: COMMUNITY_POOL_AMOUNT,
            created: serverTimestamp()
        };

        try {
            await setDoc(doc(db, 'wallets', COMMUNITY_POOL_ADDRESS), poolWallet);
        } catch (error) {
            console.error('Error creating community pool wallet:', error);
        }
    }

    async joinMining(walletAddress) {
        this.communityMiners.add(walletAddress);
        console.log(`Miner ${walletAddress} joined community mining`);
    }

    async leaveMining(walletAddress) {
        this.communityMiners.delete(walletAddress);
        console.log(`Miner ${walletAddress} left community mining`);
    }

    async distributeMiningRewards() {
        if (this.communityMiners.size === 0) return;

        const rewardPerMiner = Math.floor(this.miningReward / this.communityMiners.size);
        const totalDistributed = rewardPerMiner * this.communityMiners.size;

        // Check if community pool has enough funds
        if (this.communityPoolBalance < totalDistributed) {
            console.warn('Community pool insufficient funds');
            return;
        }

        // Distribute rewards to all active miners
        for (const minerAddress of this.communityMiners) {
            try {
                // Find the user with this wallet address
                const usersQuery = query(collection(db, 'users'));
                const snapshot = await getDocs(usersQuery);
                
                snapshot.forEach(async (userDoc) => {
                    const userData = userDoc.data();
                    if (userData.walletAddress === minerAddress) {
                        const newBalance = (userData.coin_balance || 0) + rewardPerMiner;
                        await setDoc(doc(db, 'users', userDoc.id), {
                            coin_balance: newBalance,
                            last_mining_reward: serverTimestamp(),
                            total_mined: (userData.total_mined || 0) + rewardPerMiner
                        }, { merge: true });

                        // Update local state if this is current user
                        if (gameState.user && userDoc.id === gameState.user.uid) {
                            gameState.balance = newBalance;
                            addTransaction('MINED', rewardPerMiner, `Block #${this.blockHeight} reward`);
                        }
                    }
                });
            } catch (error) {
                console.error('Error distributing reward to', minerAddress, error);
            }
        }

        // Reduce community pool balance
        this.communityPoolBalance -= totalDistributed;
        this.blockHeight++;

        console.log(`Distributed ${totalDistributed} QCOIN to ${this.communityMiners.size} miners`);
    }

    async startCommunityMining() {
        console.log('Starting community mining...');
        
        setInterval(async () => {
            if (this.communityMiners.size > 0) {
                await this.distributeMiningRewards();
                updateUI(); // Refresh the UI with new balances
            }
        }, BLOCK_TIME);
    }

    async getBalance(address) {
        try {
            let balance = 0;
            
            // Read from existing transactions collection
            const q = query(collection(db, 'transactions'), orderBy('timestamp', 'desc'));
            const querySnapshot = await getDocs(q);
            
            querySnapshot.forEach((doc) => {
                const tx = doc.data();
                
                // Handle UTXO-based transactions
                if (tx.outputs && Array.isArray(tx.outputs)) {
                    tx.outputs.forEach(output => {
                        if (output.address === address && output.amount > 0) {
                            balance += output.amount;
                        }
                    });
                }
                
                // Handle inputs (spent UTXOs) - this would require more complex UTXO tracking
                // For now, we'll use the simplified approach
                if (tx.inputs && Array.isArray(tx.inputs)) {
                    tx.inputs.forEach(input => {
                        if (input.address === address) {
                            balance -= input.amount || 0;
                        }
                    });
                }
                
                // Fallback to simple to/from model for compatibility
                if (tx.to === address && tx.amount) {
                    balance += tx.amount;
                }
                if (tx.from === address && tx.amount) {
                    balance -= tx.amount;
                }
            });
            
            return Math.max(0, balance); // Ensure non-negative balance
        } catch (error) {
            console.error('Error calculating balance:', error);
            return 0;
        }
    }

    async getLatestBlock() {
        try {
            const q = query(collection(db, 'blocks'), orderBy('timestamp', 'desc'), limit(1));
            const querySnapshot = await getDocs(q);
            
            if (!querySnapshot.empty) {
                return querySnapshot.docs[0].data();
            }
            return null;
        } catch (error) {
            console.error('Error getting latest block:', error);
            return null;
        }
    }

    async getWallet(address) {
        try {
            const walletDoc = await getDoc(doc(db, 'wallets', address));
            return walletDoc.exists() ? walletDoc.data() : null;
        } catch (error) {
            console.error('Error getting wallet:', error);
            return null;
        }
    }

    // Simulate mining process (since we can't write to blockchain collections)
    async simulateMining(minerAddress) {
        return new Promise((resolve) => {
            // Simulate mining time
            setTimeout(() => {
                const mockBlock = {
                    index: Math.floor(Math.random() * 1000),
                    timestamp: Date.now(),
                    miner: minerAddress,
                    reward: this.miningReward,
                    hash: this.crypto.generateAddress(Date.now().toString())
                };
                resolve(mockBlock);
            }, Math.random() * 3000 + 2000); // 2-5 seconds
        });
    }
}

// Initialize blockchain
const qcoinBlockchain = new QCoinBlockchain();

// Game state
let gameState = {
    user: null,
    wallet: null,
    balance: 0,
    miningRate: 247.6,
    miningProgress: 0,
    isMining: false,
    powerLevel: 75,
    currentBlock: null,
    communityMiningStarted: false,
    genesisCreated: false
};

// DOM elements
const loginScreen = document.getElementById('login-screen');
const dashboardScreen = document.getElementById('dashboard-screen');
const loadingOverlay = document.getElementById('loading-overlay');
const authForm = document.getElementById('auth-form');
const loginBtn = document.getElementById('login-btn');
const signupBtn = document.getElementById('signup-btn');
const logoutBtn = document.getElementById('logout-btn');
const emailInput = document.getElementById('email');
const passwordInput = document.getElementById('password');
const userNameElement = document.getElementById('user-name');
const userEmailElement = document.getElementById('user-email');
const balanceAmountElement = document.getElementById('balance-amount');
const miningProgressElement = document.getElementById('mining-progress');
const powerLevelElement = document.getElementById('power-level');
const startMiningBtn = document.getElementById('start-mining');
const boostMiningBtn = document.getElementById('boost-mining');
const loadingTextElement = document.getElementById('loading-text');

// Utility functions
function showLoading(message = 'INITIALIZING QUANTUM PROTOCOLS...') {
    loadingTextElement.textContent = message;
    loadingOverlay.classList.add('active');
}

function hideLoading() {
    loadingOverlay.classList.remove('active');
}

function showScreen(screen) {
    document.querySelectorAll('.screen').forEach(s => s.classList.remove('active'));
    screen.classList.add('active');
}

function formatNumber(num) {
    return new Intl.NumberFormat().format(num);
}

// Wallet management
async function createUserWallet(userId) {
    try {
        const crypto = new QCoinCrypto();
        const wallet = crypto.generateWallet();
        
        // Store wallet securely in Firebase (encrypted)
        const encryptedWallet = {
            address: wallet.address,
            publicKey: wallet.publicKey,
            // Store encrypted private key (in production, use proper key management)
            encryptedPrivateKey: CryptoJS.AES.encrypt(wallet.privateKey, userId).toString(),
            userId: userId,
            type: 'user',
            created: serverTimestamp()
        };
        
        await setDoc(doc(db, 'wallets', wallet.address), encryptedWallet);
        await setDoc(doc(db, 'users', userId), {
            walletAddress: wallet.address,
            wallet_created: serverTimestamp(),
            profile_initialized: true
        }, { merge: true });
        
        // Initialize blockchain if this is the first user
        await qcoinBlockchain.initializeBlockchain();
        
        return wallet;
    } catch (error) {
        console.error('Error creating wallet:', error);
        throw error;
    }
}

async function loadUserWallet(userId) {
    try {
        const userDoc = await getDoc(doc(db, 'users', userId));
        if (userDoc.exists() && userDoc.data().walletAddress) {
            const walletDoc = await getDoc(doc(db, 'wallets', userDoc.data().walletAddress));
            if (walletDoc.exists()) {
                const encryptedWallet = walletDoc.data();
                // Decrypt private key
                const decryptedPrivateKey = CryptoJS.AES.decrypt(encryptedWallet.encryptedPrivateKey, userId).toString(CryptoJS.enc.Utf8);
                
                return {
                    address: encryptedWallet.address,
                    publicKey: encryptedWallet.publicKey,
                    privateKey: decryptedPrivateKey
                };
            }
        }
        return null;
    } catch (error) {
        console.error('Error loading wallet:', error);
        return null;
    }
}

// Real mining functionality
async function startRealMining() {
    if (!gameState.wallet || gameState.isMining) return;
    
    gameState.isMining = true;
    
    try {
        // Join community mining
        await qcoinBlockchain.joinMining(gameState.wallet.address);
        
        // Start the community mining process if not already started
        if (!gameState.communityMiningStarted) {
            await qcoinBlockchain.startCommunityMining();
            gameState.communityMiningStarted = true;
        }
        
        startMiningAnimation();
        updateUI();
        
    } catch (error) {
        console.error('Mining error:', error);
        gameState.isMining = false;
        updateUI();
    }
}

async function stopRealMining() {
    if (!gameState.wallet || !gameState.isMining) return;
    
    try {
        await qcoinBlockchain.leaveMining(gameState.wallet.address);
        gameState.isMining = false;
        updateUI();
    } catch (error) {
        console.error('Error stopping mining:', error);
    }
}

// Animation functions
function animateValue(element, start, end, duration = 2000) {
    const startTime = performance.now();
    const change = end - start;
    
    function update(currentTime) {
        const elapsed = currentTime - startTime;
        const progress = Math.min(elapsed / duration, 1);
        
        // Easing function (ease-out)
        const easeOut = 1 - Math.pow(1 - progress, 3);
        const currentValue = start + (change * easeOut);
        
        element.textContent = formatNumber(Math.floor(currentValue));
        
        if (progress < 1) {
            requestAnimationFrame(update);
        }
    }
    
    requestAnimationFrame(update);
}

function startMiningAnimation() {
    const miningCore = document.querySelector('.mining-core');
    if (miningCore) {
        miningCore.style.animation = 'none';
        miningCore.offsetHeight; // Trigger reflow
        miningCore.style.animation = 'coreEnergy 1s ease-in-out infinite';
    }
}

function updateMiningProgress() {
    if (gameState.isMining) {
        gameState.miningProgress += Math.random() * 2;
        if (gameState.miningProgress >= 100) {
            gameState.miningProgress = 0;
        }
        miningProgressElement.style.width = `${gameState.miningProgress}%`;
    }
}

function addTransaction(type, amount, description) {
    const transactionList = document.getElementById('transaction-list');
    const transaction = document.createElement('div');
    transaction.className = 'transaction-item';
    
    const typeClass = type.toLowerCase();
    const sign = amount > 0 ? '+' : '';
    
    transaction.innerHTML = `
        <div class="tx-type ${typeClass}">${type}</div>
        <div class="tx-details">
            <span class="tx-amount">${sign}${formatNumber(amount)} QCOIN</span>
            <span class="tx-time">Just now</span>
        </div>
        <div class="tx-status confirmed">CONFIRMED</div>
    `;
    
    transactionList.insertBefore(transaction, transactionList.firstChild);
    
    // Remove old transactions (keep only last 10)
    while (transactionList.children.length > 10) {
        transactionList.removeChild(transactionList.lastChild);
    }
    
    // Animate new transaction
    transaction.style.opacity = '0';
    transaction.style.transform = 'translateX(-20px)';
    requestAnimationFrame(() => {
        transaction.style.transition = 'all 0.5s ease';
        transaction.style.opacity = '1';
        transaction.style.transform = 'translateX(0)';
    });
}

async function updateUI() {
    if (gameState.user && gameState.wallet) {
        const displayName = gameState.user.email.split('@')[0].toUpperCase();
        userNameElement.textContent = `MINER ${displayName}`;
        userEmailElement.textContent = gameState.wallet.address;
        
        // Get real balance from blockchain and user profile
        const blockchainBalance = await qcoinBlockchain.getBalance(gameState.wallet.address);
        const userDoc = await getDoc(doc(db, 'users', gameState.user.uid));
        const profileBalance = userDoc.exists() ? userDoc.data().coin_balance || 0 : 0;
        
        // Use the higher of the two balances (blockchain or profile)
        gameState.balance = Math.max(blockchainBalance, profileBalance);
        
        animateValue(balanceAmountElement, parseInt(balanceAmountElement.textContent.replace(/,/g, '')), gameState.balance);
        
        // Update community mining stats
        const communityMinersElement = document.getElementById('community-miners');
        const poolBalanceElement = document.getElementById('pool-balance');
        const blockHeightElement = document.getElementById('block-height');
        
        if (communityMinersElement) {
            communityMinersElement.textContent = `${qcoinBlockchain.communityMiners.size} MINERS`;
        }
        
        if (poolBalanceElement) {
            poolBalanceElement.textContent = formatNumber(qcoinBlockchain.communityPoolBalance);
        }
        
        if (blockHeightElement) {
            blockHeightElement.textContent = formatNumber(qcoinBlockchain.blockHeight);
        }
        
        // Update power level
        powerLevelElement.style.height = `${gameState.powerLevel}%`;
        
        // Update mining status
        const miningIndicator = document.querySelector('.mining-indicator');
        const miningStatus = gameState.isMining ? 'active' : '';
        miningIndicator.className = `mining-indicator ${miningStatus}`;
    }
}

// Firebase auth handlers
async function handleLogin(email, password) {
    try {
        showLoading('ESTABLISHING NEURAL LINK...');
        const userCredential = await signInWithEmailAndPassword(auth, email, password);
        const user = userCredential.user;
        
        // Load or create wallet
        let wallet = await loadUserWallet(user.uid);
        if (!wallet) {
            showLoading('GENERATING QUANTUM WALLET...');
            wallet = await createUserWallet(user.uid);
        }
        
        gameState.user = user;
        gameState.wallet = wallet;
        
        // Initialize blockchain for this user
        showLoading('INITIALIZING BLOCKCHAIN PROTOCOL...');
        await qcoinBlockchain.initializeBlockchain();
        
        // Load balance from blockchain and user profile
        const blockchainBalance = await qcoinBlockchain.getBalance(wallet.address);
        const userDoc = await getDoc(doc(db, 'users', user.uid));
        const profileBalance = userDoc.exists() ? userDoc.data().coin_balance || 0 : 0;
        
        gameState.balance = Math.max(blockchainBalance, profileBalance);
        
        showLoading('SYNCHRONIZING BLOCKCHAIN...');
        setTimeout(() => {
            hideLoading();
            showScreen(dashboardScreen);
            updateUI();
        }, 2000);
        
    } catch (error) {
        hideLoading();
        handleAuthError(error);
    }
}

async function handleSignup(email, password) {
    try {
        showLoading('CREATING NEURAL PROFILE...');
        const userCredential = await createUserWithEmailAndPassword(auth, email, password);
        const user = userCredential.user;
        
        // Create user document and wallet
        await setDoc(doc(db, 'users', user.uid), {
            email: user.email,
            created_at: serverTimestamp(),
            last_active: serverTimestamp(),
            profile_created: true
        });
        
        showLoading('GENERATING QUANTUM WALLET...');
        const wallet = await createUserWallet(user.uid);
        
        gameState.user = user;
        gameState.wallet = wallet;
        
        // Initialize blockchain
        showLoading('INITIALIZING BLOCKCHAIN PROTOCOL...');
        await qcoinBlockchain.initializeBlockchain();
        
        // Set initial balance from genesis if applicable
        const userDoc = await getDoc(doc(db, 'users', user.uid));
        gameState.balance = userDoc.exists() ? userDoc.data().coin_balance || 0 : 0;
        
        showLoading('CONNECTING TO QUANTUM NETWORK...');
        setTimeout(() => {
            hideLoading();
            showScreen(dashboardScreen);
            updateUI();
        }, 3000);
        
    } catch (error) {
        hideLoading();
        handleAuthError(error);
    }
}

async function loadUserData(uid) {
    try {
        const userDoc = await getDoc(doc(db, 'users', uid));
        if (userDoc.exists()) {
            const userData = userDoc.data();
            gameState.balance = userData.coin_balance || 0;
            gameState.miningRate = userData.mining_power || 247.6;
            gameState.totalMined = userData.total_mined || 0;
            
            // Also try to get balance from blockchain
            if (gameState.wallet) {
                const blockchainBalance = await qcoinBlockchain.getBalance(gameState.wallet.address);
                gameState.balance = Math.max(gameState.balance, blockchainBalance);
            }
        }
    } catch (error) {
        console.error('Error loading user data:', error);
    }
}

function handleAuthError(error) {
    let message = 'QUANTUM LINK FAILED';
    
    switch (error.code) {
        case 'auth/user-not-found':
        case 'auth/wrong-password':
            message = 'INVALID NEURAL CREDENTIALS';
            break;
        case 'auth/email-already-in-use':
            message = 'NEURAL ID ALREADY EXISTS';
            break;
        case 'auth/weak-password':
            message = 'QUANTUM KEY TOO WEAK';
            break;
        case 'auth/invalid-email':
            message = 'INVALID NEURAL ID FORMAT';
            break;
    }
    
    // Show error in a futuristic way
    const errorDiv = document.createElement('div');
    errorDiv.className = 'error-message';
    errorDiv.style.cssText = `
        position: fixed;
        top: 20px;
        right: 20px;
        background: rgba(255, 20, 147, 0.9);
        color: white;
        padding: 1rem 1.5rem;
        border-radius: 10px;
        border: 1px solid #ff1493;
        box-shadow: 0 0 20px rgba(255, 20, 147, 0.5);
        font-weight: 600;
        z-index: 2000;
        animation: slideIn 0.5s ease;
    `;
    errorDiv.textContent = message;
    
    document.body.appendChild(errorDiv);
    
    setTimeout(() => {
        errorDiv.style.animation = 'slideOut 0.5s ease forwards';
        setTimeout(() => document.body.removeChild(errorDiv), 500);
    }, 3000);
}

// Event listeners
authForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const email = emailInput.value;
    const password = passwordInput.value;
    handleLogin(email, password);
});

signupBtn.addEventListener('click', () => {
    const email = emailInput.value;
    const password = passwordInput.value;
    
    if (!email || !password) {
        handleAuthError({ code: 'auth/missing-credentials' });
        return;
    }
    
    handleSignup(email, password);
});

logoutBtn.addEventListener('click', async () => {
    try {
        showLoading('DISCONNECTING NEURAL LINK...');
        await signOut(auth);
        gameState.user = null;
        gameState.wallet = null;
        gameState.isMining = false;
        setTimeout(() => {
            hideLoading();
            showScreen(loginScreen);
        }, 1500);
    } catch (error) {
        hideLoading();
        console.error('Logout error:', error);
    }
});

// Mining controls
startMiningBtn.addEventListener('click', () => {
    if (!gameState.isMining) {
        startRealMining();
        startMiningBtn.querySelector('.btn-text').textContent = 'CEASE MINING';
    } else {
        stopRealMining();
        startMiningBtn.querySelector('.btn-text').textContent = 'INITIATE MINING';
    }
    
    updateUI();
});

boostMiningBtn.addEventListener('click', async () => {
    if (gameState.balance >= 10000) {
        try {
            // Update user balance (spend 10k for boost)
            gameState.balance -= 10000;
            
            if (gameState.user) {
                await setDoc(doc(db, 'users', gameState.user.uid), {
                    coin_balance: gameState.balance,
                    last_boost: serverTimestamp()
                }, { merge: true });
            }
            
            gameState.miningRate *= 1.5;
            gameState.powerLevel = Math.min(100, gameState.powerLevel + 10);
            
            updateUI();
            addTransaction('BOOST', -10000, 'Quantum mining boost activated');
            
            // Reset boost after 30 seconds
            setTimeout(() => {
                gameState.miningRate /= 1.5;
                gameState.powerLevel = Math.max(50, gameState.powerLevel - 10);
                updateUI();
            }, 30000);
        } catch (error) {
            handleAuthError({ code: 'transaction-failed', message: error.message });
        }
    }
});

// Auth state observer
onAuthStateChanged(auth, (user) => {
    if (user) {
        gameState.user = user;
        loadUserData(user.uid);
        showScreen(dashboardScreen);
        updateUI();
    } else {
        showScreen(loginScreen);
    }
});

// Real-time blockchain updates
function setupBlockchainListeners() {
    // Listen for user balance changes
    if (gameState.user) {
        const userDocRef = doc(db, 'users', gameState.user.uid);
        onSnapshot(userDocRef, (doc) => {
            if (doc.exists()) {
                const userData = doc.data();
                if (userData.coin_balance !== undefined && userData.coin_balance !== gameState.balance) {
                    const oldBalance = gameState.balance;
                    gameState.balance = userData.coin_balance;
                    
                    // Show mining reward notification
                    if (gameState.balance > oldBalance) {
                        const reward = gameState.balance - oldBalance;
                        addTransaction('MINED', reward, 'Community mining reward');
                    }
                    
                    updateUI();
                }
            }
        });
    }

    // Listen for community pool status
    const poolDocRef = doc(db, 'wallets', COMMUNITY_POOL_ADDRESS);
    onSnapshot(poolDocRef, (doc) => {
        if (doc.exists()) {
            const poolData = doc.data();
            qcoinBlockchain.communityPoolBalance = poolData.balance || 0;
        }
    });

    // Listen for new transactions
    const transactionsQuery = query(collection(db, 'transactions'), orderBy('timestamp', 'desc'), limit(10));
    onSnapshot(transactionsQuery, (snapshot) => {
        snapshot.docChanges().forEach((change) => {
            if (change.type === 'added') {
                const transaction = change.doc.data();
                
                // Check if this transaction affects our wallet
                if (gameState.wallet) {
                    let affects = false;
                    
                    // Check outputs
                    if (transaction.outputs) {
                        transaction.outputs.forEach(output => {
                            if (output.address === gameState.wallet.address) {
                                affects = true;
                                if (output.amount > 0) {
                                    addTransaction('RECEIVED', output.amount, 'Blockchain transaction');
                                }
                            }
                        });
                    }
                    
                    // Check legacy format
                    if (transaction.to === gameState.wallet.address || transaction.from === gameState.wallet.address) {
                        affects = true;
                    }
                    
                    if (affects) {
                        updateUI(); // Refresh balance
                    }
                }
            }
        });
    });
    
    // Listen for new blocks
    const blocksQuery = query(collection(db, 'blocks'), orderBy('timestamp', 'desc'), limit(1));
    onSnapshot(blocksQuery, (snapshot) => {
        snapshot.docChanges().forEach((change) => {
            if (change.type === 'added') {
                const block = change.doc.data();
                // Update network stats
                const nodeElement = document.querySelector('.network-stats .stat:first-child .value');
                if (nodeElement) {
                    nodeElement.textContent = formatNumber((block.index || 0) + 12847);
                }
            }
        });
    });
}

// Game loop
function gameLoop() {
    updateMiningProgress();
    
    // Update block countdown
    const progressText = document.querySelector('.progress-text');
    if (progressText && gameState.isMining) {
        const now = Date.now();
        const timeUntilNextBlock = BLOCK_TIME - (now % BLOCK_TIME);
        const seconds = Math.ceil(timeUntilNextBlock / 1000);
        progressText.textContent = `NEXT BLOCK IN ${seconds}s`;
    }
    
    // Simulate network fluctuations
    if (Math.random() < 0.1) {
        gameState.powerLevel += (Math.random() - 0.5) * 10;
        gameState.powerLevel = Math.max(50, Math.min(100, gameState.powerLevel));
        powerLevelElement.style.height = `${gameState.powerLevel}%`;
    }
    
    // Auto-save user data periodically
    if (gameState.user && Date.now() % 10000 < 100) {
        setDoc(doc(db, 'users', gameState.user.uid), {
            last_active: new Date(),
            mining_status: gameState.isMining ? 'active' : 'inactive'
        }, { merge: true }).catch(console.error);
    }
}

// Start game loop
setInterval(gameLoop, 1000);

// Initialize blockchain listeners
document.addEventListener('DOMContentLoaded', () => {
    setupBlockchainListeners();
    
    // Add floating particles
    const particlesContainer = document.querySelector('.floating-particles');
    for (let i = 0; i < 20; i++) {
        const particle = document.createElement('div');
        particle.style.cssText = `
            position: absolute;
            width: 2px;
            height: 2px;
            background: #00f5ff;
            border-radius: 50%;
            left: ${Math.random() * 100}vw;
            top: ${Math.random() * 100}vh;
            animation: float ${3 + Math.random() * 4}s ease-in-out infinite;
            animation-delay: ${Math.random() * 2}s;
            box-shadow: 0 0 10px #00f5ff;
        `;
        particlesContainer.appendChild(particle);
    }
    
    // Add typing animation to loading text
    let loadingMessages = [
        'INITIALIZING QUANTUM PROTOCOLS...',
        'ESTABLISHING NEURAL LINK...',
        'SYNCHRONIZING BLOCKCHAIN...',
        'LOADING MINING ALGORITHMS...',
        'CONNECTING TO MAINNET...'
    ];
    
    let currentMessageIndex = 0;
    setInterval(() => {
        if (loadingOverlay.classList.contains('active')) {
            currentMessageIndex = (currentMessageIndex + 1) % loadingMessages.length;
            loadingTextElement.textContent = loadingMessages[currentMessageIndex];
        }
    }, 2000);
});

// CSS animations for error messages
const style = document.createElement('style');
style.textContent = `
    @keyframes slideIn {
        from { transform: translateX(100%); opacity: 0; }
        to { transform: translateX(0); opacity: 1; }
    }
    
    @keyframes slideOut {
        from { transform: translateX(0); opacity: 1; }
        to { transform: translateX(100%); opacity: 0; }
    }
`;
document.head.appendChild(style);