from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .crypto import decrypt_databases
from .keys import load_keys
from .scanner import extract_keys


def _print(message: str) -> None:
    print(message, flush=True)


def cmd_keys(args: argparse.Namespace) -> int:
    keys = extract_keys(
        args.db_dir,
        output=args.output,
        process_name=args.process_name,
        progress=_print if args.verbose else None,
    )
    count = len([key for key in keys if not key.startswith("_")])
    _print(f"Extracted keys for {count} database(s)")
    if args.output:
        _print(f"Saved to {args.output}")
    return 0


def cmd_decrypt(args: argparse.Namespace) -> int:
    keys = load_keys(args.keys)
    results = decrypt_databases(
        args.db_dir,
        args.out_dir,
        keys,
        incremental=args.incremental,
        progress=_print if args.verbose else None,
    )
    ok = sum(1 for item in results if item.ok and item.reason != "skipped unchanged")
    skipped = sum(1 for item in results if item.reason == "skipped unchanged")
    failed = [item for item in results if not item.ok]
    _print(f"Decrypted: {ok}, skipped: {skipped}, failed: {len(failed)}")
    for item in failed:
        _print(f"FAILED {item.rel_path}: {item.reason}")
    return 1 if failed else 0


def cmd_all(args: argparse.Namespace) -> int:
    keys_path = Path(args.keys)
    keys = extract_keys(
        args.db_dir,
        output=keys_path,
        process_name=args.process_name,
        progress=_print if args.verbose else None,
    )
    results = decrypt_databases(
        args.db_dir,
        args.out_dir,
        keys,
        incremental=args.incremental,
        progress=_print if args.verbose else None,
    )
    ok = sum(1 for item in results if item.ok and item.reason != "skipped unchanged")
    skipped = sum(1 for item in results if item.reason == "skipped unchanged")
    failed = [item for item in results if not item.ok]
    _print(f"Keys saved to {keys_path}")
    _print(f"Decrypted: {ok}, skipped: {skipped}, failed: {len(failed)}")
    for item in failed:
        _print(f"FAILED {item.rel_path}: {item.reason}")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wechat-decrypt-core",
        description="WeChat 4.x database decryption and Windows key extraction.",
    )
    parser.add_argument("--version", action="version", version="wechat-decrypt-core 0.1.0")
    subparsers = parser.add_subparsers(dest="command", required=True)

    keys = subparsers.add_parser("keys", help="extract database keys from Weixin.exe memory")
    keys.add_argument("db_dir", help="WeChat db_storage directory")
    keys.add_argument("-o", "--output", default="all_keys.json", help="key JSON output path")
    keys.add_argument("--process-name", default="Weixin.exe", help="process image name")
    keys.add_argument("-v", "--verbose", action="store_true", help="print scan progress")
    keys.set_defaults(func=cmd_keys)

    decrypt = subparsers.add_parser("decrypt", help="decrypt databases using a key JSON file")
    decrypt.add_argument("db_dir", help="WeChat db_storage directory")
    decrypt.add_argument("out_dir", help="output directory for plaintext SQLite databases")
    decrypt.add_argument("-k", "--keys", default="all_keys.json", help="key JSON path")
    decrypt.add_argument("-i", "--incremental", action="store_true", help="skip unchanged outputs")
    decrypt.add_argument("-v", "--verbose", action="store_true", help="print progress")
    decrypt.set_defaults(func=cmd_decrypt)

    all_cmd = subparsers.add_parser("all", help="extract keys and decrypt databases")
    all_cmd.add_argument("db_dir", help="WeChat db_storage directory")
    all_cmd.add_argument("out_dir", help="output directory for plaintext SQLite databases")
    all_cmd.add_argument("-k", "--keys", default="all_keys.json", help="key JSON output path")
    all_cmd.add_argument("--process-name", default="Weixin.exe", help="process image name")
    all_cmd.add_argument("-i", "--incremental", action="store_true", help="skip unchanged outputs")
    all_cmd.add_argument("-v", "--verbose", action="store_true", help="print progress")
    all_cmd.set_defaults(func=cmd_all)

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
