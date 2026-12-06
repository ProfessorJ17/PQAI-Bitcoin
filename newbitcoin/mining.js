// PQ-Bitcoin PoP (Proof of Participation) miner — browser edition.
// A "share" = SHA3-256(canonical({c:CHAIN_ID, e:epoch, m:miner, n:nonce}))
// below the epoch target. Submit to /mining/share; at epoch close the
// 1 PQB pot splits EQUALLY among unique miners who showed up that window.
// No race, no winner-take-all — a valid share IS the participation proof.

class MiningManager {
    constructor(app) {
        this.app = app;
        this.isMining = false;
        this.hashRate = 0;
        this.shares = 0;
        this.startTime = null;
        this.minerAddress = null;
        this.worker = null;
        this.workerMining = this.app.workerMining;
        this.targetBlockTimeSec = this.app.targetBlockTimeSec;
        this.poolMode = this.app.poolMode;

        // cached epoch state
        this.epoch = null;
        this.targetBits = null;
        this.target = BigInt(0);
        this.lastEpochFetch = 0;
        this._stop = false;

        this.setupEventListeners();
    }

    applySettings({ targetBlockTimeSec, poolMode, workerMining }) {
        this.targetBlockTimeSec = targetBlockTimeSec ?? this.targetBlockTimeSec;
        this.poolMode = poolMode ?? this.poolMode;
        this.workerMining = workerMining ?? this.workerMining;
    }

    setupEventListeners() {
        document.getElementById('startMiningBtn')?.addEventListener('click', () => this.startMining());
        document.getElementById('stopMiningBtn')?.addEventListener('click', () => this.stopMining());
        document.addEventListener('visibilitychange', () => {
            // PoP shares are cheap; keep grinding but throttle when hidden
        });
    }

    async _epochState() {
        // refresh every epoch boundary (~3s); /epochs/current is public
        const now = Date.now();
        if (this.epoch !== null && now - this.lastEpochFetch < 2500) {
            return true;
        }
        try {
            const r = await fetch(`${this.app.pqbitBase}/epochs/current`);
            const d = await r.json();
            if (!d.ok) return false;
            this.epoch = d.epoch;
            this.targetBits = d.target_bits;
            this.target = 1n << BigInt(256 - this.targetBits);
            this.lastEpochFetch = now;
            return true;
        } catch (e) {
            return false;
        }
    }

    // grind nonces for ~sliceMs, submit every valid share found
    async _mineSlice(miner, sliceMs) {
        if (!await this._epochState()) return;
        const e = this.epoch, m = miner, bits = this.targetBits;
        const t0 = Date.now();
        let n = Math.floor(Math.random() * 1e9);
        let hashes = 0;
        while (Date.now() - t0 < sliceMs && this.isMining) {
            // recompute epoch each outer pass — it rolls every ~3s
            if (hashes % 2000 === 0 && !await this._epochState()) break;
            const pre = PQCrypto.canonical({ c: PQCrypto.CHAIN_ID_GET(), e: this.epoch, m, n });
            const h = BigInt('0x' + PQCrypto.sha3_256_hex(pre));
            hashes++;
            if (h < this.target) {
                const ok = await this._submitShare(m, n);
                if (ok) {
                    this.shares++;
                    this.app.updateMiningStats({ sharesSubmitted: this.shares });
                }
                n = Math.floor(Math.random() * 1e9);
            } else {
                n++;
            }
        }
        this.hashRate = Math.round(hashes / Math.max(0.001, (Date.now() - t0) / 1000));
        this.app.updateMiningStats({ hashRate: this.hashRate });
    }

    async _submitShare(miner, nonce) {
        try {
            const r = await fetch(`${this.app.pqbitBase}/mining/share`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ miner, nonce })
            });
            const d = await r.json();
            return !!(d && d.ok);
        } catch { return false; }
    }

    async startMining() {
        if (this.isMining) return;
        if (!this.app.currentUser) {
            this.app.showNotification('Please log in to start mining', 'error');
            return;
        }
        const sel = document.getElementById('miningAddress');
        if (!sel || !sel.value) {
            this.app.showNotification('Please select a payout address.', 'error');
            return;
        }
        if (!PQCrypto.isAddress(sel.value)) {
            this.app.showNotification('Invalid PQB payout address', 'error');
            return;
        }
        this.minerAddress = sel.value;
        this.isMining = true;
        this._stop = false;
        this.startTime = Date.now();
        this.shares = 0;
        this.app.updateMiningStatus(true, { startTime: this.startTime });
        this.app.showNotification('PoP mining started — every 3s epoch splits the pot among present miners.', 'success');
        this._loop();
    }

    async stopMining() {
        this.isMining = false;
        this._stop = true;
        this.hashRate = 0;
        this.app.updateMiningStatus(false);
        this.app.showNotification('Mining stopped', 'info');
    }

    async _loop() {
        // ~200ms slices keep the UI responsive; SHA3 in JS is the bottleneck
        while (this.isMining && !this._stop) {
            try {
                await this._mineSlice(this.minerAddress, 200);
            } catch (e) {
                console.error('mining error', e);
                await new Promise(r => setTimeout(r, 500));
            }
            await new Promise(r => setTimeout(r, 30));
        }
    }

    updateMiningUI() { /* handled by app.updateMiningStatus */ }
    formatDuration(seconds) {
        const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
        return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
    }
    async getMiningStats() {
        try {
            const r = await fetch(`${this.app.pqbitBase}/mining/stats`);
            return r.ok ? await r.json() : null;
        } catch { return null; }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    setTimeout(() => {
        if (window.app) window.app.miningManager = new MiningManager(window.app);
    }, 100);
});
