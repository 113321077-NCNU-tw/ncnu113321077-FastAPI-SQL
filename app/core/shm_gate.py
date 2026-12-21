"""跨 Worker 共享記憶體 Seqlock 閘道與版本中樞（Zero-IPC Cross-Worker Hub）。

設計重點：
1. Lock-free Seqlock 讀取：Uvicorn 8 個 worker 讀取價格門檻與快取版本標籤（auction/bids/comments/list）
   不經 IPC、不鎖互斥鎖，延遲 < 1 µs。
2. 命名互斥鎖寫入（Windows Named Mutex / pthread Fallback）：僅在出價寫入、留言、開關閉拍賣時更新槽位。
3. 所有價格、出價數、延標次數與版本號皆單調遞增，杜絕多 worker 讀到舊快取或舊價格。
"""
from __future__ import annotations

import atexit
import contextlib
import ctypes
import logging
import os
import struct
import threading
import time
from multiprocessing import shared_memory
from typing import Iterator

from .config import settings

log = logging.getLogger("app.shm_gate")

SHM_MAGIC = 0x4155435447415445
HEADER_SIZE = 64
SLOTS = 4096
SLOT_SIZE = 160
COMPAT_OFFSET = HEADER_SIZE + SLOTS * SLOT_SIZE
COMPAT_SLOTS = 512
COMPAT_SLOT_SIZE = 4096
COMPAT_HDR_SIZE = 32
COMPAT_MAX_PAYLOAD = COMPAT_SLOT_SIZE - COMPAT_HDR_SIZE
_COMPAT_PROBE = 4
_COMPAT_HDR = struct.Struct("<QII16s")
assert _COMPAT_HDR.size == COMPAT_HDR_SIZE
SHM_TOTAL_SIZE = COMPAT_OFFSET + COMPAT_SLOTS * COMPAT_SLOT_SIZE
_MAX_PROBE = 8

_HEADER_STRUCT = struct.Struct("<QQQQ")
_U64_STRUCT = struct.Struct("<Q")
_SLOT_STRUCT = struct.Struct("<QiiiiqqqqqiiiiQQB3x32s28x")

assert _HEADER_STRUCT.size <= HEADER_SIZE
assert _SLOT_STRUCT.size == SLOT_SIZE

FLAG_VALID = 1
FLAG_ACTIVE = 2
FLAG_PAUSED = 4
FLAG_TEST = 8

if os.name == "nt":
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _k32.ReleaseMutex.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_ABANDONED = 0x00000080


def create_shared_gate(name: str) -> shared_memory.SharedMemory:
    """父進程建立並初始化共享記憶體區塊，回傳 handle 供結束時關閉與 unlink。"""
    shm = shared_memory.SharedMemory(name=name, create=True, size=SHM_TOTAL_SIZE)
    shm.buf[:SHM_TOTAL_SIZE] = b"\x00" * SHM_TOTAL_SIZE
    _HEADER_STRUCT.pack_into(shm.buf, 0, SHM_MAGIC, 0, 0, 0)
    return shm


class SharedGateHub:
    """Attach 至既有的 SharedMemory，提供 lock-free 讀取與 mutex 序列化寫入。"""

    def __init__(self, name: str) -> None:
        self._name = name
        self._shm = shared_memory.SharedMemory(name=name, create=False)
        self._closed = False
        magic = _U64_STRUCT.unpack_from(self._shm.buf, 0)[0]
        if magic != SHM_MAGIC:
            self._shm.close()
            raise RuntimeError(f"SharedMemory {name!r} magic mismatch: {magic:#x}")
        self._win_mutex = None
        self._py_lock: threading.Lock | None = None
        if os.name == "nt":
            mtx_name = f"Local\\{name}_mtx"
            handle = _k32.CreateMutexW(None, False, mtx_name)
            if not handle:
                err = ctypes.get_last_error()
                self._shm.close()
                raise OSError(err, f"CreateMutexW({mtx_name}) failed")
            self._win_mutex = handle
        else:
            self._py_lock = threading.Lock()
        atexit.register(self.close)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._shm.close()
        except Exception:  # noqa: BLE001
            pass
        if os.name == "nt" and self._win_mutex:
            try:
                _k32.CloseHandle(self._win_mutex)
            except Exception:  # noqa: BLE001
                pass
            self._win_mutex = None

    @contextlib.contextmanager
    def _mutex_guard(self) -> Iterator[None]:
        if self._closed:
            raise RuntimeError("SharedGateHub is closed")
        if os.name == "nt" and self._win_mutex is not None:
            rc = _k32.WaitForSingleObject(self._win_mutex, 5000)
            if rc not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                raise TimeoutError(f"SharedGateHub mutex WaitForSingleObject rc={rc}")
            try:
                yield
            finally:
                _k32.ReleaseMutex(self._win_mutex)
        elif self._py_lock is not None:
            with self._py_lock:
                yield
        else:
            yield

    # ---------------- Lock-Free Readers ----------------
    def get_list_version(self) -> int:
        if self._closed:
            return 0
        return int(_U64_STRUCT.unpack_from(self._shm.buf, 8)[0])

    def get_global_comment_version(self) -> int:
        if self._closed:
            return 0
        return int(_U64_STRUCT.unpack_from(self._shm.buf, 16)[0])

    def get_global_image_version(self) -> int:
        if self._closed:
            return 0
        return int(_U64_STRUCT.unpack_from(self._shm.buf, 24)[0])

    def _read_slot_raw(self, off: int) -> tuple | None:
        buf = self._shm.buf
        for _ in range(4):
            seq1 = _U64_STRUCT.unpack_from(buf, off)[0]
            if seq1 & 1:
                continue
            unpacked = _SLOT_STRUCT.unpack_from(buf, off)
            seq2 = _U64_STRUCT.unpack_from(buf, off)[0]
            if seq1 == seq2:
                return unpacked
        return None

    def read_slot(self, aid: int) -> dict | None:
        if self._closed or aid <= 0:
            return None
        base = aid % SLOTS
        for step in range(_MAX_PROBE):
            off = HEADER_SIZE + ((base + step) % SLOTS) * SLOT_SIZE
            unpacked = self._read_slot_raw(off)
            if unpacked is None:
                return None
            slot_aid = unpacked[1]
            if slot_aid == 0:
                return None
            if slot_aid == aid:
                (
                    _seq,
                    s_aid,
                    seller_id,
                    start_price,
                    bid_increment,
                    current_price,
                    bid_count,
                    end_time_ms,
                    last_bid_ms,
                    win_start_ms,
                    win_base_price,
                    extend_count,
                    comment_ver,
                    meta_ver,
                    updated_at_ms,
                    _reserved,
                    flags,
                    end_iso_raw,
                ) = unpacked
                return {
                    "aid": int(s_aid),
                    "seller_id": int(seller_id),
                    "start_price": int(start_price),
                    "bid_increment": int(bid_increment),
                    "current_price": int(current_price) if current_price >= 0 else None,
                    "bid_count": int(bid_count),
                    "end_time_ms": int(end_time_ms),
                    "last_bid_ms": int(last_bid_ms),
                    "win_start_ms": int(win_start_ms),
                    "win_base_price": int(win_base_price) if win_base_price >= 0 else None,
                    "extend_count": int(extend_count),
                    "comment_ver": int(comment_ver),
                    "meta_ver": int(meta_ver),
                    "updated_at_ms": int(updated_at_ms),
                    "valid": bool(flags & FLAG_VALID),
                    "is_active": bool(flags & FLAG_ACTIVE),
                    "bidding_paused": bool(flags & FLAG_PAUSED),
                    "is_test": bool(flags & FLAG_TEST),
                    "end_time_iso": end_iso_raw.rstrip(b"\x00").decode("ascii", errors="replace"),
                }
        return None

    def get_versions(self, aid: int) -> tuple[int, int, int]:
        slot = self.read_slot(aid)
        if slot is None:
            return (0, 0, 0)
        return (slot["bid_count"], slot["comment_ver"], slot["meta_ver"])

    # ---------------- Mutex-Serialized Writers ----------------
    def _find_or_alloc_slot_locked(self, aid: int) -> tuple[int, tuple | None]:
        buf = self._shm.buf
        base = aid % SLOTS
        victim_off = HEADER_SIZE + base * SLOT_SIZE
        victim_upd = None
        for step in range(_MAX_PROBE):
            off = HEADER_SIZE + ((base + step) % SLOTS) * SLOT_SIZE
            unpacked = _SLOT_STRUCT.unpack_from(buf, off)
            slot_aid = unpacked[1]
            if slot_aid == aid:
                return off, unpacked
            if slot_aid == 0:
                return off, None
            upd = unpacked[14]
            if victim_upd is None or upd < victim_upd:
                victim_upd = upd
                victim_off = off
        return victim_off, None

    def _write_slot_seqlock(self, off: int, cur_seq: int, *fields) -> None:
        buf = self._shm.buf
        odd_seq = cur_seq + 1
        even_seq = cur_seq + 2
        _U64_STRUCT.pack_into(buf, off, odd_seq)
        _SLOT_STRUCT.pack_into(buf, off, odd_seq, *fields)
        _U64_STRUCT.pack_into(buf, off, even_seq)

    def upsert_slot(
        self,
        *,
        aid: int,
        seller_id: int,
        start_price: int,
        bid_increment: int,
        current_price: int | None,
        bid_count: int,
        end_time_ms: int,
        last_bid_ms: int | None,
        win_start_ms: int | None,
        win_base_price: int | None,
        extend_count: int,
        is_active: bool,
        bidding_paused: bool,
        is_test: bool,
        end_time_iso: str,
        bump_meta: bool = False,
    ) -> None:
        if self._closed or aid <= 0:
            return
        in_cp = int(current_price) if current_price is not None else -1
        in_bc = int(bid_count)
        in_end_ms = int(end_time_ms)
        in_last_ms = int(last_bid_ms) if last_bid_ms else 0
        in_ws_ms = int(win_start_ms) if win_start_ms else 0
        in_wb = int(win_base_price) if win_base_price is not None else -1
        in_ext = int(extend_count)
        in_iso_bytes = end_time_iso.encode("ascii", errors="ignore")[:32]
        now_ms = int(time.time() * 1000)

        flags = FLAG_VALID
        if is_active:
            flags |= FLAG_ACTIVE
        if bidding_paused:
            flags |= FLAG_PAUSED
        if is_test:
            flags |= FLAG_TEST

        with self._mutex_guard():
            off, old = self._find_or_alloc_slot_locked(aid)
            if old is not None:
                cur_seq = int(old[0])
                old_cp = int(old[5])
                old_bc = int(old[6])
                old_end_ms = int(old[7])
                old_last_ms = int(old[8])
                old_ws_ms = int(old[9])
                old_wb = int(old[10])
                old_ext = int(old[11])
                comment_ver = int(old[12])
                meta_ver = int(old[13]) + (1 if bump_meta else 0)
                old_valid = bool(old[16] & FLAG_VALID)
                old_iso_bytes = old[17]

                if old_cp > in_cp and old_cp >= 0:
                    final_cp = old_cp
                    final_last_ms = old_last_ms
                    final_ws_ms = old_ws_ms
                    final_wb = old_wb
                elif old_cp == in_cp and old_cp >= 0:
                    final_cp = old_cp
                    final_last_ms = old_last_ms if old_last_ms > 0 else in_last_ms
                    final_ws_ms = old_ws_ms if old_ws_ms > 0 else in_ws_ms
                    final_wb = old_wb if old_wb >= 0 else in_wb
                else:
                    final_cp = in_cp
                    final_last_ms = in_last_ms if in_last_ms > 0 else old_last_ms
                    final_ws_ms = in_ws_ms if in_ws_ms > 0 else old_ws_ms
                    final_wb = in_wb if in_wb >= 0 else old_wb

                final_bc = max(old_bc, in_bc)
                final_ext = max(old_ext, in_ext)
                if old_valid and old_end_ms > in_end_ms and is_active:
                    final_end_ms = old_end_ms
                    final_iso_bytes = old_iso_bytes
                else:
                    final_end_ms = in_end_ms
                    final_iso_bytes = in_iso_bytes
            else:
                cur_seq = int(_U64_STRUCT.unpack_from(self._shm.buf, off)[0])
                final_cp = in_cp
                final_bc = in_bc
                final_end_ms = in_end_ms
                final_last_ms = in_last_ms
                final_ws_ms = in_ws_ms
                final_wb = in_wb
                final_ext = in_ext
                final_iso_bytes = in_iso_bytes
                comment_ver = 0
                meta_ver = 1 if bump_meta else 0

            self._write_slot_seqlock(
                off,
                cur_seq,
                int(aid),
                int(seller_id),
                int(start_price),
                int(bid_increment),
                final_cp,
                final_bc,
                final_end_ms,
                final_last_ms,
                final_ws_ms,
                final_wb,
                final_ext,
                comment_ver,
                meta_ver,
                now_ms,
                0,
                flags,
                final_iso_bytes,
            )

    def invalidate_auction(self, aid: int, bump_list: bool = True) -> None:
        if self._closed or aid <= 0:
            return
        now_ms = int(time.time() * 1000)
        with self._mutex_guard():
            off, old = self._find_or_alloc_slot_locked(aid)
            if old is not None:
                cur_seq = int(old[0])
                new_flags = int(old[16]) & ~FLAG_VALID
                self._write_slot_seqlock(
                    off,
                    cur_seq,
                    int(aid),
                    int(old[2]),
                    int(old[3]),
                    int(old[4]),
                    int(old[5]),
                    int(old[6]),
                    int(old[7]),
                    int(old[8]),
                    int(old[9]),
                    int(old[10]),
                    int(old[11]),
                    int(old[12]),
                    int(old[13]) + 1,
                    now_ms,
                    int(old[15]),
                    new_flags,
                    old[17],
                )
            else:
                cur_seq = int(_U64_STRUCT.unpack_from(self._shm.buf, off)[0])
                self._write_slot_seqlock(
                    off,
                    cur_seq,
                    int(aid),
                    0,
                    0,
                    0,
                    -1,
                    0,
                    0,
                    0,
                    0,
                    -1,
                    0,
                    0,
                    1,
                    now_ms,
                    0,
                    0,
                    b"",
                )
            if bump_list:
                lv = _U64_STRUCT.unpack_from(self._shm.buf, 8)[0]
                _U64_STRUCT.pack_into(self._shm.buf, 8, lv + 1)

    def bump_comment_version(self, aid: int) -> None:
        if self._closed or aid <= 0:
            return
        now_ms = int(time.time() * 1000)
        with self._mutex_guard():
            off, old = self._find_or_alloc_slot_locked(aid)
            if old is not None:
                cur_seq = int(old[0])
                self._write_slot_seqlock(
                    off,
                    cur_seq,
                    int(aid),
                    int(old[2]),
                    int(old[3]),
                    int(old[4]),
                    int(old[5]),
                    int(old[6]),
                    int(old[7]),
                    int(old[8]),
                    int(old[9]),
                    int(old[10]),
                    int(old[11]),
                    int(old[12]) + 1,
                    int(old[13]) + 1,
                    int(old[14]),
                    int(old[15]),
                    int(old[16]),
                    old[17],
                )
            else:
                cur_seq = int(_U64_STRUCT.unpack_from(self._shm.buf, off)[0])
                self._write_slot_seqlock(
                    off,
                    cur_seq,
                    int(aid),
                    0,
                    0,
                    0,
                    -1,
                    0,
                    0,
                    0,
                    0,
                    -1,
                    0,
                    1,
                    1,
                    now_ms,
                    0,
                    0,
                    b"",
                )

    def bump_list_version(self) -> None:
        if self._closed:
            return
        with self._mutex_guard():
            lv = _U64_STRUCT.unpack_from(self._shm.buf, 8)[0]
            _U64_STRUCT.pack_into(self._shm.buf, 8, lv + 1)

    def bump_global_comment_version(self) -> None:
        if self._closed:
            return
        with self._mutex_guard():
            gv = _U64_STRUCT.unpack_from(self._shm.buf, 16)[0]
            _U64_STRUCT.pack_into(self._shm.buf, 16, gv + 1)

    def bump_global_image_version(self) -> None:
        if self._closed:
            return
        with self._mutex_guard():
            gv = _U64_STRUCT.unpack_from(self._shm.buf, 24)[0]
            _U64_STRUCT.pack_into(self._shm.buf, 24, gv + 1)

    def read_compat(self, key_digest: bytes) -> bytes | None:
        if self._closed or len(key_digest) != 16:
            return None
        buf = self._shm.buf
        base = int.from_bytes(key_digest[:4], "little") & (COMPAT_SLOTS - 1)
        for p in range(_COMPAT_PROBE):
            off = COMPAT_OFFSET + ((base + p) & (COMPAT_SLOTS - 1)) * COMPAT_SLOT_SIZE
            for _ in range(4):
                seq1 = _U64_STRUCT.unpack_from(buf, off)[0]
                if seq1 == 0:
                    return None
                if seq1 & 1:
                    continue
                seq_hdr, _ver, data_len, digest = _COMPAT_HDR.unpack_from(buf, off)
                if digest != key_digest:
                    break
                if data_len == 0 or data_len > COMPAT_MAX_PAYLOAD:
                    return None
                payload = bytes(buf[off + COMPAT_HDR_SIZE : off + COMPAT_HDR_SIZE + data_len])
                seq2 = _U64_STRUCT.unpack_from(buf, off)[0]
                if seq1 == seq2 == seq_hdr:
                    return payload
        return None

    def write_compat(self, key_digest: bytes, payload: bytes) -> bool:
        if self._closed or len(key_digest) != 16 or not (1 <= len(payload) <= COMPAT_MAX_PAYLOAD):
            return False
        with self._mutex_guard():
            buf = self._shm.buf
            base = int.from_bytes(key_digest[:4], "little") & (COMPAT_SLOTS - 1)
            target_off = COMPAT_OFFSET + base * COMPAT_SLOT_SIZE
            for p in range(_COMPAT_PROBE):
                off = COMPAT_OFFSET + ((base + p) & (COMPAT_SLOTS - 1)) * COMPAT_SLOT_SIZE
                seq, _ver, _data_len, digest = _COMPAT_HDR.unpack_from(buf, off)
                if seq == 0 or digest == key_digest:
                    target_off = off
                    break
            seq = _U64_STRUCT.unpack_from(buf, target_off)[0]
            odd_seq = seq + 1 if (seq & 1) == 0 else seq
            _U64_STRUCT.pack_into(buf, target_off, odd_seq)
            _COMPAT_HDR.pack_into(buf, target_off, odd_seq, 1, len(payload), key_digest)
            buf[target_off + COMPAT_HDR_SIZE : target_off + COMPAT_HDR_SIZE + len(payload)] = payload
            _U64_STRUCT.pack_into(buf, target_off, odd_seq + 1)
            return True


shm_hub: SharedGateHub | None = None
if settings.BID_GATE_SHM_NAME:
    try:
        shm_hub = SharedGateHub(settings.BID_GATE_SHM_NAME)
    except Exception as _exc:  # noqa: BLE001
        log.warning("Failed to attach SharedGateHub %r: %s", settings.BID_GATE_SHM_NAME, _exc)
        shm_hub = None
