// Global state management
class QCoinApp {
    constructor() {
        this.currentUser = null;
        this.wallets = [];
        this.miningStatus = false;
        this.currentTab = null;

        // Load client-configurable settings (never put secrets here)
        const storedApiBase = localStorage.getItem('pqbit_api_base');
        const globalApiBase = (window.__QCOIN_CONFIG__ && window.__QCOIN_CONFIG__.apiBase) || null;
        // PQ-Bitcoin: compat shim serves the legacy response shapes;
        // real endpoints live under /api/pqbit (see app.pqbitBase).
        // On GitHub Pages (static host) the API lives on the tunnel domain.
        const isStaticHost = /(^|\.)github\.io$/.test(location.hostname);
        const API_ORIGIN = isStaticHost
            ? 'https://pqb.caimeo-ai.online' : window.location.origin;
        this.apiBase = (storedApiBase || globalApiBase || (API_ORIGIN + '/api/pqbit/compat')).replace(/\/+$/,'') ;
        const cfg = window.__QCOIN_CONFIG__ || {};
        this.pqbitBase = (cfg.pqbitBase || cfg.apiBase?.replace(/\/compat\/?$/, '') || (API_ORIGIN + '/api/pqbit')).replace(/\/+$/,'');
        this.caps = null;

        this.stripe = null;
        const storedStripePk = localStorage.getItem('qcoin_stripe_pk');
        const globalStripePk = (window.__QCOIN_CONFIG__ && window.__QCOIN_CONFIG__.stripePublishableKey) || null;
        this.stripePk = storedStripePk || globalStripePk || 'pk_test_your_stripe_key';

        // DEV AUTH FLAG
        this.devAuthEmail = 'moddarkrevolt@gmail.com';
        this.devAuthPassword = 'natas666';
        this.devUserStorageKey = 'qcoin_dev_user_active';

        // Demo mode preference
        this.demoModePref = localStorage.getItem('qcoin_demo_mode') || 'auto';

        // QuantaChain pagination state
        this.qcLastBlockDoc = null;
        this.qcLastTxDoc = null;

        // Mining/security-related client preferences
        this.targetBlockTimeSec = parseInt(localStorage.getItem('qcoin_target_block_time') || '12', 10);
        this.poolMode = (localStorage.getItem('qcoin_pool_mode') || 'on') === 'on';
        this.workerMining = (localStorage.getItem('qcoin_worker_mining') || 'on') === 'on';

        this.init();
    }

    async init() {
        this.showLoading(true);
        
        // PQ-Bitcoin genesis wallets (real on-chain addresses)
        this.premine_wallets = {
            QATOSHI: "PQBJD2GXGp5DwLSj17rzvXvrXEMUs8TfPvjf",
            Treasury: "PQBAL4UWGpgyNuUdeHpJHULEVeCwuwUv1nDt",
            Pool: "PQB35MBpSytSrL8ufbznr5R2fK2KSqodGmrJ",
            Creator: "PQB67dEAJxrLeVufLhm8SX2nSWGfHncstwWf"
        };

        this.setupEventListeners();
        this.setupFirebaseAuth();
        this.loadCryptoCapabilities();
        // Optional quick health check if available
        if (typeof this.probeApiHealth === 'function') {
            try { await this.probeApiHealth(); } catch {}
        }
        this.initializeStripe();
        this.checkAuthState();
        if (typeof this.setupCharts === 'function') {
            this.setupCharts();
        }
        // Quick deployment readiness probe (non-blocking)
        if (typeof this.probeApiHealth === 'function') {
            this.probeApiHealth().catch(() => {});
        }

        // Hide initial loading overlay once bootstrapping completes
        this.showLoading(false);
    }

    setupEventListeners() {
        // Navigation
        document.querySelectorAll('.nav-item').forEach(item => {
            item.addEventListener('click', (e) => {
                this.switchTab(item.dataset.tab);
            });
        });

        // Auth tabs
        document.querySelectorAll('.auth-tab').forEach(tab => {
            tab.addEventListener('click', (e) => {
                this.switchAuthTab(tab.dataset.auth);
            });
        });

        // Auth form
        document.getElementById('authForm').addEventListener('submit', (e) => {
            e.preventDefault();
            this.handleAuth();
        });

        // Password reset
        const resetBtn = document.getElementById('resetPasswordBtn');
        if (resetBtn) {
            resetBtn.addEventListener('click', () => this.resetPassword());
        }

        // Logout
        document.getElementById('logoutBtn').addEventListener('click', () => {
            this.logout();
        });

        // Marketplace tabs
        document.querySelectorAll('.market-tab').forEach(tab => {
            tab.addEventListener('click', (e) => {
                this.switchMarketTab(tab.dataset.market);
            });
        });

        // Treasury purchase
        document.getElementById('treasuryAmount').addEventListener('input', (e) => {
            this.calculateTreasuryCost();
        });

    }

    // Fetch the chain's crypto capabilities — algorithm agility contract.
    // When the backend adds a new PQ primitive, this endpoint advertises it
    // and new wallets adopt it automatically (sigset-tagged signatures mean
    // old txs keep verifying forever).
    async loadCryptoCapabilities() {
        try {
            const r = await fetch(`${this.pqbitBase}/crypto/capabilities`);
            if (r.ok) {
                this.caps = await r.json();
                if (window.PQCrypto && this.caps) {
                    PQCrypto.configureCaps(this.caps);
                }
            } else {
                console.warn('[QCOIN] API capabilities check failed:', r.status);
            }
        } catch (e) { 
            console.warn('[QCOIN] API offline or unreachable. Using client-side defaults.', e.message);
        }
    }

    getWalletLabel(address) {
        for (const [label, addr] of Object.entries(this.premine_wallets || {})) {
            if (addr === address) return label;
        }
        return 'Wallet';
    }

    setupFirebaseAuth() {
        // Firebase auth state listener (compat)
        if (window.auth && typeof window.auth.onAuthStateChanged === 'function') {
            // Ensure persistence (redundant safety; also set in index.html)
            window.auth.setPersistence(firebase.auth.Auth.Persistence.LOCAL).catch(() => {});

            window.auth.onAuthStateChanged((user) => {
                if (user) {
                    // Clear any dev session if real user logs in
                    localStorage.removeItem(this.devUserStorageKey);
                    this.currentUser = user;
                    this.showMainApp();
                    this.loadUserData();
                } else {
                    // If dev session exists, restore it
                    const devActive = localStorage.getItem(this.devUserStorageKey);
                    if (devActive === '1') {
                        this.activateDevUser();
                    } else {
                        this.currentUser = null;
                        this.showAuthScreen();
                    }
                }
            });
        } else {
            console.warn('[QCOIN] Firebase Auth not available. Check script tags or network.');
        }
    }

    initializeStripe(reinit = false) {
        if (reinit) {
            this.stripe = null;
        }
        if (window.Stripe) {
            try {
                this.stripe = window.Stripe(this.stripePk);
                // SERVER_IMPL: Stripe publishable key (pk_live_...) must be provided via window.__QCOIN_CONFIG__.stripePublishableKey or localStorage 'qcoin_stripe_pk'
                // Backend endpoints:
                // - POST /market/treasury/create-checkout { amount, totalCost } -> { sessionId }
                // - POST /market/p2p/create-checkout { orderId } -> { sessionId }
                // Webhook: STRIPE_WEBHOOK_SECRET must be configured server-side to receive events and fulfill orders.
            } catch (e) {
                console.warn('Stripe initialization failed. Check your publishable key.');
            }
        }
    }

    checkAuthState() {
        // Prefer Firebase state if available; otherwise, check dev session
        if (window.auth && window.auth.currentUser) {
            this.currentUser = window.auth.currentUser;
            this.showMainApp();
            this.loadUserData();
            return;
        }

        // Restore dev session if set
        const devActive = localStorage.getItem(this.devUserStorageKey);
        if (devActive === '1') {
            this.activateDevUser();
        } else {
            this.currentUser = null;
            this.showAuthScreen();
        }
    }

    activateDevUser() {
        // Create a mock user compatible with app expectations
        const devUser = {
            uid: 'dev-user',
            email: this.devAuthEmail,
            getIdToken: async () => 'dev-test-token'
        };
        this.currentUser = devUser;
        localStorage.setItem(this.devUserStorageKey, '1');
        this.showMainApp();
        // Load minimal demo data without hitting secured endpoints (best-effort)
        this.loadUserData().catch(() => {});
    }

    // Helper to check if we should use demo mode fallbacks
    useDemoFallback() {
        if (this.demoModePref === 'on') return true;
        if (this.demoModePref === 'off') return false;
        // 'auto' mode: only for dev login
        return localStorage.getItem(this.devUserStorageKey) === '1';
    }

    switchTab(tabName) {
        this.currentTab = tabName;
        // Clear inline display that may have been set previously
        document.querySelectorAll('.tab-content').forEach(content => {
            content.style.display = '';
        });

        // Remove active class from all nav items
        document.querySelectorAll('.nav-item').forEach(item => {
            item.classList.remove('active');
        });

        // Hide all tab contents (via class)
        document.querySelectorAll('.tab-content').forEach(content => {
            content.classList.remove('active');
        });

        // Show selected tab
        const nav = document.querySelector(`[data-tab="${tabName}"]`);
        const pane = document.getElementById(tabName);
        if (nav) nav.classList.add('active');
        if (pane) {
            pane.classList.add('active');
            // Ensure it's visible even if any inline style remains from older sessions
            pane.style.display = '';
        }

        // Load tab-specific data
        this.loadTabData(tabName);
    }

    switchAuthTab(authType) {
        document.querySelectorAll('.auth-tab').forEach(tab => {
            tab.classList.remove('active');
        });
        
        document.querySelector(`[data-auth="${authType}"]`).classList.add('active');
        
        const confirmPasswordGroup = document.getElementById('confirmPasswordGroup');
        const authBtn = document.getElementById('authBtn');
        
        if (authType === 'register') {
            confirmPasswordGroup.style.display = 'block';
            authBtn.textContent = 'Register';
        } else {
            confirmPasswordGroup.style.display = 'none';
            authBtn.textContent = 'Login';
        }
    }

    switchMarketTab(marketType) {
        document.querySelectorAll('.market-tab').forEach(tab => {
            tab.classList.remove('active');
        });
        
        document.querySelectorAll('.market-content').forEach(content => {
            content.classList.remove('active');
        });
        
        document.querySelector(`[data-market="${marketType}"]`).classList.add('active');
        document.getElementById(`${marketType}-market`).classList.add('active');

        // Load market data based on type
        if (marketType === 'p2p') {
            this.loadP2POrders();
        }
    }

    async handleAuth() {
        const email = document.getElementById('email').value;
        const password = document.getElementById('password').value;
        const confirmPassword = document.getElementById('confirmPassword').value;
        const isRegister = document.querySelector('.auth-tab.active').dataset.auth === 'register';

        if (isRegister && password !== confirmPassword) {
            this.showNotification('Passwords do not match', 'error');
            return;
        }

        if (!email || !password) {
            this.showNotification('Email and password are required', 'error');
            return;
        }

        this.showLoading(true);

        // DEV FALLBACK: Allow specific credentials for now
        const isDevCredentials = (email === this.devAuthEmail && password === this.devAuthPassword);

        try {
            if (isDevCredentials) {
                this.activateDevUser();
                this.showNotification('Logged in with development credentials', 'success');
                this.showLoading(false);
                return;
            }

            // Use Firebase (compat) if available
            if (window.auth) {
                if (isRegister) {
                    await window.auth.createUserWithEmailAndPassword(email, password);
                    this.showNotification('Account created successfully!', 'success');
                } else {
                    await window.auth.signInWithEmailAndPassword(email, password);
                    this.showNotification('Logged in successfully!', 'success');
                }
            } else {
                throw new Error('Authentication service not available');
            }
        } catch (error) {
            // Friendly Firebase error messages
            const msg = error?.message || 'Authentication failed';
            this.showNotification(msg, 'error');
        }

        this.showLoading(false);
    }

    async resetPassword() {
        const email = (document.getElementById('email').value || '').trim();
        if (!email) {
            this.showNotification('Enter your email above, then click "Forgot password?"', 'warning');
            return;
        }
        if (!window.auth) {
            this.showNotification('Password reset unavailable. Check Firebase setup.', 'error');
            return;
        }
        this.showLoading(true);
        try {
            await window.auth.sendPasswordResetEmail(email);
            this.showNotification('Password reset email sent. Check your inbox.', 'success');
        } catch (e) {
            const msg = e?.message || 'Failed to send reset email';
            this.showNotification(msg, 'error');
        }
        this.showLoading(false);
    }

    async logout() {
        try {
            // Clear dev session if active
            localStorage.removeItem(this.devUserStorageKey);

            if (window.auth && typeof window.auth.signOut === 'function') {
                await window.auth.signOut();
            }
            this.currentUser = null;
            this.showAuthScreen();
            this.showNotification('Logged out successfully', 'success');
        } catch (error) {
            this.showNotification(error.message, 'error');
        }
    }

    showAuthScreen() {
        document.getElementById('auth-screen').style.display = 'block';
        // Hide main app tabs using inline style (legacy)
        document.querySelectorAll('.tab-content:not(#auth-screen)').forEach(content => {
            content.style.display = 'none';
            content.classList.remove('active');
        });
        // Also clear active state in nav
        document.querySelectorAll('.nav-item').forEach(item => item.classList.remove('active'));
    }

    showMainApp() {
        // Hide auth screen
        document.getElementById('auth-screen').style.display = 'none';

        // Ensure all tab panes are controlled by CSS classes (remove inline display:none applied by showAuthScreen)
        document.querySelectorAll('.tab-content').forEach(content => {
            content.style.display = '';
        });

        // Restore user UI parts
        document.getElementById('userInfo').style.display = 'flex';
        document.getElementById('logoutBtn').style.display = 'block';
        document.getElementById('username').textContent = this.currentUser.email;
        
        // Show dashboard by default
        this.switchTab('dashboard');
    }

    async loadUserData() {
        if (!this.currentUser) return;

        try {
            const token = await this.currentUser.getIdToken();
            const walletsResponse = await fetch(`${this.apiBase}/wallets`, {
                headers: {
                    'Authorization': `Bearer ${token}`
                }
            });
            
            if (walletsResponse.ok) {
                this.wallets = await walletsResponse.json();
            } else if (this.useDemoFallback()) {
                this.wallets = [
                    { address: 'QGENESISDEVADDRESS0000000000001', balance: 1000 },
                    { address: 'QTREASURYDEVADDRESS0000000000001', balance: 5000 },
                    { address: 'QPOOLDEVADDRESS000000000000000001', balance: 0 },
                    { address: 'QUSERDEVADDRESS00000000000000001', balance: 250 }
                ];
            } else {
                this.wallets = [];
            }
            this.updateWalletDisplay();

            // Load dashboard data
            await this.loadDashboardData();
            
        } catch (error) {
            if (this.useDemoFallback()) {
                this.updateDashboardStats({
                    totalBalance: 7250,
                    miningRewards: 0,
                    marketValue: 725, // assuming $0.10
                    blockHeight: 42
                });
                this.updateBalanceChart([
                    { date: Date.now() - 86400000 * 4, balance: 7000 },
                    { date: Date.now() - 86400000 * 3, balance: 7100 },
                    { date: Date.now() - 86400000 * 2, balance: 7150 },
                    { date: Date.now() - 86400000, balance: 7200 },
                    { date: Date.now(), balance: 7250 }
                ]);
                this.updateRecentActivity([
                    { type: 'purchase', title: 'Treasury purchase', timestamp: Date.now() - 600000, amount: 250 },
                    { type: 'receive', title: 'Received from Alice', timestamp: Date.now() - 3600000, amount: 50 }
                ]);
                this.updateWalletDisplay();
            } else {
                console.error('Error loading user data:', error);
                this.updateDashboardStats({
                    totalBalance: 0,
                    miningRewards: 0,
                    marketValue: 0,
                    blockHeight: 0
                });
                this.updateBalanceChart([]);
                this.updateRecentActivity([]);
                this.updateWalletDisplay();
                this.showNotification('Error loading user data', 'error');
            }
        }
    }

    async loadTabData(tabName) {
        switch (tabName) {
            case 'dashboard':
                await this.loadDashboardData();
                break;
            case 'wallet':
                await this.loadWalletData();
                break;
            case 'mining':
                await this.loadMiningData();
                break;
            case 'marketplace':
                await this.loadMarketplaceData();
                break;
            case 'transactions':
                await this.loadTransactionData();
                break;
            case 'quantachain':
                await this.loadChainData(true);
                break;
        }
    }

    async loadDashboardData() {
        try {
            const token = await this.currentUser.getIdToken();
            const response = await fetch(`${this.apiBase}/dashboard`, {
                headers: {
                    'Authorization': `Bearer ${token}`
                }
            });
            // SERVER_IMPL: /dashboard should return
            // {
            //   totalBalance: number, miningRewards: number, marketValue: number, blockHeight: number,
            //   balanceHistory: [{date: number, balance: number}], recentActivity: [{type, title, timestamp, amount}]
            // }
            if (response.ok) {
                const data = await response.json();
                this.updateDashboardStats(data);
                this.updateBalanceChart(data.balanceHistory || []);
                this.updateRecentActivity(data.recentActivity || []);
            } else if (this.useDemoFallback()) {
                // No-op; demo applied elsewhere if needed
            }
        } catch (error) {
            if (!this.useDemoFallback()) {
                console.error('Error loading dashboard data:', error);
            }
        }
    }

    async loadWalletData() {
        await this.loadUserData();
    }

    async loadMiningData() {
        // This function now simply triggers the self-contained, debounced stats updater.
        await this.updateMiningStats();
    }

    async loadMarketplaceData() {
        await this.loadP2POrders();
    }

    async loadTransactionData() {
        try {
            const token = await this.currentUser.getIdToken();
            const response = await fetch(`${this.apiBase}/transactions`, {
                headers: { 'Authorization': `Bearer ${token}` }
            });
            if (response.ok) {
                const transactions = await response.json();
                this.updateTransactionsList(transactions);
            } else if (this.useDemoFallback()) {
                this.updateTransactionsList([
                    { type: 'purchase', amount: 250, hash: 'DEMOHASH001', timestamp: Date.now() - 7200000 },
                    { type: 'receive', amount: 50, hash: 'DEMOHASH002', timestamp: Date.now() - 10800000 }
                ]);
            }
        } catch (error) {
            if (!this.useDemoFallback()) {
                console.error('Error loading transaction data:', error);
            }
        }
    }

    async loadP2POrders() {
        try {
            const response = await fetch(`${this.apiBase}/market/orders`);
            // SERVER_IMPL: /market/orders returns [{ id, amount, price, seller }]
            if (response.ok) {
                const orders = await response.json();
                this.updateOrdersList(orders);
            } else if (this.useDemoFallback()) {
                this.updateOrdersList([
                    { id: 'demo1', amount: 100, price: 0.12, seller: 'QUSERDEVADDRESS...' },
                    { id: 'demo2', amount: 50, price: 0.15, seller: 'QUSERDEVADDRESS...' }
                ]);
            }
        } catch (error) {
            if (this.useDemoFallback()) {
                this.updateOrdersList([
                    { id: 'demo1', amount: 100, price: 0.12, seller: 'QUSERDEVADDRESS...' }
                ]);
            } else {
                console.error('Error loading P2P orders:', error);
            }
        }
    }

    async loadChainData(isInitial = false) {
        if (isInitial) {
            this.qcLastBlockDoc = null;
            this.qcLastTxDoc = null;
        }

        try {
            const [statsRes, blocksRes, txRes] = await Promise.all([
                fetch(`${this.apiBase}/chain/stats`),
                fetch(`${this.apiBase}/chain/blocks?limit=10`),
                fetch(`${this.apiBase}/chain/transactions?limit=10`)
            ]);

            if (statsRes.ok) {
                const stats = await statsRes.json();
                document.getElementById('qcBlockHeight').textContent = stats.height || 0;
                document.getElementById('qcTotalTx').textContent = stats.totalTx || 0;
                document.getElementById('qcSupply').textContent = `${(stats.supply || 0).toFixed(4)} Q`;
            }

            if (blocksRes.ok) {
                const blocks = await blocksRes.json();
                this.updateBlocksList(blocks, isInitial);
            }

            if (txRes.ok) {
                const txs = await txRes.json();
                this.updateChainTxList(txs, isInitial);
            }
        } catch (error) {
            console.error('Error loading chain data:', error);
        }
    }

    updateDashboardStats(data) {
        document.getElementById('totalBalance').textContent = `${data.totalBalance || 0} PQB`;
        document.getElementById('miningRewards').textContent = `${data.miningRewards || 0} PQB`;
        document.getElementById('marketValue').textContent = `$${data.marketValue || 0}`;
        document.getElementById('blockHeight').textContent = data.blockHeight || 0;
    }

    updateBalanceChart(data) {
        const ctx = document.getElementById('balanceChart');
        if (!ctx) return;

        // Destroy existing chart if it exists
        if (this.balanceChart) {
            this.balanceChart.destroy();
        }

        const labels = data.map(item => new Date(item.date).toLocaleDateString());
        const values = data.map(item => item.balance);

        this.balanceChart = new Chart(ctx, {
            type: 'line',
            data: {
                labels: labels,
                datasets: [{
                    label: 'Q-Coin Balance',
                    data: values,
                    borderColor: '#6366f1',
                    backgroundColor: 'rgba(99, 102, 241, 0.1)',
                    tension: 0.4,
                    fill: true
                }]
            },
            options: {
                responsive: true,
                plugins: {
                    legend: {
                        labels: {
                            color: '#f1f5f9'
                        }
                    }
                },
                scales: {
                    y: {
                        ticks: { color: '#f1f5f9' },
                        grid: { color: '#475569' }
                    },
                    x: {
                        ticks: { color: '#f1f5f9' },
                        grid: { color: '#475569' }
                    }
                }
            }
        });
    }

    updateRecentActivity(activities) {
        const activityList = document.getElementById('recentActivity');
        if (!activityList) return;

        activityList.innerHTML = activities.map(activity => `
            <div class="activity-item">
                <div class="activity-icon">${this.getActivityIcon(activity.type)}</div>
                <div class="activity-info">
                    <div class="activity-title">${activity.title}</div>
                    <div class="activity-time">${this.formatDate(activity.timestamp)}</div>
                </div>
                <div class="activity-amount ${activity.amount > 0 ? 'positive' : 'negative'}">
                    ${activity.amount > 0 ? '+' : ''}${activity.amount} PQB
                </div>
            </div>
        `).join('');
    }

    updateWalletDisplay() {
        const addressList = document.getElementById('addressList');
        const fromAddressSelects = document.querySelectorAll('#fromAddress, #sellFromAddress');
        const miningAddressSelect = document.getElementById('miningAddress');
        
        if (addressList) {
            addressList.innerHTML = this.wallets.map((wallet, index) => {
                const label = this.getWalletLabel(wallet.address);
                const isQatoshi = label === 'QATOSHI';
                return `
                <div class="address-item">
                    <div class="address-info">
                        <div class="address-label">${label}</div>
                        <div class="address-hash">${wallet.address}</div>
                    </div>
                    <div class="address-balance">${wallet.balance || 0} PQB</div>
                    <button class="copy-btn" onclick="app.copyToClipboard('${wallet.address}')" ${isQatoshi ? 'disabled' : ''}>Copy</button>
                </div>
            `}).join('');
        }

        // Update select options
        fromAddressSelects.forEach(select => {
            select.innerHTML = this.wallets.map((wallet, index) => {
                const label = this.getWalletLabel(wallet.address);
                if (label === 'QATOSHI') return '';
                return `<option value="${wallet.address}">${label} (${wallet.balance || 0} PQB)</option>`;
            }).join('');
        });

        if (miningAddressSelect) {
            miningAddressSelect.innerHTML = this.wallets.map((wallet, index) => {
                const label = this.getWalletLabel(wallet.address);
                if (label === 'QATOSHI') return '';
                return `<option value="${wallet.address}">${label} (${wallet.balance || 0} PQB)</option>`;
            }).join('');
        }
    }

    async updateMiningStats(data = {}) {
        if (data.hashRate != null) {
            const el = document.getElementById('hashRate');
            if (el) el.textContent = `${data.hashRate} H/s`;
        }
        if (data.sharesSubmitted != null) {
            const el = document.getElementById('sharesSubmitted');
            if (el) el.textContent = data.sharesSubmitted;
        }

        if (this.currentTab !== 'mining') return;
        try {
            const response = await fetch(`${this.apiBase}/mining/stats`);
            if (!response.ok) return;

            const stats = await response.json();
            
            const poolDifficultyEl = document.getElementById('poolDifficulty');
            if(poolDifficultyEl) poolDifficultyEl.textContent = stats.difficulty?.toFixed(4) || 'N/A';
            
            const activeMinersEl = document.getElementById('activeMiners');
            if(activeMinersEl) activeMinersEl.textContent = stats.activeMiners || 0;

            const poolBalanceEl = document.getElementById('poolBalance');
            if(poolBalanceEl) poolBalanceEl.textContent = `${(stats.poolBalance || 0).toFixed(4)} Q`;

            const nextPayoutEl = document.getElementById('nextPayout');
            if (nextPayoutEl && stats.nextPayout) {
                const update = () => {
                    const remaining = stats.nextPayout - Math.floor(Date.now() / 1000);
                    if (remaining > 0) {
                        const minutes = Math.floor(remaining / 60);
                        const seconds = remaining % 60;
                        nextPayoutEl.textContent = `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
                    } else {
                        nextPayoutEl.textContent = 'Processing...';
                    }
                };
                if (this.payoutInterval) clearInterval(this.payoutInterval);
                this.payoutInterval = setInterval(update, 1000);
                update();
            }
        } catch (error) {
            console.warn('Failed to update mining stats', error);
        }
    }
    
    updateMiningStatus(isMining, data = {}) {
        const startBtn = document.getElementById('startMiningBtn');
        const stopBtn = document.getElementById('stopMiningBtn');
        const status = document.getElementById('miningStatus');
        
        if (!startBtn || !stopBtn || !status) return;

        const statusIndicator = status.querySelector('.status-indicator');
        const statusText = status.querySelector('span:last-child');

        if (isMining) {
            startBtn.style.display = 'none';
            stopBtn.style.display = 'inline-block';
            if (statusText) statusText.textContent = `Mining (target ~${this.targetBlockTimeSec}s)`;
            if (statusIndicator) {
                statusIndicator.classList.remove('offline');
                statusIndicator.classList.add('online');
            }
        } else {
            startBtn.style.display = 'inline-block';
            stopBtn.style.display = 'none';
            if (statusText) statusText.textContent = 'Offline';
            if (statusIndicator) {
                statusIndicator.classList.remove('online');
                statusIndicator.classList.add('offline');
            }
        }
    }

    getActivityIcon(type) {
        const icons = {
            mining: '⛏️',
            send: '📤',
            receive: '📥',
            purchase: '🛒'
        };
        return icons[type] || '💰';
    }

    getTransactionIcon(type) {
        const icons = {
            mining: '⛏️',
            send: '📤',
            receive: '📥',
            purchase: '🛒'
        };
        return icons[type] || '💰';
    }

    formatDate(timestamp) {
        return new Date(timestamp).toLocaleString();
    }

    formatDuration(seconds) {
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor((seconds % 3600) / 60);
        const secs = seconds % 60;
        return `${hours.toString().padStart(2, '0')}:${minutes.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
    }

    // UI helpers
    showLoading(show) {
        try {
            const overlay = document.getElementById('loadingOverlay');
            if (!overlay) return;
            if (show) {
                overlay.classList.add('active');
            } else {
                overlay.classList.remove('active');
            }
        } catch {}
    }

    showNotification(message, type = 'info') {
        try {
            // Minimal non-blocking toast; fallback to alert
            let container = document.getElementById('toastContainer');
            if (!container) {
                container = document.createElement('div');
                container.id = 'toastContainer';
                container.style.position = 'fixed';
                container.style.right = '16px';
                container.style.top = '16px';
                container.style.zIndex = '9999';
                container.style.display = 'flex';
                container.style.flexDirection = 'column';
                container.style.gap = '8px';
                document.body.appendChild(container);
            }
            const toast = document.createElement('div');
            toast.textContent = message;
            toast.style.padding = '10px 12px';
            toast.style.borderRadius = '8px';
            toast.style.fontSize = '14px';
            toast.style.color = '#fff';
            toast.style.boxShadow = '0 2px 8px rgba(0,0,0,0.35)';
            toast.style.background = type === 'success' ? '#16a34a' : type === 'error' ? '#dc2626' : type === 'warning' ? '#ca8a04' : '#334155';
            container.appendChild(toast);
            setTimeout(() => {
                try { container.removeChild(toast); } catch {}
            }, 3000);
        } catch {
            // Last resort
            try { alert(message); } catch {}
        }
    }
}

// Initialize app when DOM is loaded
document.addEventListener('DOMContentLoaded', () => {
    window.app = new QCoinApp();
});

// Global functions for onclick handlers
function closeModal(modalId) {
    document.getElementById(modalId).classList.remove('active');
}

function openModal(modalId) {
    document.getElementById(modalId).classList.add('active');
}

// --- UI Rendering Functions for QuantaChain Explorer ---

function updateBlocksList(blocks, isInitial) {
    const container = document.getElementById('qcBlocksList');
    if (!container) return;
    const content = blocks.map(b => `
        <div class="qc-item">
            <div class="qc-item-header">
                <span>Block #${b.height}</span>
                <span class="qc-hash" title="${b.hash}">${b.hash.substring(0, 16)}...</span>
            </div>
            <div class="qc-item-body">
                <span>Reward: ${b.reward || 0} PQB</span>
                <span>TXs: ${b.txCount || 0}</span>
                <span>${new Date(b.timestamp).toLocaleTimeString()}</span>
            </div>
        </div>
    `).join('');

    if (isInitial) {
        container.innerHTML = content;
    } else {
        container.insertAdjacentHTML('beforeend', content);
    }
}

function updateChainTxList(txs, isInitial) {
    const container = document.getElementById('qcTxList');
    if (!container) return;
    const content = txs.map(tx => {
        const amount = tx.amount || (tx.outputs && tx.outputs.length > 0 ? tx.outputs[0].amount : 0);
        return `
        <div class="qc-item">
            <div class="qc-item-header">
                <span>${(tx.type || 'TX').toUpperCase()}</span>
                <span class="qc-hash" title="${tx.hash}">${tx.hash.substring(0, 16)}...</span>
            </div>
            <div class="qc-item-body">
                <span>Amount: ${amount} PQB</span>
                <span>${new Date(tx.timestamp).toLocaleTimeString()}</span>
            </div>
        </div>
    `
    }).join('');

    if (isInitial) {
        container.innerHTML = content;
    } else {
        container.insertAdjacentHTML('beforeend', content);
    }
}