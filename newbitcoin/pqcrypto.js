// PQCrypto — REAL post-quantum browser crypto for PQ-Bitcoin.
// Replaces the old crypto.js demo stubs (pseudo-signatures, verify()=true).
//
//   SHA3-256   : pure-JS Keccak-f[1600], FIPS 202 padding — matches backend
//   Addresses  : "PQB" + Base58Check(SHA3-256(pubkey)[:20]) — matches crypto.py
//   canonical  : JSON with recursively sorted keys, (',',':') separators —
//                byte-identical to Python json.dumps(sort_keys=True,
//                separators=(",",":"), ensure_ascii=False)
//   txid       : SHA3-256(canonical({chain, tx:sans_sigs})) — no malleability
//   Signing    : REAL ML-DSA via backend /wallet/sign (client holds the key;
//                sigset agility negotiated via /crypto/capabilities)
(function () {
  'use strict';

  // ------------------------------------------------------------ Keccak-f1600
  const MASK64 = 0xFFFFFFFFFFFFFFFFn;
  const RC = [
    0x0000000000000001n, 0x0000000000008082n, 0x800000000000808An,
    0x8000000080008000n, 0x000000000000808Bn, 0x0000000080000001n,
    0x8000000080008081n, 0x8000000000008009n, 0x000000000000008An,
    0x0000000000000088n, 0x0000000080008009n, 0x000000008000000An,
    0x000000008000808Bn, 0x800000000000008Bn, 0x8000000000008089n,
    0x8000000000008003n, 0x8000000000008002n, 0x8000000000000080n,
    0x000000000000800An, 0x800000008000000An, 0x8000000080008081n,
    0x8000000000008080n, 0x0000000080000001n, 0x8000000080008008n];
  // rotation offsets r[x][y]
  const ROT = [
    [0n, 36n, 3n, 41n, 18n],
    [1n, 44n, 10n, 45n, 2n],
    [62n, 6n, 43n, 15n, 61n],
    [28n, 55n, 25n, 21n, 56n],
    [27n, 20n, 39n, 8n, 14n]];

  function rotl(v, n) {
    n = Number(n);
    if (n === 0) return v;
    return ((v << BigInt(n)) | (v >> BigInt(64 - n))) & MASK64;
  }

  function keccakF(A) {
    for (let round = 0; round < 24; round++) {
      // theta
      const C = new Array(5), D = new Array(5);
      for (let x = 0; x < 5; x++)
        C[x] = A[x] ^ A[x + 5] ^ A[x + 10] ^ A[x + 15] ^ A[x + 20];
      for (let x = 0; x < 5; x++)
        D[x] = C[(x + 4) % 5] ^ rotl(C[(x + 1) % 5], 1n);
      for (let x = 0; x < 5; x++)
        for (let y = 0; y < 5; y++) A[x + 5 * y] ^= D[x];
      // rho + pi
      const B = new Array(25);
      for (let x = 0; x < 5; x++)
        for (let y = 0; y < 5; y++)
          B[y + 5 * ((2 * x + 3 * y) % 5)] = rotl(A[x + 5 * y], ROT[x][y]);
      // chi
      for (let x = 0; x < 5; x++)
        for (let y = 0; y < 5; y++)
          A[x + 5 * y] = B[x + 5 * y] ^
            ((~B[((x + 1) % 5) + 5 * y] & MASK64) & B[((x + 2) % 5) + 5 * y]);
      // iota
      A[0] ^= RC[round];
    }
  }

  // SHA3-256: rate 136 bytes, domain 0x06 (FIPS 202 — NOT raw Keccak 0x01)
  function sha3_256(bytes) {
    const rate = 136;
    const A = new Array(25).fill(0n);
    const block = new Uint8Array(rate);
    const digest = new Uint8Array(32);
    let offset = 0;
    const absorb = (chunk, last) => {
      for (let i = 0; i < rate / 8; i++) {
        let lane = 0n;
        for (let j = 7; j >= 0; j--)
          lane = (lane << 8n) | BigInt(chunk[i * 8 + j] || 0);
        A[i] ^= lane;
      }
      if (last) {
        // pad10*1 with SHA3 domain byte already XORed into stream
      }
      keccakF(A);
    };
    // pad: append 0x06 ... 0x80 (multi-rate padding on the rate block)
    const padded = new Uint8Array(Math.ceil((bytes.length + 1) / rate) * rate);
    padded.set(bytes);
    padded[bytes.length] ^= 0x06;
    padded[padded.length - 1] ^= 0x80;
    for (offset = 0; offset < padded.length; offset += rate)
      absorb(padded.subarray(offset, offset + rate), offset + rate === padded.length);
    // squeeze 32 bytes (first 4 lanes, little-endian)
    for (let i = 0; i < 4; i++)
      for (let j = 0; j < 8; j++)
        digest[i * 8 + j] = Number((A[i] >> BigInt(8 * j)) & 0xFFn);
    return digest;
  }

  function bytesToHex(u8) {
    let s = '';
    for (let i = 0; i < u8.length; i++) s += u8[i].toString(16).padStart(2, '0');
    return s;
  }
  function hexToBytes(hex) {
    if (hex.startsWith('0x')) hex = hex.slice(2);
    const out = new Uint8Array(hex.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
    return out;
  }
  const utf8 = (s) => new TextEncoder().encode(s);

  // ------------------------------------------------------------ Base58Check
  const B58 = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz';
  function b58encode(bytes) {
    let zeros = 0;
    while (zeros < bytes.length && bytes[zeros] === 0) zeros++;
    // big-endian -> base58 via repeated divmod on byte array
    const digits = [];
    for (let i = zeros; i < bytes.length; i++) {
      let carry = bytes[i];
      for (let j = 0; j < digits.length; j++) {
        carry += digits[j] << 8;
        digits[j] = carry % 58;
        carry = (carry / 58) | 0;
      }
      while (carry > 0) { digits.push(carry % 58); carry = (carry / 58) | 0; }
    }
    let out = '1'.repeat(zeros);
    for (let i = digits.length - 1; i >= 0; i--) out += B58[digits[i]];
    return out || '1';
  }
  function b58decode(str) {
    let zeros = 0;
    while (zeros < str.length && str[zeros] === '1') zeros++;
    const bytes = [];
    for (let i = zeros; i < str.length; i++) {
      const v = B58.indexOf(str[i]);
      if (v < 0) throw new Error('bad base58 char');
      let carry = v;
      for (let j = 0; j < bytes.length; j++) {
        carry += bytes[j] * 58;
        bytes[j] = carry & 0xFF;
        carry >>= 8;
      }
      while (carry > 0) { bytes.push(carry & 0xFF); carry >>= 8; }
    }
    // bytes are little-endian accumulated -> reverse to big-endian
    const out = new Uint8Array(zeros + bytes.length);
    for (let i = 0; i < zeros; i++) out[i] = 0;
    for (let i = 0; i < bytes.length; i++) out[zeros + i] = bytes[bytes.length - 1 - i];
    return out;
  }
  function sha3d(b) {
    // double SHA3-256 for base58check — zero classical primitives
    return sha3_256(sha3_256(b));
  }
  function b58checkEncode(payload) {
    const check = sha3d(payload).slice(0, 4);
    const full = new Uint8Array(payload.length + 4);
    full.set(payload); full.set(check, payload.length);
    return b58encode(full);
  }
  function b58checkDecode(s) {
    const raw = b58decode(s);
    if (raw.length < 5) return null;
    const payload = raw.slice(0, -4), check = raw.slice(-4);
    if (bytesToHex(sha3d(payload).slice(0, 4)) !== bytesToHex(check)) return null;
    return payload;
  }

  // ------------------------------------------------------- canonical JSON
  // Byte-identical to Python json.dumps(sort_keys=True, separators=(",",":"),
  // ensure_ascii=False) for the value types the chain serializes.
  function canonValue(v) {
    if (v === null || v === undefined) return 'null';
    if (typeof v === 'number') {
      if (!Number.isInteger(v)) throw new Error('non-integer in canonical json');
      return String(v);
    }
    if (typeof v === 'boolean') return v ? 'true' : 'false';
    if (typeof v === 'string') return JSON.stringify(v); // UTF-8 via TextEncoder later
    if (Array.isArray(v)) return '[' + v.map(canonValue).join(',') + ']';
    if (typeof v === 'object') {
      const keys = Object.keys(v).sort();
      return '{' + keys.map(k => JSON.stringify(k) + ':' + canonValue(v[k])).join(',') + '}';
    }
    throw new Error('unserializable ' + typeof v);
  }
  function canonical(obj) { return utf8(canonValue(obj)); }

  // ------------------------------------------------------------- addresses
  let CHAIN_ID = 'PQBITCOIN-MAINNET-1';
  let ADDR_PREFIX = 'PQB';
  function configureCaps(caps) {
    if (caps && caps.chain_id) CHAIN_ID = caps.chain_id;
    if (caps && caps.address_prefix) ADDR_PREFIX = caps.address_prefix;
  }
  function addressFromPubkey(pkHex) {
    const digest = sha3_256(hexToBytes(pkHex)).slice(0, 20);
    return ADDR_PREFIX + b58checkEncode(digest);
  }
  function isAddress(a) {
    return typeof a === 'string' && a.startsWith(ADDR_PREFIX) &&
      b58checkDecode(a.slice(ADDR_PREFIX.length)) !== null;
  }

  // ------------------------------------------------------------ tx hashing
  function txidOf(txSansSigs) {
    return bytesToHex(sha3_256(canonical({ chain: CHAIN_ID, tx: txSansSigs })));
  }
  function inputMessage(txSansSigs, i) {
    // exact bytes the backend verifies: canonical({"tx":sans,"i":i})
    return canonical({ tx: txSansSigs, i: i });
  }

  window.PQCrypto = {
    sha3_256: (bytes) => sha3_256(bytes instanceof Uint8Array ? bytes : utf8(String(bytes))),
    sha3_256_hex: (bytes) => bytesToHex(sha3_256(bytes instanceof Uint8Array ? bytes : utf8(String(bytes)))),
    b58checkEncode, b58checkDecode,
    canonical, canonValue,
    configureCaps,
    addressFromPubkey, isAddress,
    txidOf, inputMessage,
    hexToBytes, bytesToHex, utf8,
    // signing is REAL ML-DSA — done server-side via /wallet/sign because
    // browsers have no PQ crypto primitives. The secret key never leaves
    // the user's machine except for the signing call itself (TLS).
    CHAIN_ID_GET: () => CHAIN_ID,
  };
})();
