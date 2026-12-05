import wallet

# Create a new wallet
pool_wallet = wallet.Wallet()

# Print the wallet details
print(f"Pool Wallet Address: {pool_wallet.address}")
print(f"Pool Wallet Public Key: {pool_wallet.public_key_hex}")
print(f"Pool Wallet Private Key: {pool_wallet.raw_private_key_hex}")
