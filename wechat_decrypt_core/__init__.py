"""Minimal Windows-only WeChat 4.x database key extraction/decryption API."""

from .crypto import decrypt_database, decrypt_databases, verify_enc_key
from .keys import dump_keys, get_key_info, load_keys
from .scanner import extract_keys

__all__ = [
    "decrypt_database",
    "decrypt_databases",
    "dump_keys",
    "extract_keys",
    "get_key_info",
    "load_keys",
    "verify_enc_key",
]
