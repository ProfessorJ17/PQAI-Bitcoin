class MarketplaceManager {
    constructor(app) {
        this.app = app;
        this.setupEventListeners();
    }

    setupEventListeners() {
        // Treasury purchase
        document.getElementById('buyFromTreasuryBtn').addEventListener('click', () => {
            this.buyFromTreasury();
        });

        // Create sell order
        document.getElementById('createOrderForm').addEventListener('submit', (e) => {
            e.preventDefault();
            this.createSellOrder();
        });

        // Update order summary when values change
        document.getElementById('sellAmount').addEventListener('input', () => {
            this.updateOrderSummary();
        });
        
        document.getElementById('sellPrice').addEventListener('input', () => {
            this.updateOrderSummary();
        });
    }

    async buyFromTreasury() {
        const amount = parseFloat(document.getElementById('treasuryAmount').value);

        if (!amount || amount <= 0) {
            this.app.showNotification('Please enter a valid amount', 'error');
            return;
        }

        // PQB price comes from the chain's admin-set oracle, not a hardcode
        const pricePerCoin = (this.app.caps && this.app.caps.pqb_usd_price) || 0.10;
        const totalCost = amount * pricePerCoin;

        if (!this.app.currentUser) {
            this.app.showNotification('Please log in to make purchases', 'error');
            return;
        }

        this.app.showLoading(true);

        try {
            const token = await this.app.currentUser.getIdToken();

            // Real Stripe checkout -> PQB credited on webhook
            const response = await fetch(`${this.app.pqbitBase}/pqb/checkout`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${token}`,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ usd: totalCost })
            });

            if (response.ok) {
                const data = await response.json();
                if (data.paid_by === 'credit') {
                    this.app.showNotification(`Purchased ${data.pqb} PQB with RHD credit!`, 'success');
                    await this.app.loadWalletData();
                    this.app.showLoading(false);
                    return;
                }
                if (data.checkoutUrl && /^https:\/\//.test(data.checkoutUrl)) {
                    window.location.href = data.checkoutUrl;
                    return;
                }
                throw new Error(data.error || 'Checkout failed');
            } else {
                const error = await response.json();
                throw new Error(error.error || error.message || 'Failed to create checkout session');
            }
        } catch (error) {
            console.error('Error buying from treasury:', error);
            this.app.showNotification(`Error: ${error.message}`, 'error');
        }

        this.app.showLoading(false);
    }

    async createSellOrder() {
        const amount = parseFloat(document.getElementById('sellAmount').value);
        const price = parseFloat(document.getElementById('sellPrice').value);
        const fromAddress = document.getElementById('sellFromAddress').value;

        if (!amount || !price || !fromAddress) {
            this.app.showNotification('All fields are required', 'error');
            return;
        }

        if (amount <= 0 || price <= 0) {
            this.app.showNotification('Amount and price must be greater than 0', 'error');
            return;
        }

        // Check if user has enough balance
        const wallet = this.app.wallets.find(w => w.address === fromAddress);
        if (!wallet || wallet.balance < amount) {
            this.app.showNotification('Insufficient balance', 'error');
            return;
        }

        this.app.showLoading(true);

        try {
            const token = await this.app.currentUser.getIdToken();
            
            const response = await fetch(`${this.app.apiBase}/market/create-order`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${token}`,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    amount: amount,
                    price: price,
                    fromAddress: fromAddress
                })
            });

            if (response.ok) {
                const result = await response.json();
                this.app.showNotification('Sell order created successfully!', 'success');
                
                // Clear form
                document.getElementById('createOrderForm').reset();
                this.updateOrderSummary();
                
                // Reload marketplace and wallet data
                await this.app.loadMarketplaceData();
                await this.app.loadWalletData();
            } else {
                const error = await response.json();
                throw new Error(error.message || 'Failed to create sell order');
            }
        } catch (error) {
            console.error('Error creating sell order:', error);
            this.app.showNotification(`Error: ${error.message}`, 'error');
        }

        this.app.showLoading(false);
    }

    async buyFromOrder(orderId) {
        if (!this.app.currentUser) {
            this.app.showNotification('Please log in to make purchases', 'error');
            return;
        }

        this.app.showLoading(true);

        try {
            const token = await this.app.currentUser.getIdToken();
            
            // Create Stripe checkout session for P2P purchase
            const response = await fetch(`${this.app.apiBase}/market/p2p/create-checkout`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${token}`,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    orderId: orderId
                })
            });

            if (response.ok) {
                const { sessionId } = await response.json();
                
                // Redirect to Stripe checkout
                const stripe = this.app.stripe;
                const result = await stripe.redirectToCheckout({
                    sessionId: sessionId
                });

                if (result.error) {
                    throw new Error(result.error.message);
                }
            } else {
                const error = await response.json();
                throw new Error(error.message || 'Failed to create checkout session');
            }
        } catch (error) {
            console.error('Error buying from order:', error);
            this.app.showNotification(`Error: ${error.message}`, 'error');
        }

        this.app.showLoading(false);
    }

    updateOrderSummary() {
        const amount = parseFloat(document.getElementById('sellAmount').value) || 0;
        const price = parseFloat(document.getElementById('sellPrice').value) || 0;
        
        const totalRevenue = amount * price;
        const stripeFeePct = 0.029; // 2.9%
        const stripeFeeFixed = 0.30; // $0.30
        const stripeFee = (totalRevenue * stripeFeePct) + stripeFeeFixed;
        const platformFeePct = 0.10; // 10%
        const platformFee = totalRevenue * platformFeePct;
        const totalFees = stripeFee + platformFee;
        const youReceive = Math.max(0, totalRevenue - totalFees);

        document.getElementById('totalRevenue').textContent = `$${totalRevenue.toFixed(2)}`;
        document.getElementById('platformFee').textContent = `$${platformFee.toFixed(2)}`;
        document.getElementById('youReceive').textContent = `$${youReceive.toFixed(2)}`;
    }

    // Get current market price for Q-Coin
    async getMarketPrice() {
        try {
            const response = await fetch(`${this.app.apiBase}/market/price`);
            
            if (response.ok) {
                const data = await response.json();
                return data.price;
            }
            return 0.10; // Default price
        } catch (error) {
            console.error('Error getting market price:', error);
            return 0.10; // Default price
        }
    }

    // Get market statistics
    async getMarketStats() {
        try {
            const response = await fetch(`${this.app.apiBase}/market/stats`);
            
            if (response.ok) {
                return await response.json();
            }
            return null;
        } catch (error) {
            console.error('Error getting market stats:', error);
            return null;
        }
    }

    // Cancel a sell order
    async cancelOrder(orderId) {
        if (!this.app.currentUser) return;

        this.app.showLoading(true);

        try {
            const token = await this.app.currentUser.getIdToken();
            
            const response = await fetch(`${this.app.apiBase}/market/cancel-order`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${token}`,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ orderId })
            });

            if (response.ok) {
                this.app.showNotification('Order cancelled successfully', 'success');
                await this.app.loadMarketplaceData();
                await this.app.loadWalletData();
            } else {
                const error = await response.json();
                throw new Error(error.message || 'Failed to cancel order');
            }
        } catch (error) {
            console.error('Error cancelling order:', error);
            this.app.showNotification(`Error: ${error.message}`, 'error');
        }

        this.app.showLoading(false);
    }

    // Format currency for display
    formatCurrency(amount) {
        return new Intl.NumberFormat('en-US', {
            style: 'currency',
            currency: 'USD'
        }).format(amount);
    }

    // Calculate fees for a transaction
    calculateFees(amount, includeStripe = true) {
        const fees = {};
        
        if (includeStripe) {
            fees.stripe = (amount * 0.029) + 0.30;
        }
        
        fees.platform = amount * 0.10;
        fees.total = (fees.stripe || 0) + fees.platform;
        
        return fees;
    }
}

// Initialize marketplace manager when app is ready
document.addEventListener('DOMContentLoaded', () => {
    setTimeout(() => {
        if (window.app) {
            window.app.marketplaceManager = new MarketplaceManager(window.app);
        }
    }, 100);
});

