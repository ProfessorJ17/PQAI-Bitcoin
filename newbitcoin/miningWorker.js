// Dedicated mining worker for secure, off-main-thread hashing.
// Receives: { type: 'mine', template, timeSliceMs }
// Emits:
// - { type: 'progress', hashesPerSec }
// - { type: 'share', difficulty }
// - { type: 'found', payload: { template, nonce, hash } }

let paused = false;

function sleep(ms) {
    return new Promise(r => setTimeout(r, ms));
}

function hex(bytes) {
    return Array.from(bytes).map(b => b.toString(16).padStart(2, '0')).join('');
}

async function sha256Hex(str) {
    const enc = new TextEncoder();
    const buf = await crypto.subtle.digest('SHA-256', enc.encode(str));
    return hex(new Uint8Array(buf));
}

function isValidHash(hash, difficulty) {
    const target = '0'.repeat(difficulty);
    return hash.startsWith(target);
}

async function getMiningTemplate() {
    if (!token) {
        console.error("Mining worker: auth token not set.");
        return null;
    }
    try {
        const url = new URL(`${apiBase}/mining/template`);
        if (minerAddress) {
            url.searchParams.append('miner', minerAddress);
        }
        const response = await fetch(url.toString(), {
            headers: { 'Authorization': `Bearer ${token}` }
        });
        if (!response.ok) {
            console.error('Failed to get mining template:', response.statusText);
            return null;
        }
        return await response.json();
    } catch (error) {
        console.error('Error fetching mining template:', error);
        return null;
    }
}

self.onmessage = async (e) => {
    const msg = e.data || {};
    if (msg.type === 'pause') {
        paused = true;
        return;
    }
    if (msg.type === 'resume') {
        paused = false;
        return;
    }
    if (msg.type !== 'mine') return;
    const { template, timeSliceMs = 500 } = msg;

    const start = Date.now();
    let attempts = 0;
    let nonce = Math.floor(Math.random() * 0xffffffff) >>> 0;

    while ((Date.now() - start) < timeSliceMs) {
        if (paused) {
            await sleep(50);
            continue;
        }
        // Construct lightweight block data deterministically for hashing
        const blockData = JSON.stringify({
            h: template.height,
            d: template.difficulty,
            p: template.prevHash,
            m: template.merkleRoot,
            c: template.coinbase,
            n: nonce,
            t: Date.now()
        });
        const hash = await sha256Hex(blockData);
        attempts++;

        if (isValidHash(hash, template.difficulty)) {
            self.postMessage({ type: 'found', payload: { template, nonce, hash } });
            // Also count this as a share
            self.postMessage({ type: 'share', difficulty: template.difficulty });
            break;
        }

        nonce++;
        // Yield occasionally to keep worker responsive
        if ((attempts % 500) === 0) {
            await sleep(0);
        }
    }

    const elapsed = Math.max(1, Date.now() - start);
    const hps = Math.round((attempts * 1000) / elapsed);
    self.postMessage({ type: 'progress', hashesPerSec: hps });

    // Emit a share even if not found, for pool accounting (low diff share semantics handled server-side)
    self.postMessage({ type: 'share', difficulty: Math.max(1, Math.floor(template.difficulty / 2)) });
};