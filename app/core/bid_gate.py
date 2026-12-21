"""單調最高標價快速閘道 + 群組提交失標批次記錄器（Group Commit）。

設計原則：
1. 單調下界安全（Monotonic Lower-Bound）：記憶體僅記錄已觀測到的單調遞增 CurrenPrice 及其跳漲視窗；
   若輸入金額已確定低於 CurrentPrice + BidIncrement（且仍在安全結標邊界內、商品 Active 未暫停），
   直接不鎖 dbo.Auction 並透過 GroupCommitFailureBatcher 合併多請求於單一 DB 交易寫入 BidFailureLog。
2. 所有合法高價出價或截標邊界（距 EndTime <= 200ms）仍 100% 進入 sp_PlaceBid 取得 UPDLOCK, HOLDLOCK 仲裁。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import threading
import time
from dataclasses import dataclass
from typing import Any
from weakref import WeakKeyDictionary

from fastapi.concurrency import run_in_threadpool

from .db import call_sp
from .shm_gate import shm_hub


def _parse_iso_utc(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, datetime.datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return 0.0
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            return 0.0
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    return 0.0


@dataclass
class GateEntry:
    aid: int
    seller_id: int
    is_test: bool
    status: str
    bidding_paused: bool
    start_price: int
    bid_increment: int
    current_price: int | None
    bid_count: int
    end_time_iso: str
    end_time_ts: float
    extend_count: int
    last_bid_ts: float | None
    window_base_price: int | None
    window_start_ts: float | None
    seeded_at: float


class AuctionPriceGate:
    """Thread-safe monotonic price lower-bound gate keyed by AuctionID (synced via SharedGateHub)."""

    def __init__(self, ttl_sec: float = 120.0) -> None:
        self._ttl_sec = ttl_sec
        self._entries: dict[int, GateEntry] = {}
        self._lock = threading.Lock()

    def _entry_to_shm(self, entry: GateEntry, bump_meta: bool = False) -> None:
        if shm_hub is None:
            return
        shm_hub.upsert_slot(
            aid=entry.aid,
            seller_id=entry.seller_id,
            start_price=entry.start_price,
            bid_increment=entry.bid_increment,
            current_price=entry.current_price,
            bid_count=entry.bid_count,
            end_time_ms=int(entry.end_time_ts * 1000.0) if entry.end_time_ts > 0.0 else 0,
            last_bid_ms=int(entry.last_bid_ts * 1000.0) if entry.last_bid_ts else None,
            win_start_ms=int(entry.window_start_ts * 1000.0) if entry.window_start_ts else None,
            win_base_price=entry.window_base_price,
            extend_count=entry.extend_count,
            is_active=(entry.status == "Active"),
            bidding_paused=entry.bidding_paused,
            is_test=entry.is_test,
            end_time_iso=entry.end_time_iso,
            bump_meta=bump_meta,
        )

    def _hydrate_from_slot_locked(self, slot: dict) -> GateEntry:
        entry = GateEntry(
            aid=slot["aid"],
            seller_id=slot["seller_id"],
            is_test=slot["is_test"],
            status="Active" if slot["is_active"] else "Closed",
            bidding_paused=slot["bidding_paused"],
            start_price=slot["start_price"],
            bid_increment=slot["bid_increment"],
            current_price=slot["current_price"],
            bid_count=slot["bid_count"],
            end_time_iso=slot["end_time_iso"],
            end_time_ts=slot["end_time_ms"] / 1000.0 if slot["end_time_ms"] > 0 else 0.0,
            extend_count=slot["extend_count"],
            last_bid_ts=slot["last_bid_ms"] / 1000.0 if slot["last_bid_ms"] > 0 else None,
            window_base_price=slot["win_base_price"],
            window_start_ts=slot["win_start_ms"] / 1000.0 if slot["win_start_ms"] > 0 else None,
            seeded_at=time.monotonic(),
        )
        self._entries[entry.aid] = entry
        return entry

    def has(self, aid: int) -> bool:
        if shm_hub is not None:
            slot = shm_hub.read_slot(aid)
            return bool(slot and slot["valid"])
        with self._lock:
            return aid in self._entries

    def invalidate(self, aid: int) -> None:
        with self._lock:
            self._entries.pop(aid, None)
        if shm_hub is not None:
            shm_hub.invalidate_auction(aid, bump_list=True)

    def _seed_locked(self, meta: dict) -> GateEntry:
        aid = int(meta["aid"])
        now_mono = time.monotonic()
        meta_cur = int(meta["CurrentPrice"]) if meta.get("CurrentPrice") is not None else None
        meta_bid_count = int(meta.get("BidCount") or 0)
        meta_end_iso = str(meta.get("EndTime") or "")
        meta_end_ts = _parse_iso_utc(meta.get("EndTime"))
        meta_last_ts = _parse_iso_utc(meta.get("LastBidTime")) if meta.get("LastBidTime") else None
        meta_win_base = int(meta["WindowBasePrice"]) if meta.get("WindowBasePrice") is not None else None
        meta_win_start = _parse_iso_utc(meta.get("WindowStartTime")) if meta.get("WindowStartTime") else None

        existing = self._entries.get(aid)
        if existing is not None:
            existing.seller_id = int(meta["SellerID"])
            existing.is_test = bool(meta.get("IsTest"))
            existing.status = str(meta.get("Status") or "Active")
            existing.bidding_paused = bool(meta.get("BiddingPaused"))
            existing.start_price = int(meta["StartPrice"])
            existing.bid_increment = int(meta["BidIncrement"])
            if meta_cur is not None and (existing.current_price is None or meta_cur > existing.current_price):
                existing.current_price = meta_cur
                existing.bid_count = max(existing.bid_count, meta_bid_count)
                existing.last_bid_ts = meta_last_ts
                existing.window_base_price = meta_win_base
                existing.window_start_ts = meta_win_start
            if meta_end_ts >= existing.end_time_ts and meta_end_iso:
                existing.end_time_iso = meta_end_iso
                existing.end_time_ts = meta_end_ts
            existing.extend_count = max(existing.extend_count, int(meta.get("ExtendCount") or 0))
            existing.seeded_at = now_mono
            return existing

        entry = GateEntry(
            aid=aid,
            seller_id=int(meta["SellerID"]),
            is_test=bool(meta.get("IsTest")),
            status=str(meta.get("Status") or "Active"),
            bidding_paused=bool(meta.get("BiddingPaused")),
            start_price=int(meta["StartPrice"]),
            bid_increment=int(meta["BidIncrement"]),
            current_price=meta_cur,
            bid_count=meta_bid_count,
            end_time_iso=meta_end_iso,
            end_time_ts=meta_end_ts,
            extend_count=int(meta.get("ExtendCount") or 0),
            last_bid_ts=meta_last_ts,
            window_base_price=meta_win_base,
            window_start_ts=meta_win_start,
            seeded_at=now_mono,
        )
        self._entries[aid] = entry
        return entry

    def seed_from_meta(self, meta: dict, bump_meta: bool = False) -> None:
        with self._lock:
            entry = self._seed_locked(meta)
        self._entry_to_shm(entry, bump_meta=bump_meta)

    def on_bid_accepted(self, aid: int, row: dict, meta: dict | None = None) -> None:
        now = time.time()
        now_mono = time.monotonic()
        pre_slot = shm_hub.read_slot(aid) if (meta is None and shm_hub is not None) else None
        with self._lock:
            if meta is not None:
                entry = self._seed_locked(meta)
            else:
                entry = self._entries.get(aid)
                if entry is None and pre_slot is not None and pre_slot["valid"]:
                    entry = self._hydrate_from_slot_locked(pre_slot)
            if entry is None:
                return
            new_price = int(row["CurrentPrice"])
            if entry.current_price is None or new_price > entry.current_price:
                if entry.window_start_ts is None or (now - entry.window_start_ts) * 1000.0 > 2000.0:
                    entry.window_start_ts = now
                    entry.window_base_price = entry.current_price if entry.current_price is not None else entry.start_price
                entry.current_price = new_price
                entry.last_bid_ts = now
            if row.get("BidCount") is not None:
                entry.bid_count = max(entry.bid_count, int(row["BidCount"]))
            if row.get("EndTime"):
                end_iso = str(row["EndTime"])
                end_ts = _parse_iso_utc(end_iso)
                if end_ts >= entry.end_time_ts:
                    entry.end_time_iso = end_iso
                    entry.end_time_ts = end_ts
            if row.get("Extended"):
                entry.extend_count += 1
            entry.seeded_at = now_mono
        self._entry_to_shm(entry, bump_meta=True)

    def on_bid_rejected(self, aid: int, row: dict, meta: dict | None = None) -> None:
        now = time.time()
        now_mono = time.monotonic()
        pre_slot = shm_hub.read_slot(aid) if (meta is None and shm_hub is not None) else None
        with self._lock:
            if meta is not None:
                entry = self._seed_locked(meta)
            else:
                entry = self._entries.get(aid)
                if entry is None and pre_slot is not None and pre_slot["valid"]:
                    entry = self._hydrate_from_slot_locked(pre_slot)
            if entry is None:
                return
            cur = row.get("CurrentPrice")
            if cur is not None:
                cur_int = int(cur)
                if entry.current_price is None or cur_int >= entry.current_price:
                    entry.current_price = cur_int
                    if row.get("PrevBidDeltaMs") is not None:
                        entry.last_bid_ts = now - int(row["PrevBidDeltaMs"]) / 1000.0
                    if row.get("PriceJumpAmount") is not None:
                        entry.window_base_price = cur_int - int(row["PriceJumpAmount"])
                        if entry.window_start_ts is None:
                            entry.window_start_ts = entry.last_bid_ts or now
            if row.get("BidIncrement") is not None:
                entry.bid_increment = int(row["BidIncrement"])
            if row.get("BidCount") is not None:
                entry.bid_count = max(entry.bid_count, int(row["BidCount"]))
            if row.get("EndTime"):
                end_iso = str(row["EndTime"])
                end_ts = _parse_iso_utc(end_iso)
                if end_ts >= entry.end_time_ts:
                    entry.end_time_iso = end_iso
                    entry.end_time_ts = end_ts
            if row.get("ExtendCount") is not None:
                entry.extend_count = max(entry.extend_count, int(row["ExtendCount"]))
            if row.get("Status"):
                entry.status = str(row["Status"])
            entry.seeded_at = now_mono
        self._entry_to_shm(entry, bump_meta=False)

    @staticmethod
    def _build_reject_payload(
        *,
        aid: int,
        bidder_id: int,
        amount: int,
        cur_price: int,
        inc: int,
        min_next_bid: int,
        bid_count: int,
        end_time_iso: str,
        extend_count: int,
        status: str,
        prev_bid_delta_ms: int | None,
        price_jump_amount: int,
    ) -> dict:
        is_rapid = (
            prev_bid_delta_ms is not None
            and prev_bid_delta_ms <= 2000
            and (
                price_jump_amount >= inc * 5
                or (cur_price - price_jump_amount > 0 and price_jump_amount * 5 >= (cur_price - price_jump_amount))
                or (cur_price - amount >= inc * 5)
            )
        )
        if is_rapid:
            message = (
                f"有人於 {prev_bid_delta_ms} ms 前大幅加價至 {cur_price} 元"
                f"（跳漲 {price_jump_amount} 元），您的出價 {amount} 元未達最低門檻，"
                f"本次競標失敗，出價需至少 {min_next_bid} 元"
            )
        else:
            message = (
                f"出價需至少 {min_next_bid} 元"
                f"（目前最高 {cur_price} 元，可能已被其他人超越），本次競標失敗"
            )

        return {
            "item": {
                "aid": aid,
                "mid": bidder_id,
                "attempt": amount,
                "cur": cur_price,
                "min": min_next_bid,
                "delta": prev_bid_delta_ms,
                "jump": price_jump_amount,
                "rapid": 1 if is_rapid else 0,
                "reason": message,
            },
            "is_rapid": is_rapid,
            "prev_bid_delta_ms": prev_bid_delta_ms,
            "price_jump_amount": price_jump_amount,
            "attempt_amount": amount,
            "message": message,
            "latest_auction": {
                "AuctionID": aid,
                "CurrentPrice": cur_price,
                "MinNextBid": min_next_bid,
                "BidIncrement": inc,
                "BidCount": bid_count,
                "EndTime": end_time_iso,
                "ExtendCount": extend_count,
                "Status": status,
            },
        }

    def check_fast_reject(self, aid: int, bidder_id: int, is_admin: bool, amount: int) -> dict | None:
        now = time.time()
        if shm_hub is not None:
            slot = shm_hub.read_slot(aid)
            if slot is None or not slot["valid"]:
                return None
            now_ms = int(now * 1000.0)
            if now_ms - slot["updated_at_ms"] >= int(self._ttl_sec * 1000.0):
                return None
            if not slot["is_active"] or slot["end_time_ms"] <= 0 or now_ms >= slot["end_time_ms"] - 200:
                return None
            if slot["is_test"] and not is_admin:
                return None
            if slot["bidding_paused"]:
                return {"paused": True, "message": "此商品已暫停競標服務"}
            if slot["seller_id"] == bidder_id:
                return None
            cur_price = slot["current_price"]
            if cur_price is None:
                return None
            inc = slot["bid_increment"]
            min_next_bid = cur_price + inc
            if amount >= min_next_bid:
                return None
            last_bid_ms = slot["last_bid_ms"]
            prev_bid_delta_ms = max(0, now_ms - last_bid_ms) if last_bid_ms > 0 else None
            win_start_ms = slot["win_start_ms"]
            win_base = slot["win_base_price"]
            if win_start_ms > 0 and (now_ms - win_start_ms) <= 2000 and win_base is not None:
                base_price = win_base
            else:
                base_price = cur_price
            price_jump_amount = max(0, cur_price - base_price)
            return self._build_reject_payload(
                aid=aid,
                bidder_id=bidder_id,
                amount=amount,
                cur_price=cur_price,
                inc=inc,
                min_next_bid=min_next_bid,
                bid_count=slot["bid_count"],
                end_time_iso=slot["end_time_iso"],
                extend_count=slot["extend_count"],
                status="Active",
                prev_bid_delta_ms=prev_bid_delta_ms,
                price_jump_amount=price_jump_amount,
            )

        now_mono = time.monotonic()
        with self._lock:
            entry = self._entries.get(aid)
            if entry is None or (now_mono - entry.seeded_at) >= self._ttl_sec:
                return None
            if entry.status != "Active" or entry.end_time_ts <= 0.0 or now >= entry.end_time_ts - 0.20:
                return None
            if entry.is_test and not is_admin:
                return None
            if entry.bidding_paused:
                return {"paused": True, "message": "此商品已暫停競標服務"}
            if entry.seller_id == bidder_id:
                return None
            if entry.current_price is None:
                return None
            min_next_bid = entry.current_price + entry.bid_increment
            if amount >= min_next_bid:
                return None

            cur_price = entry.current_price
            inc = entry.bid_increment
            prev_bid_delta_ms = (
                max(0, int((now - entry.last_bid_ts) * 1000.0)) if entry.last_bid_ts is not None else None
            )
            if (
                entry.window_start_ts is not None
                and (now - entry.window_start_ts) * 1000.0 <= 2000.0
                and entry.window_base_price is not None
            ):
                base_price = entry.window_base_price
            else:
                base_price = cur_price
            price_jump_amount = max(0, cur_price - base_price)
            bid_count = entry.bid_count
            end_time_iso = entry.end_time_iso
            extend_count = entry.extend_count
            status = entry.status

        return self._build_reject_payload(
            aid=aid,
            bidder_id=bidder_id,
            amount=amount,
            cur_price=cur_price,
            inc=inc,
            min_next_bid=min_next_bid,
            bid_count=bid_count,
            end_time_iso=end_time_iso,
            extend_count=extend_count,
            status=status,
            prev_bid_delta_ms=prev_bid_delta_ms,
            price_jump_amount=price_jump_amount,
        )


class _LoopBatchState:
    def __init__(self) -> None:
        self.pending: list[tuple[dict, asyncio.Future[tuple[int, int]]]] = []
        self.active_flushers: int = 0
        self.threshold_event: asyncio.Event = asyncio.Event()


class GroupCommitFailureBatcher:
    """Coalesce concurrent rejected bid logs on an event loop into event-driven SQL batches."""

    def __init__(
        self,
        flush_window_sec: float = 0.006,
        max_batch_size: int = 500,
        immediate_threshold: int = 40,
        max_concurrent_flushes: int = 1,
    ) -> None:
        self._flush_window_sec = flush_window_sec
        self._max_batch_size = max_batch_size
        self._immediate_threshold = immediate_threshold
        self._max_concurrent_flushes = max_concurrent_flushes
        self._states: WeakKeyDictionary[asyncio.AbstractEventLoop, _LoopBatchState] = WeakKeyDictionary()

    async def record_failure(self, item: dict) -> tuple[int, int]:
        loop = asyncio.get_running_loop()
        state = self._states.get(loop)
        if state is None:
            state = _LoopBatchState()
            self._states[loop] = state
        fut: asyncio.Future[tuple[int, int]] = loop.create_future()
        state.pending.append((item, fut))
        if len(state.pending) >= self._immediate_threshold:
            state.threshold_event.set()
        if state.active_flushers == 0 or (
            state.active_flushers < self._max_concurrent_flushes
            and len(state.pending) >= self._immediate_threshold
        ):
            state.active_flushers += 1
            loop.create_task(self._flush_loop(state))
        return await fut

    async def _flush_loop(self, state: _LoopBatchState) -> None:
        try:
            while state.pending:
                if len(state.pending) < self._immediate_threshold:
                    state.threshold_event.clear()
                    if len(state.pending) < self._immediate_threshold:
                        try:
                            await asyncio.wait_for(
                                state.threshold_event.wait(),
                                timeout=self._flush_window_sec,
                            )
                        except asyncio.TimeoutError:
                            pass
                chunk = state.pending[: self._max_batch_size]
                del state.pending[: self._max_batch_size]
                if len(state.pending) < self._immediate_threshold:
                    state.threshold_event.clear()
                if not chunk:
                    continue
                payload = []
                for idx, (item, _) in enumerate(chunk):
                    entry = dict(item)
                    entry["seq"] = idx
                    payload.append(entry)
                try:
                    rows = await run_in_threadpool(
                        call_sp,
                        "sp_RecordBidFailuresBatch",
                        ItemsJson=json.dumps(payload, ensure_ascii=False),
                    )
                    by_seq = {int(r["Seq"]): (int(r["FailureID"]), int(r["UserFailureCount"])) for r in rows}
                    for idx, (_, fut) in enumerate(chunk):
                        if not fut.done():
                            fut.set_result(by_seq.get(idx, (0, 1)))
                except Exception as exc:  # noqa: BLE001
                    for _, fut in chunk:
                        if not fut.done():
                            fut.set_exception(exc)
        finally:
            state.active_flushers -= 1
            if state.pending and state.active_flushers == 0:
                state.active_flushers += 1
                asyncio.get_running_loop().create_task(self._flush_loop(state))


bid_gate = AuctionPriceGate()
failure_batcher = GroupCommitFailureBatcher()
