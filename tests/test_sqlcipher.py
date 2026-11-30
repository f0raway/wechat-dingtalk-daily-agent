import ctypes
import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from daily_reporter.config import WeChatConfig
from daily_reporter.sqlcipher import SQLCipherConnection, _load_library, load_sqlcipher_key
from daily_reporter.wechat_source import _clean_content, check_message_databases, list_sessions, read_messages


def _open_fixture(path: Path, key: str):
    lib = _load_library()
    handle = ctypes.c_void_p()
    rc = lib.sqlite3_open_v2(os.fsencode(path), ctypes.byref(handle), 6, None)  # READWRITE | CREATE
    if rc:
        raise AssertionError(f"fixture open failed: {rc}")
    raw_key = f"x'{key}'".encode("ascii")
    if lib.sqlite3_key(handle, raw_key, len(raw_key)):
        lib.sqlite3_close(handle)
        raise AssertionError("fixture key failed")
    return lib, handle


def _execute_fixture(lib, handle, sql: str) -> None:
    rc = lib.sqlite3_exec(handle, sql.encode("utf-8"), None, None, None)
    if rc:
        raise AssertionError(f"fixture SQL failed with code {rc}")


def _close_fixture(lib, handle) -> None:
    lib.sqlite3_close(handle)


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _save_keys(path: Path, root: Path, keys: dict[str, str]) -> None:
    payload = {"keys": {name: {"enc_key": key} for name, key in keys.items()}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o600)


class KeyManifestTests(unittest.TestCase):
    def test_loads_macos_export_relative_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "db_storage"
            database = root / "message" / "message_0.db"
            database.parent.mkdir(parents=True)
            database.write_bytes(bytes(range(16)) + b"artificial encrypted page")
            key = os.urandom(32).hex()
            manifest = Path(tmp) / "keys.json"
            _save_keys(manifest, root, {"message/message_0.db": key})
            self.assertEqual(load_sqlcipher_key(manifest, database, root), key)

    def test_rejects_group_or_world_readable_key_file(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "message.db"
            database.write_bytes(bytes(16))
            manifest = root / "keys.json"
            _save_keys(manifest, root, {"message.db": "00" * 32})
            manifest.chmod(0o644)
            with self.assertRaisesRegex(RuntimeError, "chmod 600"):
                load_sqlcipher_key(manifest, database, root)


class CompressedContentTests(unittest.TestCase):
    def test_decodes_zstd_message_content(self):
        text = "压缩的 Mac 微信消息"
        try:
            from compression import zstd

            compressed = zstd.compress(text.encode("utf-8"))
        except ImportError:
            import zstandard

            compressed = zstandard.ZstdCompressor().compress(text.encode("utf-8"))
        self.assertEqual(_clean_content(compressed), text)


class SQLCipherIntegrationTests(unittest.TestCase):
    def setUp(self):
        try:
            _load_library()
        except RuntimeError as exc:
            self.skipTest(str(exc))

    def test_connection_binds_values_and_rejects_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "fixture.db"
            key = os.urandom(32).hex()
            lib, writer = _open_fixture(database, key)
            try:
                _execute_fixture(
                    lib,
                    writer,
                    "PRAGMA cipher_compatibility=4;"
                    "CREATE TABLE items(id INTEGER, body TEXT, raw BLOB);"
                    "INSERT INTO items VALUES(1, '人工测试', x'000102');",
                )
            finally:
                _close_fixture(lib, writer)
            with SQLCipherConnection(database, key) as conn:
                self.assertEqual(
                    conn.execute("SELECT id, body, raw FROM items WHERE id=?", (1,)).fetchall(),
                    [(1, "人工测试", b"\x00\x01\x02")],
                )
                with self.assertRaises(RuntimeError):
                    conn.execute("INSERT INTO items VALUES(2, 'not allowed', NULL)")
            with self.assertRaises(RuntimeError):
                SQLCipherConnection(database, "00" * 32)

    def test_reporter_reads_encrypted_message_session_and_contact_databases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "db_storage"
            for name in ("message", "session", "contact"):
                (root / name).mkdir(parents=True, exist_ok=True)
            username = "project-room@chatroom"
            table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            sent_at = 1732600000
            keys = {name: os.urandom(32).hex() for name in ("message", "session", "contact")}

            message_db = root / "message" / "message_0.db"
            lib, writer = _open_fixture(message_db, keys["message"])
            try:
                _execute_fixture(lib, writer, "PRAGMA cipher_compatibility=4;")
                _execute_fixture(lib, writer, "CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER);")
                _execute_fixture(lib, writer, f"INSERT INTO Name2Id VALUES({_sql_text(username)}, 1);")
                _execute_fixture(
                    lib,
                    writer,
                    f"CREATE TABLE {table}(create_time INTEGER, real_sender_id INTEGER, source TEXT, "
                    "message_content TEXT, compress_content BLOB);",
                )
                _execute_fixture(
                    lib,
                    writer,
                    f"INSERT INTO {table} VALUES({sent_at}, 7, 'sender', '完成 Mac 数据库适配', NULL);",
                )
            finally:
                _close_fixture(lib, writer)

            session_db = root / "session" / "session.db"
            lib, writer = _open_fixture(session_db, keys["session"])
            try:
                _execute_fixture(lib, writer, "PRAGMA cipher_compatibility=4;")
                _execute_fixture(lib, writer, "CREATE TABLE SessionTable(username TEXT, summary TEXT);")
                _execute_fixture(lib, writer, f"INSERT INTO SessionTable VALUES({_sql_text(username)}, '会话摘要');")
            finally:
                _close_fixture(lib, writer)

            contact_db = root / "contact" / "contact.db"
            lib, writer = _open_fixture(contact_db, keys["contact"])
            try:
                _execute_fixture(lib, writer, "PRAGMA cipher_compatibility=4;")
                _execute_fixture(lib, writer, "CREATE TABLE contact(username TEXT, remark TEXT, nick_name TEXT);")
                _execute_fixture(lib, writer, f"INSERT INTO contact VALUES({_sql_text(username)}, '项目群', '原始群名');")
            finally:
                _close_fixture(lib, writer)

            manifest = Path(tmp) / "keys.json"
            _save_keys(
                manifest,
                root,
                {
                    "message/message_0.db": keys["message"],
                    "session/session.db": keys["session"],
                    "contact/contact.db": keys["contact"],
                },
            )
            config = WeChatConfig(
                decrypted_db_dir=str(root),
                keys_file=str(manifest),
                read_mode="auto",
                decrypt_before_read=False,
            )
            self.assertEqual(check_message_databases(root, config), 1)
            sessions = list_sessions(root, config)
            self.assertEqual([(item.session_name, item.message_count) for item in sessions], [("项目群", 1)])
            messages = read_messages(config, datetime.fromtimestamp(sent_at + 60))
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0].content, "完成 Mac 数据库适配")
            self.assertEqual(messages[0].session_name, "项目群")

    def test_reporter_sees_committed_wal_without_changing_main_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "db_storage"
            (root / "message").mkdir(parents=True)
            (root / "session").mkdir()
            username = "wal-room@chatroom"
            table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            sent_at = 1732600000
            key = os.urandom(32).hex()
            database = root / "message" / "message_0.db"
            lib, writer = _open_fixture(database, key)
            try:
                _execute_fixture(lib, writer, "PRAGMA cipher_compatibility=4; PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
                _execute_fixture(lib, writer, "CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER);")
                _execute_fixture(lib, writer, f"INSERT INTO Name2Id VALUES({_sql_text(username)}, 1);")
                _execute_fixture(
                    lib,
                    writer,
                    f"CREATE TABLE {table}(create_time INTEGER, real_sender_id INTEGER, source TEXT, "
                    "message_content TEXT, compress_content BLOB);",
                )
                _execute_fixture(lib, writer, "PRAGMA wal_checkpoint(TRUNCATE);")
                before = hashlib.sha256(database.read_bytes()).hexdigest()
                _execute_fixture(
                    lib,
                    writer,
                    f"INSERT INTO {table} VALUES({sent_at}, 1, 'sender', '只存在于 WAL 的已提交消息', NULL);",
                )
                self.assertTrue(Path(str(database) + "-wal").exists())

                manifest = Path(tmp) / "keys.json"
                _save_keys(manifest, root, {"message/message_0.db": key})
                config = WeChatConfig(
                    decrypted_db_dir=str(root),
                    keys_file=str(manifest),
                    read_mode="sqlcipher",
                    decrypt_before_read=False,
                )
                messages = read_messages(config, datetime.fromtimestamp(sent_at + 60))
                self.assertEqual([item.content for item in messages], ["只存在于 WAL 的已提交消息"])
                self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before)
            finally:
                _close_fixture(lib, writer)


if __name__ == "__main__":
    unittest.main()
