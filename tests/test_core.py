import hashlib
import hmac
import os
import re
import struct
import tempfile
import unittest
from pathlib import Path

from Crypto.Cipher import AES

from wechat_decrypt_core.constants import (
    HMAC_SIZE,
    IV_SIZE,
    PAGE_SIZE,
    RESERVE_SIZE,
    SALT_SIZE,
    SQLITE_HEADER,
)
from wechat_decrypt_core.crypto import collect_db_files, decrypt_database, derive_mac_key, verify_enc_key
from wechat_decrypt_core.scanner import scan_memory_block


def _encrypt_page(enc_key: bytes, salt: bytes, plaintext_page: bytes, page_number: int) -> bytes:
    iv = hashlib.sha256(b"iv" + bytes([page_number])).digest()[:IV_SIZE]
    if page_number == 1:
        encrypted = AES.new(enc_key, AES.MODE_CBC, iv).encrypt(
            plaintext_page[SALT_SIZE : PAGE_SIZE - RESERVE_SIZE]
        )
        hmac_data = encrypted + iv
        mac_key = derive_mac_key(enc_key, salt)
        digest = hmac.new(mac_key, hmac_data, hashlib.sha512)
        digest.update(struct.pack("<I", 1))
        return salt + encrypted + iv + digest.digest()

    encrypted = AES.new(enc_key, AES.MODE_CBC, iv).encrypt(plaintext_page[: PAGE_SIZE - RESERVE_SIZE])
    return encrypted + iv + (b"\x00" * HMAC_SIZE)


class CoreCryptoTests(unittest.TestCase):
    def test_decrypt_database_round_trip(self):
        enc_key = bytes(range(32))
        salt = bytes(range(16, 32))
        plain_page1 = SQLITE_HEADER + bytes((i % 251 for i in range(PAGE_SIZE - SALT_SIZE)))
        plain_page2 = bytes(((255 - i) % 251 for i in range(PAGE_SIZE)))
        encrypted = (
            _encrypt_page(enc_key, salt, plain_page1, 1)
            + _encrypt_page(enc_key, salt, plain_page2, 2)
        )

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.db"
            output = Path(tmp) / "plain.db"
            source.write_bytes(encrypted)

            self.assertTrue(verify_enc_key(enc_key, encrypted[:PAGE_SIZE]))
            self.assertTrue(decrypt_database(source, output, enc_key, verify_sqlite=False))

            decrypted = output.read_bytes()
            self.assertEqual(decrypted[:PAGE_SIZE], plain_page1[: PAGE_SIZE - RESERVE_SIZE] + b"\x00" * RESERVE_SIZE)
            self.assertEqual(
                decrypted[PAGE_SIZE : PAGE_SIZE * 2],
                plain_page2[: PAGE_SIZE - RESERVE_SIZE] + b"\x00" * RESERVE_SIZE,
            )

    def test_failed_decrypt_preserves_existing_snapshot(self):
        key = bytes(range(32))
        salt = bytes(range(16, 32))
        invalid_db = SQLITE_HEADER + bytes(PAGE_SIZE - SALT_SIZE)
        encrypted = _encrypt_page(key, salt, invalid_db, 1)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.db"
            output = Path(tmp) / "plain.db"
            output.write_bytes(b"existing snapshot")
            for content in (encrypted, encrypted + b"partial page"):
                source.write_bytes(content)
                self.assertFalse(decrypt_database(source, output, key))
                self.assertEqual(output.read_bytes(), b"existing snapshot")
                self.assertEqual(set(Path(tmp).iterdir()), {source, output})

    def test_scan_memory_block_finds_verified_key(self):
        enc_key = bytes(range(32))
        salt = bytes(range(16, 32))
        page1 = _encrypt_page(enc_key, salt, SQLITE_HEADER + bytes(PAGE_SIZE - SALT_SIZE), 1)

        with tempfile.TemporaryDirectory() as tmp:
            db_dir = Path(tmp)
            db_path = db_dir / "message.db"
            db_path.write_bytes(page1)
            db_files = collect_db_files(db_dir)

            found = {}
            remaining = {salt.hex()}
            data = b"prefix x'" + enc_key.hex().encode("ascii") + salt.hex().encode("ascii") + b"' suffix"
            matches = scan_memory_block(
                data,
                0x1000,
                1234,
                db_files,
                {salt.hex(): ["message.db"]},
                found,
                remaining,
                re.compile(rb"x'([0-9a-fA-F]{64,192})'"),
            )

            self.assertEqual(matches, 1)
            self.assertEqual(found[salt.hex()].enc_key, enc_key.hex())
            self.assertEqual(remaining, set())


if __name__ == "__main__":
    unittest.main()
