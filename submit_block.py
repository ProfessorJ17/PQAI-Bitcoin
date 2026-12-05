import requests
import json

url = "http://welcome-back.online/submit_block"

headers = {
    'Content-Type': 'application/json'
}

data = {
    "index": 2,
    "timestamp": 1753982445,
    "transactions": [],
    "proof": 1,
    "previous_hash": "d51b3a2c3f8dc032398892753689c1bc93b6e6e3d10ec1f9306434964749c782",
    "miner": "13WmL45heck2pCrLuPWvKzVwkbaRkaRL5Q",
    "reward": 3301,
    "nonce": 1,
    "signature": "MINER_SIGNATURE",
    "txRoot": "0000000000000000000000000000000000000000000000000000000000000000",
    "difficulty": 1,
    "mining_time": 0.1
}

response = requests.post(url, headers=headers, data=json.dumps(data))

print(response.status_code)
print(response.json())