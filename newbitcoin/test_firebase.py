from firebase_admin import credentials, initialize_app
try:
    initialize_app(credentials.ApplicationDefault(), {'projectId': 'qcoin-mainnet'})
    print("Firebase Admin OK")
except Exception as e:
    import traceback
    traceback.print_exc()
    raise
