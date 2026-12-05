"""PQ-Bitcoin core package.

Real post-quantum primitives throughout:
  - ML-DSA (Dilithium, FIPS 204) for all transaction/message signatures
  - ML-KEM (Kyber, FIPS 203) for secret/wallet encryption
  - SHA3-256/512 for all hashing (Grover-resistant at 256+ bits)

Bitcoin flaws fixed by design:
  - ECDSA private-key/nonce reuse  -> ML-DSA deterministic hedged signing (RFC 6979 style, FIPS 204 derand)
  - Quantum-vulnerable signatures  -> fully PQ signatures, no ECC anywhere in consensus path
  - Tx malleability                -> txid commits to canonical serialization excluding signatures
  - Replay across chains           -> chain_id bound into every signed message
  - Timestamp-based consensus      -> epoch index is canonical, wall-clock only schedules settlement
"""
