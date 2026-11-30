from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from wechat_decrypt_core import decrypt_databases, extract_keys, load_keys

from .config import WeChatConfig
from .sqlcipher import SQLCipherConnection, load_sqlcipher_key


@dataclass(frozen=True)
class ChatMessage:
    session_id: str
    session_name: str
    is_group: bool
    sender: str
    create_time: datetime
    content: str


@dataclass(frozen=True)
class ChatSession:
    session_id: str
    session_name: str
    is_group: bool
    message_count: int


@dataclass(frozen=True)
class ChatCandidate:
    session_id: str
    session_name: str
    is_group: bool
    last_message_time: datetime
    preview: str


def prepare_decrypted_databases(config: WeChatConfig) -> None:
    if not config.decrypt_before_read:
        return
    if not config.source_db_dir:
        raise RuntimeError("wechat.source_db_dir is required when decrypt_before_read=true")
    if config.refresh_keys_before_decrypt:
        if sys.platform != "win32":
            raise RuntimeError(
                "Automatic key refresh is only supported on Windows. On macOS, create keys once with "
                "macos-wechat-export/bootstrap_keys.py, then set decrypt_before_read=false and "
                "refresh_keys_before_decrypt=false."
            )
        logging.info("refreshing WeChat keys before decrypt: process=%s output=%s", config.wechat_process_name, config.keys_file)
        keys = extract_keys(
            config.source_db_dir,
            output=config.keys_file,
            process_name=config.wechat_process_name,
        )
    else:
        keys = load_keys(config.keys_file)
    logging.info("decrypting WeChat databases: source=%s output=%s", config.source_db_dir, config.decrypted_db_dir)
    decrypt_databases(config.source_db_dir, config.decrypted_db_dir, keys, incremental=True)


def locate_db_storage(path: str | Path) -> Path:
    base = Path(path).expanduser()
    try:
        # glob can otherwise report an inaccessible directory as no matches.
        next(base.iterdir(), None)
    except PermissionError as exc:
        raise PermissionError(f"Cannot read WeChat database directory: {base}") from exc
    except FileNotFoundError as exc:
        raise RuntimeError(f"Cannot locate db_storage under {base}") from exc
    if (base / "message").is_dir() and (base / "session").is_dir():
        return base
    candidates = [p for p in base.rglob("db_storage") if (p / "message").is_dir()]
    if not candidates:
        raise RuntimeError(f"Cannot locate db_storage under {base}")
    candidates.sort(key=lambda item: len(str(item)))
    return candidates[0]


def check_message_databases(path: str | Path, config: WeChatConfig | None = None) -> int:
    storage = locate_db_storage(path)
    shards = sorted((storage / "message").glob("message_*.db"))
    if not shards:
        raise RuntimeError("No message_*.db files found under db_storage/message")
    for shard in shards:
        with closing(_open_readonly(shard, config, storage)) as conn:
            try:
                conn.execute("PRAGMA schema_version").fetchone()
            except (sqlite3.DatabaseError, RuntimeError) as exc:
                raise RuntimeError(f"Cannot read {shard.name} with the configured database mode: {exc}") from exc
            try:
                conn.execute("SELECT user_name, is_session FROM Name2Id LIMIT 0").fetchall()
            except (sqlite3.DatabaseError, RuntimeError) as exc:
                raise RuntimeError(f"Unsupported WeChat message schema in {shard.name}: {exc}") from exc
    return len(shards)


def _open_readonly(
    path: Path,
    config: WeChatConfig | None = None,
    db_storage: Path | None = None,
) -> sqlite3.Connection | SQLCipherConnection:
    mode = config.read_mode if config is not None else "auto"
    with path.open("rb") as handle:
        plaintext = handle.read(16) == b"SQLite format 3\x00"
    if mode == "sqlcipher" or (mode == "auto" and not plaintext):
        if config is None:
            raise RuntimeError(
                f"{path.name} is encrypted; pass a WeChatConfig with keys_file and read_mode=auto/sqlcipher"
            )
        storage = db_storage or locate_db_storage(path.parent.parent)
        key = load_sqlcipher_key(config.keys_file, path, storage)
        return SQLCipherConnection(path, key)
    if sys.platform == "win32" and str(path).startswith("\\\\"):
        # Python's sqlite3 URI handling rejects non-localhost UNC authorities on some builds.
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA query_only=ON")
        return conn
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def _safe_table_name(username: str) -> str:
    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def _decompress_zstd(content: bytes) -> bytes:
    try:
        from compression import zstd
    except ImportError:
        try:
            import zstandard
        except ImportError as exc:
            raise RuntimeError(
                "Reading compressed WeChat messages requires Python 3.14+ or the zstandard package"
            ) from exc
        try:
            return zstandard.ZstdDecompressor().decompress(content, max_output_size=16 * 1024 * 1024)
        except zstandard.ZstdError:
            return b""
    try:
        return zstd.decompress(content)
    except zstd.ZstdError:
        return b""


def _clean_content(content: str | bytes | None) -> str:
    if not content:
        return ""
    if isinstance(content, bytes):
        if content.startswith(b"\x28\xb5\x2f\xfd"):
            content = _decompress_zstd(content)
        content = content.decode("utf-8", errors="ignore")
    content = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in content)
    wxid_match = re.search(r"(wxid_[A-Za-z0-9_-]+:\s*.+)", content)
    if wxid_match:
        content = wxid_match.group(1)
    elif content.lstrip().startswith("(/"):
        return ""
    if _looks_binary_or_garbled(content):
        return ""
    text = re.sub(r"<[^>]+>", " ", content)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 1000:
        text = text[:1000] + "..."
    return text


def _clean_sender(sender: str | bytes | int | None, fallback: int | str | None = None) -> str:
    if isinstance(sender, str) and not _looks_binary_or_garbled(sender):
        return sender.strip()
    if fallback not in (None, ""):
        return str(fallback)
    return ""


def _looks_binary_or_garbled(text: str) -> bool:
    if not text:
        return False
    sample = text[:300]
    readable = 0
    for ch in sample:
        code = ord(ch)
        if ch.isspace() or ch.isalnum() or "\u4e00" <= ch <= "\u9fff" or ch in "，。！？：；、,.!?;:()[]{}<>/@#-_=+\"'`":
            readable += 1
    return readable / max(len(sample), 1) < 0.72


def _load_session_titles(db_storage: Path, config: WeChatConfig | None = None) -> dict[str, str]:
    session_db = db_storage / "session" / "session.db"
    titles: dict[str, str] = {}
    if session_db.exists():
        with closing(_open_readonly(session_db, config, db_storage)) as conn:
            if _table_exists(conn, "SessionTable"):
                for username, summary in conn.execute("SELECT username, summary FROM SessionTable"):
                    titles[username] = summary or username
            if _table_exists(conn, "SessionNoContactInfoTable"):
                for username, title in conn.execute("SELECT username, session_title FROM SessionNoContactInfoTable"):
                    if title:
                        titles[username] = title

    contact_db = db_storage / "contact" / "contact.db"
    if contact_db.exists():
        with closing(_open_readonly(contact_db, config, db_storage)) as conn:
            if _table_exists(conn, "contact"):
                for username, remark, nick_name in conn.execute("SELECT username, remark, nick_name FROM contact"):
                    titles[username] = remark or nick_name or titles.get(username, username)
    return titles


def _matches_any(value: str, keywords: list[str]) -> bool:
    lowered = value.lower()
    return any(keyword.lower() in lowered for keyword in keywords)


def _selected_sessions(conn: sqlite3.Connection, config: WeChatConfig, titles: dict[str, str]) -> list[str]:
    if not _table_exists(conn, "Name2Id"):
        return []
    sessions = [row[0] for row in conn.execute("SELECT user_name FROM Name2Id WHERE is_session=1")]
    include = set(config.include_sessions)
    exclude = set(config.exclude_sessions)
    selected: list[str] = []
    for username in sessions:
        if include and username not in include:
            continue
        if username in exclude:
            continue
        label = f"{username} {titles.get(username, '')}"
        if config.include_session_keywords and not _matches_any(label, config.include_session_keywords):
            continue
        if config.exclude_session_keywords and _matches_any(label, config.exclude_session_keywords):
            continue
        is_group = username.endswith("@chatroom")
        if is_group and not config.include_groups:
            continue
        if not is_group and not config.include_private:
            continue
        selected.append(username)
    return selected


def list_sessions(
    decrypted_db_dir: str | Path,
    config: WeChatConfig | None = None,
) -> list[ChatSession]:
    db_storage = locate_db_storage(decrypted_db_dir)
    titles = _load_session_titles(db_storage, config)
    counts: dict[str, int] = {}

    for db_path in sorted((db_storage / "message").glob("message_*.db")):
        with closing(_open_readonly(db_path, config, db_storage)) as conn:
            if not _table_exists(conn, "Name2Id"):
                continue
            sessions = [row[0] for row in conn.execute("SELECT user_name FROM Name2Id WHERE is_session=1")]
            for username in sessions:
                table = _safe_table_name(username)
                if not _table_exists(conn, table):
                    continue
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                counts[username] = counts.get(username, 0) + int(count)

    sessions = [
        ChatSession(
            session_id=session_id,
            session_name=titles.get(session_id, session_id),
            is_group=session_id.endswith("@chatroom"),
            message_count=count,
        )
        for session_id, count in counts.items()
    ]
    sessions.sort(key=lambda item: item.message_count, reverse=True)
    return sessions


def discover_recent_sessions(
    config: WeChatConfig,
    now: datetime | None = None,
    *,
    since: datetime | None = None,
) -> list[ChatCandidate]:
    """Read only the latest visible preview per recently active session."""

    prepare_decrypted_databases(config)
    current = now or datetime.now()
    start = since if since is not None else current - timedelta(hours=config.lookback_hours)
    start_ts = int(start.timestamp())
    end_ts = int(current.timestamp())
    db_storage = locate_db_storage(config.decrypted_db_dir)
    titles = _load_session_titles(db_storage, config)
    latest: dict[str, ChatCandidate] = {}
    for db_path in sorted((db_storage / "message").glob("message_*.db")):
        with closing(_open_readonly(db_path, config, db_storage)) as conn:
            for username in _selected_sessions(conn, config, titles):
                table = _safe_table_name(username)
                if not _table_exists(conn, table):
                    continue
                row = conn.execute(
                    f"""
                    SELECT create_time, message_content, compress_content
                    FROM {table}
                    WHERE create_time BETWEEN ? AND ?
                    ORDER BY create_time DESC LIMIT 1
                    """,
                    (start_ts, end_ts),
                ).fetchone()
                if row is None:
                    continue
                create_time, message_content, compress_content = row
                candidate = ChatCandidate(
                    session_id=username,
                    session_name=titles.get(username, username),
                    is_group=username.endswith("@chatroom"),
                    last_message_time=datetime.fromtimestamp(int(create_time), tz=current.tzinfo),
                    preview=_clean_content(message_content) or _clean_content(compress_content),
                )
                previous = latest.get(username)
                if previous is None or candidate.last_message_time > previous.last_message_time:
                    latest[username] = candidate
    return sorted(latest.values(), key=lambda item: item.last_message_time, reverse=True)


def read_session_messages(
    config: WeChatConfig,
    session_id: str,
    *,
    since: datetime,
    end: datetime,
    limit: int,
) -> list[ChatMessage]:
    """Read a bounded context only after the candidate has been selected."""

    if limit <= 0:
        raise ValueError("session message limit must be greater than 0")
    prepare_decrypted_databases(config)
    db_storage = locate_db_storage(config.decrypted_db_dir)
    titles = _load_session_titles(db_storage, config)
    table = _safe_table_name(session_id)
    messages: list[ChatMessage] = []
    start_ts = int(since.timestamp())
    end_ts = int(end.timestamp())
    for db_path in sorted((db_storage / "message").glob("message_*.db")):
        with closing(_open_readonly(db_path, config, db_storage)) as conn:
            if not _table_exists(conn, table):
                continue
            rows = conn.execute(
                f"""
                SELECT create_time, real_sender_id, source, message_content, compress_content
                FROM {table}
                WHERE create_time BETWEEN ? AND ?
                ORDER BY create_time DESC LIMIT ?
                """,
                (start_ts, end_ts, limit),
            ).fetchall()
            for create_time, real_sender_id, source, message_content, compress_content in rows:
                content = _clean_content(message_content) or _clean_content(compress_content)
                if not content:
                    continue
                messages.append(
                    ChatMessage(
                        session_id=session_id,
                        session_name=titles.get(session_id, session_id),
                        is_group=session_id.endswith("@chatroom"),
                        sender=_clean_sender(source, real_sender_id),
                        create_time=datetime.fromtimestamp(int(create_time), tz=end.tzinfo),
                        content=content,
                    )
                )
    messages.sort(key=lambda item: item.create_time)
    return messages[-limit:]


def active_sessions_from_messages(messages: list[ChatMessage]) -> list[ChatSession]:
    counts: dict[str, int] = {}
    names: dict[str, str] = {}
    kinds: dict[str, bool] = {}
    for message in messages:
        counts[message.session_id] = counts.get(message.session_id, 0) + 1
        names[message.session_id] = message.session_name
        kinds[message.session_id] = message.is_group
    sessions = [
        ChatSession(
            session_id=session_id,
            session_name=names.get(session_id, session_id),
            is_group=kinds.get(session_id, session_id.endswith("@chatroom")),
            message_count=count,
        )
        for session_id, count in counts.items()
    ]
    sessions.sort(key=lambda item: item.message_count, reverse=True)
    return sessions


def read_messages(
    config: WeChatConfig, now: datetime | None = None, *, since: datetime | None = None,
) -> list[ChatMessage]:
    prepare_decrypted_databases(config)
    current = now or datetime.now()
    start = since if since is not None else current - timedelta(hours=config.lookback_hours)
    start_ts = int(start.timestamp())
    end_ts = int(current.timestamp())
    db_storage = locate_db_storage(config.decrypted_db_dir)
    titles = _load_session_titles(db_storage, config)
    messages: list[ChatMessage] = []

    for db_path in sorted((db_storage / "message").glob("message_*.db")):
        with closing(_open_readonly(db_path, config, db_storage)) as conn:
            for username in _selected_sessions(conn, config, titles):
                table = _safe_table_name(username)
                if not _table_exists(conn, table):
                    continue
                rows = conn.execute(
                    f"""
                    SELECT create_time, real_sender_id, source, message_content, compress_content
                    FROM {table}
                    WHERE create_time BETWEEN ? AND ?
                    ORDER BY create_time ASC
                    """,
                    (start_ts, end_ts),
                ).fetchall()
                for create_time, real_sender_id, source, message_content, compress_content in rows:
                    content = _clean_content(message_content) or _clean_content(compress_content)
                    if not content:
                        continue
                    messages.append(
                        ChatMessage(
                            session_id=username,
                            session_name=titles.get(username, username),
                            is_group=username.endswith("@chatroom"),
                            sender=_clean_sender(source, real_sender_id),
                            create_time=datetime.fromtimestamp(int(create_time), tz=current.tzinfo),
                            content=content,
                        )
                    )

    messages.sort(key=lambda item: item.create_time)
    return messages


def limit_messages_for_ai(messages: list[ChatMessage], max_messages: int) -> list[ChatMessage]:
    if max_messages <= 0 or len(messages) <= max_messages:
        return messages
    return messages[-max_messages:]
