import secrets
import string

# Define the character set
letters = string.ascii_letters
digits = string.digits
special_chars = string.punctuation

alphabet = letters + digits + special_chars

# Generate a secure passphrase
passphrase_length = 24
passphrase = ''.join(secrets.choice(alphabet) for i in range(passphrase_length))

print(passphrase)