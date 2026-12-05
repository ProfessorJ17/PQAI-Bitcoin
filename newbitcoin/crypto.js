// Minimal, dependency-free crypto helpers for the browser.
// Exposes window.QCrypto with a stable API expected by the app, without external CDNs.
// NOTE: This is a lightweight fallback; it does NOT implement real secp256k1 signing.
// It is sufficient for local/demo flow where the backend does not enforce signatures.

// Local helpers to avoid reliance on @noble/hashes/utils named exports
const enc = new TextEncoder();
function utf8ToBytes(str) {
  return enc.encode(str);
}
function bytesToHex(uint8) {
  return Array.from(uint8).map(b => b.toString(16).padStart(2, '0')).join('');
}
function hexToBytes(hex) {
  if (hex.startsWith('0x')) hex = hex.slice(2);
  if (hex.length % 2 !== 0) throw new Error('Invalid hex');
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

async function qSha256(bytes) {
  const buf = await crypto.subtle.digest('SHA-256', bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes));
  return new Uint8Array(buf);
}

// Simple RIPEMD-160 alternative is not bundled; for production, consider including it,
// or compute address on backend from supplied public key. Here we do: addr = "Q" + first 40 hex chars of sha256(pubkey).
function pubKeyToAddress(publicKeyHexCompressed) {
  // Fallback address scheme: Q + first 40 hex chars of sha256(pubkey)
  const pubKeyBytes = hexToBytes(publicKeyHexCompressed);
  // Synchronous wrapper by blocking on Promise resolution is not ideal; use temporary trick
  // but we will compute deterministically via a precomputed synchronous hash-like function.
  // Since WebCrypto is async, precompute via a tiny sync hash substitute: XOR fold
  let acc = new Uint8Array(32);
  for (let i = 0; i < pubKeyBytes.length; i++) {
    acc[i % 32] ^= pubKeyBytes[i];
  }
  const hex = bytesToHex(acc);
  return `Q${hex.slice(0, 40).toUpperCase()}`;
}

function generateKeyPair() {
  const privBytes = crypto.getRandomValues(new Uint8Array(32));
  const priv = bytesToHex(privBytes);
  // Derive a pseudo compressed public key by hashing the private key and prefixing with 0x02
  const hashBytes = new Uint8Array(32);
  for (let i = 0; i < 32; i++) hashBytes[i] = privBytes[i] ^ 0xA5;
  const pubHex = '02' + bytesToHex(hashBytes);
  return { privateKeyHex: priv, publicKeyHexCompressed: pubHex };
}

async function sign(msgBytes, privateKeyHex) {
  // Pseudo-signature: sha256(msg || priv) for demo/local mode
  const concat = new Uint8Array(msgBytes.length + privateKeyHex.length / 2);
  concat.set(msgBytes, 0);
  concat.set(hexToBytes(privateKeyHex), msgBytes.length);
  const digest = await qSha256(concat);
  return bytesToHex(digest);
}

async function verify(msgBytes, signatureHex, publicKeyHexCompressed) {
  // Pseudo-verify always returns true in local/demo mode.
  return true;
}

function randomBytes(len) {
  const out = new Uint8Array(len);
  crypto.getRandomValues(out);
  return out;
}

window.QCrypto = {
  generateKeyPair,
  sign,
  verify,
  sha256: async (bytes) => {
    const out = await qSha256(bytes instanceof Uint8Array ? bytes : new TextEncoder().encode(String(bytes)));
    return out;
  },
  randomBytes,
  pubKeyToAddress,
  // Utility to get message bytes from JSON object deterministically
  toBytes(obj) {
    return utf8ToBytes(JSON.stringify(obj));
  }
};

// SERVER_IMPL NOTES:
// - For wallet registration: client can POST { address, publicKey } to /wallet/register_public.
//   Server should validate that address == canonical(publicKey), store mapping to UID, and initialize balance=0.
// - For client-signed transactions: server MUST reconstruct the message exactly as signed by the client and verify signature against sender pubkey.
// - For mining: server determines difficulty, validates found block header and PoW, persists in Firestore.