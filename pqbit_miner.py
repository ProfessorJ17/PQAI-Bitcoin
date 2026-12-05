"""Standalone entry point for the PQB miner — used by PyInstaller.

Usage (source):  python pqbit_miner.py --api http://localhost:5000 \
                   --miner PQB... --threads 4
Usage (exe):     PQBMiner.exe --api https://pqb.caimeo-ai.online \
                   --miner PQB... --threads 4
"""
import sys

from pqbit.miner import main

if __name__ == "__main__":
    sys.exit(main())
