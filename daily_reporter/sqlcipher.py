from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import re
import stat
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator


_SQLITE_OK = 0
_SQLITE_ROW = 100
_SQLITE_DONE = 101
_SQLITE_OPEN_READONLY = 0x00000001
_SQLITE_TRANSIENT = ctypes.c_void_p(-1)
_RAW_KEY = re.compile(r"[0-9a-fA-F]{64}")


@lru_cache(maxsize=1)
def _load_library() -> ctypes.CDLL:
    configured = os.getenv("SQLCIPHER_LIBRARY", "").strip()
    if configured:
        candidates = [configured]
    else:
        candidates = [
            "/opt/homebrew/opt/sqlcipher/lib/libsqlcipher.dylib",
            "/usr/local/opt/sqlcipher/lib/libsqlcipher.dylib",
            ctypes.util.find_library("sqlcipher") or "",
        ]
    library_path = next(
        (item for item in candidates if item and (not item.startswith("/") or Path(item).is_file())),
        "",
    )
    if not library_path:
        raise RuntimeError(
            "SQLCipher library not found; install it with 'brew install sqlcipher' "
            "or set SQLCIPHER_LIBRARY to libsqlcipher.dylib"
        )
    try:
        lib = ctypes.CDLL(library_path)
    except OSError as exc:
        raise RuntimeError(f"Cannot load SQLCipher library {library_path}: {exc}") from exc

    lib.sqlite3_open_v2.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    lib.sqlite3_open_v2.restype = ctypes.c_int
    lib.sqlite3_close.argtypes = [ctypes.c_void_p]
    lib.sqlite3_close.restype = ctypes.c_int
    lib.sqlite3_errmsg.argtypes = [ctypes.c_void_p]
    lib.sqlite3_errmsg.restype = ctypes.c_char_p
    lib.sqlite3_key.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.sqlite3_key.restype = ctypes.c_int
    lib.sqlite3_busy_timeout.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_busy_timeout.restype = ctypes.c_int
    lib.sqlite3_exec.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    lib.sqlite3_exec.restype = ctypes.c_int
    lib.sqlite3_prepare_v2.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    lib.sqlite3_prepare_v2.restype = ctypes.c_int
    lib.sqlite3_finalize.argtypes = [ctypes.c_void_p]
    lib.sqlite3_finalize.restype = ctypes.c_int
    lib.sqlite3_step.argtypes = [ctypes.c_void_p]
    lib.sqlite3_step.restype = ctypes.c_int
    lib.sqlite3_column_count.argtypes = [ctypes.c_void_p]
    lib.sqlite3_column_count.restype = ctypes.c_int
    lib.sqlite3_column_type.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_type.restype = ctypes.c_int
    lib.sqlite3_column_int64.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_int64.restype = ctypes.c_longlong
    lib.sqlite3_column_double.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_double.restype = ctypes.c_double
    lib.sqlite3_column_text.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_text.restype = ctypes.c_void_p
    lib.sqlite3_column_blob.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_blob.restype = ctypes.c_void_p
    lib.sqlite3_column_bytes.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_column_bytes.restype = ctypes.c_int
    lib.sqlite3_bind_parameter_count.argtypes = [ctypes.c_void_p]
    lib.sqlite3_bind_parameter_count.restype = ctypes.c_int
    lib.sqlite3_bind_null.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.sqlite3_bind_null.restype = ctypes.c_int
    lib.sqlite3_bind_int64.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
    lib.sqlite3_bind_int64.restype = ctypes.c_int
    lib.sqlite3_bind_double.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_double]
    lib.sqlite3_bind_double.restype = ctypes.c_int
    lib.sqlite3_bind_text.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_void_p,
    ]
    lib.sqlite3_bind_text.restype = ctypes.c_int
    lib.sqlite3_bind_blob.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
    ]
    lib.sqlite3_bind_blob.restype = ctypes.c_int
    return lib


class SQLCipherCursor(Iterator[tuple[Any, ...]]):
    """Small eager cursor implementing the subset used by the reporter."""

    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows
        self._offset = 0

    def fetchone(self) -> tuple[Any, ...] | None:
        if self._offset >= len(self._rows):
            return None
        row = self._rows[self._offset]
        self._offset += 1
        return row

    def fetchall(self) -> list[tuple[Any, ...]]:
        rows = self._rows[self._offset :]
        self._offset = len(self._rows)
        return rows

    def __iter__(self) -> SQLCipherCursor:
        return self

    def __next__(self) -> tuple[Any, ...]:
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row


class SQLCipherConnection:
    """Read-only SQLCipher 4 connection with sqlite3-like execute/cursor APIs."""

    def __init__(self, path: str | os.PathLike[str], key: str) -> None:
        if not _RAW_KEY.fullmatch(key):
            raise ValueError("SQLCipher key must contain exactly 64 hexadecimal characters")
        self._lib = _load_library()
        self._handle = ctypes.c_void_p()
        self._path = Path(path)
        rc = self._lib.sqlite3_open_v2(
            os.fsencode(self._path),
            ctypes.byref(self._handle),
            _SQLITE_OPEN_READONLY,
            None,
        )
        if rc != _SQLITE_OK:
            try:
                self._raise(rc, "open")
            finally:
                self.close()
        try:
            raw_key = f"x'{key.lower()}'".encode("ascii")
            self._check(self._lib.sqlite3_key(self._handle, raw_key, len(raw_key)), "set key")
            self._check(self._lib.sqlite3_busy_timeout(self._handle, 2000), "set busy timeout")
            self.execute("PRAGMA cipher_compatibility=4").fetchall()
            self.execute("PRAGMA query_only=ON").fetchall()
            # A wrong key is otherwise reported only when SQLite first reads the schema.
            self.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> SQLCipherConnection:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def handle(self) -> ctypes.c_void_p:
        return self._handle

    def _raise(self, rc: int, operation: str) -> None:
        detail = ""
        if self._handle:
            raw = self._lib.sqlite3_errmsg(self._handle)
            if raw:
                detail = raw.decode("utf-8", errors="replace")
        suffix = f": {detail}" if detail else ""
        raise RuntimeError(f"SQLCipher {operation} failed for {self._path.name} (code {rc}){suffix}")

    def _check(self, rc: int, operation: str) -> None:
        if rc != _SQLITE_OK:
            self._raise(rc, operation)

    def execute(self, sql: str, parameters: Iterable[Any] = ()) -> SQLCipherCursor:
        if not self._handle:
            raise RuntimeError("SQLCipher connection is closed")
        statement = ctypes.c_void_p()
        encoded_sql = sql.encode("utf-8")
        rc = self._lib.sqlite3_prepare_v2(
            self._handle,
            encoded_sql,
            len(encoded_sql),
            ctypes.byref(statement),
            None,
        )
        if rc != _SQLITE_OK:
            self._raise(rc, "prepare query")
        try:
            values = tuple(parameters)
            expected = self._lib.sqlite3_bind_parameter_count(statement)
            if expected != len(values):
                raise ValueError(f"SQL query expects {expected} parameters, got {len(values)}")
            for index, value in enumerate(values, start=1):
                self._bind(statement, index, value)
            rows: list[tuple[Any, ...]] = []
            while True:
                rc = self._lib.sqlite3_step(statement)
                if rc == _SQLITE_DONE:
                    break
                if rc != _SQLITE_ROW:
                    self._raise(rc, "run query")
                rows.append(self._read_row(statement))
            return SQLCipherCursor(rows)
        finally:
            self._lib.sqlite3_finalize(statement)

    def _bind(self, statement: ctypes.c_void_p, index: int, value: Any) -> None:
        if value is None:
            rc = self._lib.sqlite3_bind_null(statement, index)
        elif isinstance(value, bool):
            rc = self._lib.sqlite3_bind_int64(statement, index, int(value))
        elif isinstance(value, int):
            rc = self._lib.sqlite3_bind_int64(statement, index, value)
        elif isinstance(value, float):
            rc = self._lib.sqlite3_bind_double(statement, index, value)
        elif isinstance(value, str):
            encoded = value.encode("utf-8")
            rc = self._lib.sqlite3_bind_text(statement, index, encoded, len(encoded), _SQLITE_TRANSIENT)
        elif isinstance(value, (bytes, bytearray, memoryview)):
            raw = bytes(value)
            buffer = ctypes.create_string_buffer(raw, max(len(raw), 1))
            rc = self._lib.sqlite3_bind_blob(statement, index, buffer, len(raw), _SQLITE_TRANSIENT)
        else:
            raise TypeError(f"Unsupported SQL parameter type: {type(value).__name__}")
        self._check(rc, "bind query parameter")

    def _read_row(self, statement: ctypes.c_void_p) -> tuple[Any, ...]:
        values: list[Any] = []
        for index in range(self._lib.sqlite3_column_count(statement)):
            column_type = self._lib.sqlite3_column_type(statement, index)
            size = self._lib.sqlite3_column_bytes(statement, index)
            if column_type == 1:  # SQLITE_INTEGER
                value: Any = self._lib.sqlite3_column_int64(statement, index)
            elif column_type == 2:  # SQLITE_FLOAT
                value = self._lib.sqlite3_column_double(statement, index)
            elif column_type == 3:  # SQLITE_TEXT
                pointer = self._lib.sqlite3_column_text(statement, index)
                raw = ctypes.string_at(pointer, size) if pointer and size else b""
                value = raw.decode("utf-8", errors="replace")
            elif column_type == 4:  # SQLITE_BLOB
                pointer = self._lib.sqlite3_column_blob(statement, index)
                value = ctypes.string_at(pointer, size) if pointer and size else b""
            elif column_type == 5:  # SQLITE_NULL
                value = None
            else:
                raise RuntimeError(f"Unsupported SQLite column type: {column_type}")
            values.append(value)
        return tuple(values)

    def close(self) -> None:
        if self._handle:
            handle = self._handle
            self._handle = ctypes.c_void_p()
            self._lib.sqlite3_close(handle)


def load_sqlcipher_key(
    key_file: str | os.PathLike[str],
    db_path: str | os.PathLike[str],
    db_root: str | os.PathLike[str],
) -> str:
    """Load both macos-wechat-export and existing Windows key manifests."""

    path = Path(key_file).expanduser()
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError as exc:
        raise RuntimeError(f"WeChat key file not found: {path}") from exc
    if os.name == "posix" and mode & 0o077:
        raise RuntimeError(f"WeChat key file must be private; run: chmod 600 {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read WeChat key file {path}: {exc}") from exc
    if isinstance(data, dict) and isinstance(data.get("keys"), dict):
        data = data["keys"]
    if not isinstance(data, dict):
        raise RuntimeError("WeChat key manifest must be a JSON object")

    target = Path(db_path).resolve()
    root = Path(db_root).resolve()
    try:
        relative = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise RuntimeError(f"Database {target} is outside db_storage {root}") from exc
    with target.open("rb") as handle:
        salt = handle.read(16).hex()

    matches: list[str] = []
    for name, item in data.items():
        if not isinstance(name, str) or name.startswith("_"):
            continue
        normalized = name.replace("\\", "/")
        absolute_match = normalized.startswith("/") and Path(normalized).resolve() == target
        suffix_match = normalized.endswith("/" + relative)
        if not (normalized in {relative, salt} or absolute_match or suffix_match):
            continue
        if isinstance(item, dict):
            item = item.get("enc_key", item.get("key"))
        if isinstance(item, str) and _RAW_KEY.fullmatch(item):
            matches.append(item.lower())
    unique = set(matches)
    if len(unique) != 1:
        raise RuntimeError(f"Missing or ambiguous SQLCipher key for {target.name} in {path}")
    return matches[0]
