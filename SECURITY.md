# Security Policy

PQ-Bitcoin (`PQAI-Bitcoin`) handles real funds. If you find a vulnerability,
please report it privately — do **not** open a public issue.

## Reporting

- **Email:** security@pqbitcoin.org *(replace with a monitored address before publishing)*
- **PGP:** *(add key fingerprint +.asc here)*
- Include: affected component (`pqbit/`, `explorer/`, `portal.html`,
  `PQBMiner`), reproduction steps, and potential impact.

We aim to acknowledge within **72 hours** and give a remediation ETA within
**7 days** for critical issues. Coordinated disclosure: we will not pursue
legal action against good-faith researchers who give us reasonable time to
fix before publishing.

## Scope

In scope:
- `pqbit/` — chain, consensus, crypto, API, mesh, rails (Python)
- `explorer/`, `portal.html`, `newbitcoin/` — client-side code (XSS, key handling)
- `PQBMiner.spec` / `pqbit_miner.py` — miner client
- Consensus/economic bugs: double-spend, inflation, sigset bypass, lease capture

Out of scope:
- Third-party services (Stripe, Firebase, Cloudflare, GitHub Pages)
- Issues requiring physical access to a node operator's machine
- Social engineering of the operator

## Known limitations (already documented, not bugs)

- Single-operator deployment — mesh/lease code is multi-writer capable but
  currently run by one party (see whitepaper §7.4)
- `conservation_diff = 3,600` base units — historical settlement dust,
  fixed and non-growing (whitepaper §7.3)
- Trusted third parties: Stripe (fiat rails), Firebase (auth), Cloudflare
  Tunnel (transport)

## Bug bounty

No paid bounty yet. Reporters of valid critical findings will be credited
in the whitepaper changelog and offered the first paid audit engagement.
