from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import platform
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .crypto import DatabaseFile, collect_db_files, group_salts, verify_enc_key
from .keys import dump_keys


ProgressFn = Callable[[str], None]

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
READABLE_PROTECTS = {0x02, 0x04, 0x08, 0x20, 0x40, 0x80}
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
CHUNK_SIZE = 16 * 1024 * 1024
OVERLAP_SIZE = 256


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_size_t),
        ("AllocationBase", ctypes.c_size_t),
        ("AllocationProtect", wt.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


if kernel32 is not None:
    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wt.BOOL
    kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wt.BOOL
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.VirtualQueryEx.argtypes = [
        wt.HANDLE,
        wt.LPCVOID,
        ctypes.POINTER(MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    kernel32.VirtualQueryEx.restype = ctypes.c_size_t
    kernel32.ReadProcessMemory.argtypes = [
        wt.HANDLE,
        wt.LPCVOID,
        wt.LPVOID,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.ReadProcessMemory.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str


@dataclass(frozen=True)
class FoundKey:
    salt: str
    enc_key: str
    pid: int
    address: int
    databases: list[str]


def require_windows() -> None:
    if os.name != "nt" or platform.system().lower() != "windows":
        raise RuntimeError("Extracting keys from the running WeChat process requires Windows")


def list_processes(process_name: str = "Weixin.exe") -> list[ProcessInfo]:
    require_windows()
    assert kernel32 is not None

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        processes: list[ProcessInfo] = []
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return processes
        while True:
            name = entry.szExeFile
            if name.lower() == process_name.lower():
                processes.append(ProcessInfo(int(entry.th32ProcessID), name))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return processes
    finally:
        kernel32.CloseHandle(snapshot)


def open_process(pid: int) -> int:
    assert kernel32 is not None
    handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def enum_readable_regions(handle: int) -> list[tuple[int, int]]:
    assert kernel32 is not None
    regions: list[tuple[int, int]] = []
    address = 0
    mbi = MEMORY_BASIC_INFORMATION()
    max_address = 0x7FFF_FFFF_FFFF

    while address < max_address:
        size = kernel32.VirtualQueryEx(
            handle,
            ctypes.c_void_p(address),
            ctypes.byref(mbi),
            ctypes.sizeof(mbi),
        )
        if not size:
            break

        protect = int(mbi.Protect)
        base = int(mbi.BaseAddress)
        region_size = int(mbi.RegionSize)
        base_protect = protect & 0xFF
        readable = (
            int(mbi.State) == MEM_COMMIT
            and base_protect in READABLE_PROTECTS
            and not (protect & PAGE_GUARD)
            and base_protect != PAGE_NOACCESS
            and region_size > 0
        )
        if readable:
            regions.append((base, region_size))

        next_address = base + region_size
        if next_address <= address:
            break
        address = next_address

    return regions


def read_memory(handle: int, address: int, size: int) -> bytes | None:
    assert kernel32 is not None
    buffer = ctypes.create_string_buffer(size)
    bytes_read = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(
        handle,
        ctypes.c_void_p(address),
        buffer,
        size,
        ctypes.byref(bytes_read),
    )
    if not ok or bytes_read.value == 0:
        return None
    return buffer.raw[: bytes_read.value]


def iter_region_chunks(handle: int, base: int, size: int):
    offset = 0
    previous_tail = b""
    while offset < size:
        requested = min(CHUNK_SIZE, size - offset)
        chunk = read_memory(handle, base + offset, requested)
        if chunk:
            data = previous_tail + chunk
            data_base = base + offset - len(previous_tail)
            yield data_base, data
            previous_tail = data[-OVERLAP_SIZE:]
        else:
            previous_tail = b""
        offset += requested


def _try_candidate(
    enc_key_hex: str,
    salt_hex: str,
    db_files: list[DatabaseFile],
    remaining_salts: set[str],
) -> bool:
    if salt_hex not in remaining_salts:
        return False
    enc_key = bytes.fromhex(enc_key_hex)
    return any(db.salt == salt_hex and verify_enc_key(enc_key, db.page1) for db in db_files)


def scan_memory_block(
    data: bytes,
    base_addr: int,
    pid: int,
    db_files: list[DatabaseFile],
    salt_to_dbs: dict[str, list[str]],
    found: dict[str, FoundKey],
    remaining_salts: set[str],
    hex_re: re.Pattern[bytes],
    progress: ProgressFn | None = None,
) -> int:
    matches = 0
    for match in hex_re.finditer(data):
        matches += 1
        hex_str = match.group(1).decode("ascii")
        address = base_addr + match.start()
        candidates: list[tuple[str, str]] = []

        if len(hex_str) == 64:
            candidates.extend((hex_str, db.salt) for db in db_files if db.salt in remaining_salts)
        elif len(hex_str) == 96:
            candidates.append((hex_str[:64], hex_str[64:]))
        elif len(hex_str) > 96 and len(hex_str) % 2 == 0:
            candidates.append((hex_str[:64], hex_str[-32:]))

        for enc_key_hex, salt_hex in candidates:
            if _try_candidate(enc_key_hex, salt_hex, db_files, remaining_salts):
                found[salt_hex] = FoundKey(
                    salt=salt_hex,
                    enc_key=enc_key_hex,
                    pid=pid,
                    address=address,
                    databases=salt_to_dbs[salt_hex],
                )
                remaining_salts.discard(salt_hex)
                if progress:
                    progress(f"Found key for salt {salt_hex}: {', '.join(salt_to_dbs[salt_hex])}")
                break
    return matches


def cross_verify_keys(
    db_files: list[DatabaseFile],
    salt_to_dbs: dict[str, list[str]],
    found: dict[str, FoundKey],
) -> None:
    missing_salts = set(salt_to_dbs) - set(found)
    for salt_hex in list(missing_salts):
        db_page = next((db.page1 for db in db_files if db.salt == salt_hex), None)
        if db_page is None:
            continue
        for known in list(found.values()):
            if verify_enc_key(bytes.fromhex(known.enc_key), db_page):
                found[salt_hex] = FoundKey(
                    salt=salt_hex,
                    enc_key=known.enc_key,
                    pid=known.pid,
                    address=known.address,
                    databases=salt_to_dbs[salt_hex],
                )
                break


def build_key_map(db_files: list[DatabaseFile], found: dict[str, FoundKey], db_dir: Path) -> dict:
    result: dict = {"_db_dir": str(db_dir)}
    for db in db_files:
        item = found.get(db.salt)
        if item:
            result[db.rel_path] = {
                "enc_key": item.enc_key,
                "salt": db.salt,
                "size_mb": round(db.size / 1024 / 1024, 1),
                "pid": item.pid,
                "address": f"0x{item.address:016X}",
            }
    return result


def extract_keys(
    db_dir: str | os.PathLike[str],
    *,
    output: str | os.PathLike[str] | None = None,
    process_name: str = "Weixin.exe",
    progress: ProgressFn | None = None,
) -> dict:
    require_windows()
    assert kernel32 is not None

    base = Path(db_dir)
    db_files = collect_db_files(base)
    if not db_files:
        raise RuntimeError(f"No .db files found under {base}")

    salt_to_dbs = group_salts(db_files)
    remaining_salts = set(salt_to_dbs)
    found: dict[str, FoundKey] = {}
    hex_re = re.compile(rb"x'([0-9a-fA-F]{64,192})'")

    processes = list_processes(process_name)
    if not processes:
        raise RuntimeError(f"{process_name} is not running")

    for process in processes:
        if progress:
            progress(f"Scanning {process.name} PID={process.pid}")
        try:
            handle = open_process(process.pid)
        except OSError as exc:
            if progress:
                progress(f"Cannot open PID={process.pid}: {exc}")
            continue

        try:
            for base_addr, size in enum_readable_regions(handle):
                for chunk_base, chunk in iter_region_chunks(handle, base_addr, size):
                    scan_memory_block(
                        chunk,
                        chunk_base,
                        process.pid,
                        db_files,
                        salt_to_dbs,
                        found,
                        remaining_salts,
                        hex_re,
                        progress,
                    )
                    if not remaining_salts:
                        break
                if not remaining_salts:
                    break
        finally:
            kernel32.CloseHandle(handle)

        if not remaining_salts:
            break

    cross_verify_keys(db_files, salt_to_dbs, found)
    result = build_key_map(db_files, found, base)
    if len(result) == 1:
        raise RuntimeError("No keys were extracted from the WeChat process")

    if output:
        dump_keys(result, output)

    return result
