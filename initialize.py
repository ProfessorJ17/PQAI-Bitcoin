# initialize.py
import os
import firebase_admin
from firebase_admin import credentials
import logging
from btc import Blockchain

def initialize_blockchain():
    """
    A factory function to create and initialize a single blockchain instance.
    Handles Firebase initialization.
    """
    if not firebase_admin._apps:
        try:
            FIREBASE_ADMIN_SDK_PATH = os.environ.get('FIREBASE_ADMIN_SDK_PATH')
            if not FIREBASE_ADMIN_SDK_PATH:
                raise ValueError("FIREBASE_ADMIN_SDK_PATH environment variable not set.")
            cred = credentials.Certificate(FIREBASE_ADMIN_SDK_PATH)
            firebase_admin.initialize_app(cred)
            logging.info("Firebase Admin SDK initialized successfully.")
        except Exception as e:
            logging.error(f"Failed to initialize Firebase Admin SDK: {e}")
            raise
    
    return Blockchain()
