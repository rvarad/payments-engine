"""Encryption for account numbers and UPI IDs, and a keyed hash to find two copies of one."""

import base64
import hashlib
import hmac
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Saved with every value, so a later key change can still tell which key made it.
KEY_VERSION = "1"


def load_key(encoded: str) -> bytes:
    """Decode a base64 key from the environment. Both keys must be 32 bytes."""
    key = base64.b64decode(encoded, validate=True)
    if len(key) != 32:
        raise ValueError(f"A key must be 32 bytes, this one is {len(key)}")
    return key


def encrypt(key: bytes, value: str) -> str:
    """Returns "<key version>.<nonce>.<ciphertext>", the last two in base64."""
    # A new random nonce every time, so one value encrypted twice gives two results.
    nonce = secrets.token_bytes(12)
    # The version is authenticated too, so nobody can relabel a value with another version.
    ciphertext = AESGCM(key).encrypt(nonce, value.encode(), KEY_VERSION.encode())
    return ".".join([KEY_VERSION, base64.b64encode(nonce).decode(), base64.b64encode(ciphertext).decode()])


def decrypt(key: bytes, stored: str) -> str:
    """Raises cryptography's InvalidTag if the value was changed or made with another key."""
    version, nonce, ciphertext = stored.split(".")
    if version != KEY_VERSION:
        raise ValueError(f"No key for version {version}")
    return AESGCM(key).decrypt(base64.b64decode(nonce), base64.b64decode(ciphertext), version.encode()).decode()


def keyed_hash(key: bytes, value: str) -> str:
    """The same value always gives the same hash, but without the key nobody can make one."""
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()
