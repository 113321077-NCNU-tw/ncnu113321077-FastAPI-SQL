"""截標底線與延標併發精準性驗證（透過真實 FastAPI HTTP 並發壓測 D1/D2/D3 情境）。"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_test_auction(
    client: httpx.Client,
    admin_token: str,
    *,
    title: str,
    start_price: int = 1000,
    bid_increment: int = 100,
    reserve_price: int | None = None,
    extend_window_sec: int = 2,
    extend_sec: int = 3,
    max_extend_count: int = 2,
) -> int:
    body = {
        "category_id": 13,
        "title": title,
        "item_condition": "LikeNew",
        "original_brand": "PerfTest",
        "original_model": "DEADLINE-1",
        "original_url": "https://example.com/deadline-test",
        "start_price": start_price,
        "bid_increment": bid_increment,
        "duration_minutes": 1,
        "extend_window_sec": extend_window_sec,
        "extend_sec": extend_sec,
        "max_extend_count": max_extend_count,
        "reserve_price": reserve_price,
        "specs": [{"key": "ram_type", "value": "DDR5"}, {"key": "ram_capacity_gb", "value": "32"}],
        "images": ["https://placehold.co/100x100/png"],
        "is_test": True,
        "bidding_paused": False,
    }
    r = client.post("/api/auctions", json=body, headers=_auth_headers(admin_token))
    assert r.status_code == 201, f"Create test auction failed: {r.status_code} {r.text}"
    return int(r.json()["AuctionID"])


def _set_timing(client: httpx.Client, admin_token: str, aid: int, ms_from_now: int) -> dict:
    r = client.post(
        f"/api/admin/auctions/{aid}/test-timing",
        json={"milliseconds_from_now": ms_from_now},
        headers=_auth_headers(admin_token),
    )
    assert r.status_code == 200, f"Set test timing failed: {r.status_code} {r.text}"
    return r.json()


def _get_snapshot(client: httpx.Client, admin_token: str, aid: int) -> dict:
    r = client.get(f"/api/admin/auctions/{aid}/deadline-snapshot", headers=_auth_headers(admin_token))
    assert r.status_code == 200, f"Get snapshot failed: {r.status_code} {r.text}"
    return r.json()


def run_d1_extension_and_close_race(base_url: str, admin_token: str, buyer_accounts: list[dict]) -> dict:
    """D1: 60 路出價併發跨過 2 次延標上限 + 8 路結標同時競爭。"""
    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        aid = _create_test_auction(
            admin_cli,
            admin_token,
            title="Perf D1 Anti-Sniping Cap Race",
            start_price=1000,
            bid_increment=100,
            extend_window_sec=2,
            extend_sec=3,
            max_extend_count=2,
        )
        _set_timing(admin_cli, admin_token, aid, 1800)

    lock = threading.Lock()
    stop_event = threading.Event()
    accepted: list[tuple[int, int, int]] = []  # (CurrentPrice, BidID, BuyerMemberID)
    unexpected: list[str] = []
    next_amount = {"val": 1100}

    def bidder_task(tid: int) -> None:
        acct = buyer_accounts[tid % len(buyer_accounts)]
        headers = _auth_headers(acct["token"])
        member_id = int(acct["member_id"])
        # Stagger batches so requests hit Ext #1 (~0.1s), Ext #2 (~1.4s), and final close (~4.4s)
        time.sleep((tid % 12) * 0.45)
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            deadline_guard = time.monotonic() + 7.5
            while not stop_event.is_set() and time.monotonic() < deadline_guard:
                with lock:
                    amount = next_amount["val"]
                    next_amount["val"] += 100
                r = cli.post(f"/api/auctions/{aid}/bids", json={"amount": amount}, headers=headers)
                if r.status_code in (200, 201):
                    data = r.json()
                    with lock:
                        accepted.append((int(data["CurrentPrice"]), int(data["BidID"]), member_id))
                        next_amount["val"] = max(next_amount["val"], int(data["CurrentPrice"]) + 100)
                elif r.status_code == 409:
                    if "結束" in r.text or "Closed" in r.text:
                        break
                    r_a = cli.get(f"/api/public/auction/aid/{aid}", headers=headers)
                    if r_a.status_code == 200:
                        info = r_a.json()
                        if info.get("Status") != "Active":
                            break
                        with lock:
                            cur = int(info.get("CurrentPrice") or 1000)
                            next_amount["val"] = max(next_amount["val"], cur + 100)
                else:
                    with lock:
                        unexpected.append(f"bid tid={tid} HTTP {r.status_code}: {r.text[:160]}")
                    break
                time.sleep(0.25)

    def closer_task(cid: int) -> None:
        time.sleep(1.5 + (cid % 4) * 0.08)
        headers = _auth_headers(admin_token)
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            deadline_guard = time.monotonic() + 9.0
            while not stop_event.is_set() and time.monotonic() < deadline_guard:
                r = cli.post(f"/api/auctions/{aid}/close", headers=headers)
                if r.status_code == 200:
                    if r.json().get("Result") in ("Sold", "Unsold"):
                        stop_event.set()
                        break
                else:
                    with lock:
                        unexpected.append(f"close cid={cid} HTTP {r.status_code}: {r.text[:160]}")
                time.sleep(0.15)

    with ThreadPoolExecutor(max_workers=68) as pool:
        futs = [pool.submit(bidder_task, i) for i in range(60)]
        futs.extend(pool.submit(closer_task, j) for j in range(8))
        for fut in futs:
            fut.result()

    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        admin_cli.post(f"/api/auctions/{aid}/close", headers=_auth_headers(admin_token))
        snap = _get_snapshot(admin_cli, admin_token, aid)

    assert not unexpected, f"D1 unexpected errors: {unexpected}"
    assert accepted, "D1 had 0 accepted bids"
    client_top_price, client_top_bid_id, client_top_buyer = max(accepted, key=lambda x: (x[0], -x[1]))

    assert snap["Status"] == "Sold", snap
    assert 1 <= snap["ExtendCount"] <= 2, snap
    assert snap["EndTime"] > snap["OriginalEndTime"], snap
    assert snap["LateBids"] == 0, snap
    assert snap["BidCount"] == snap["ActualBidRows"], snap
    assert snap["DealBuyerID"] == snap["TopBidderID"] == client_top_buyer, (snap, client_top_buyer)
    assert snap["DealFinalPrice"] == snap["TopAmount"] == snap["CurrentPrice"] == client_top_price, snap
    assert snap["DealWinningBidID"] == snap["HighestBidID"] == snap["TopBidID"] == client_top_bid_id, snap

    return {
        "scenario": "D1_extension_cap_and_close_race",
        "passed": True,
        "auction_id": aid,
        "accepted_bids": len(accepted),
        "extend_count": snap["ExtendCount"],
        "original_end": snap["OriginalEndTime"],
        "final_end": snap["EndTime"],
        "winner_member_id": snap["DealBuyerID"],
        "final_price": snap["DealFinalPrice"],
        "late_bids": snap["LateBids"],
    }


def run_d2_reserve_unmet(base_url: str, admin_token: str, buyer_accounts: list[dict]) -> dict:
    """D2: 有出價但未達底價（ReservePrice=5000）→ 必為 Unsold 且無 Deal。"""
    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        aid = _create_test_auction(
            admin_cli,
            admin_token,
            title="Perf D2 Reserve Unmet",
            start_price=1000,
            bid_increment=100,
            reserve_price=5000,
            extend_window_sec=0,
            extend_sec=0,
            max_extend_count=0,
        )
        _set_timing(admin_cli, admin_token, aid, 4000)

    lock = threading.Lock()
    stop_event = threading.Event()
    next_amount = {"val": 1000}
    unexpected: list[str] = []

    def bidder_task(tid: int) -> None:
        acct = buyer_accounts[tid % len(buyer_accounts)]
        headers = _auth_headers(acct["token"])
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            while not stop_event.is_set():
                with lock:
                    if next_amount["val"] > 3000:
                        break
                    amount = next_amount["val"]
                    next_amount["val"] += 100
                r = cli.post(f"/api/auctions/{aid}/bids", json={"amount": amount}, headers=headers)
                if r.status_code == 409 and "結束" in r.text:
                    break
                if r.status_code not in (200, 201, 409):
                    with lock:
                        unexpected.append(f"D2 bid HTTP {r.status_code}: {r.text[:160]}")
                    break
                time.sleep(0.1)

    def closer_task() -> None:
        time.sleep(2.2)
        headers = _auth_headers(admin_token)
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            deadline_guard = time.monotonic() + 5.0
            while not stop_event.is_set() and time.monotonic() < deadline_guard:
                r = cli.post(f"/api/auctions/{aid}/close", headers=headers)
                if r.status_code == 200 and r.json().get("Result") in ("Sold", "Unsold"):
                    stop_event.set()
                    break
                time.sleep(0.15)

    with ThreadPoolExecutor(max_workers=26) as pool:
        futs = [pool.submit(bidder_task, i) for i in range(20)]
        futs.extend(pool.submit(closer_task) for _ in range(6))
        for fut in futs:
            fut.result()

    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        admin_cli.post(f"/api/auctions/{aid}/close", headers=_auth_headers(admin_token))
        snap = _get_snapshot(admin_cli, admin_token, aid)

    assert not unexpected, f"D2 unexpected errors: {unexpected}"
    assert snap["Status"] == "Unsold", snap
    assert snap["DealID"] is None, snap
    assert snap["LateBids"] == 0, snap
    assert snap["BidCount"] == snap["ActualBidRows"] and snap["BidCount"] >= 1, snap
    assert snap["CurrentPrice"] == snap["TopAmount"] < 5000, snap

    return {
        "scenario": "D2_reserve_unmet_unsold",
        "passed": True,
        "auction_id": aid,
        "bid_count": snap["BidCount"],
        "top_amount": snap["TopAmount"],
        "reserve_price": snap["ReservePrice"],
        "late_bids": snap["LateBids"],
    }


def run_d3_reserve_crossed_in_extension(base_url: str, admin_token: str, buyer_accounts: list[dict]) -> dict:
    """D3: 延標視窗內跨越底價（ReservePrice=2000）→ 必為 Sold 且得標金額 >= 2000。"""
    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        aid = _create_test_auction(
            admin_cli,
            admin_token,
            title="Perf D3 Reserve Crossed During Extension",
            start_price=1000,
            bid_increment=200,
            reserve_price=2000,
            extend_window_sec=3,
            extend_sec=4,
            max_extend_count=1,
        )
        _set_timing(admin_cli, admin_token, aid, 2500)

        # First bid inside window triggers Extension #1 below reserve (1200 < 2000)
        r_first = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 1200},
            headers=_auth_headers(buyer_accounts[0]["token"]),
        )
        assert r_first.status_code in (200, 201) and r_first.json()["Extended"] is True, r_first.text

    lock = threading.Lock()
    stop_event = threading.Event()
    next_amount = {"val": 1400}
    unexpected: list[str] = []

    def bidder_task(tid: int) -> None:
        acct = buyer_accounts[tid % len(buyer_accounts)]
        headers = _auth_headers(acct["token"])
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            deadline_guard = time.monotonic() + 6.5
            while not stop_event.is_set() and time.monotonic() < deadline_guard:
                with lock:
                    if next_amount["val"] > 4000:
                        break
                    amount = next_amount["val"]
                    next_amount["val"] += 200
                r = cli.post(f"/api/auctions/{aid}/bids", json={"amount": amount}, headers=headers)
                if r.status_code == 409 and "結束" in r.text:
                    break
                if r.status_code not in (200, 201, 409):
                    with lock:
                        unexpected.append(f"D3 bid HTTP {r.status_code}: {r.text[:160]}")
                    break
                time.sleep(0.1)

    def closer_task() -> None:
        time.sleep(2.5)
        headers = _auth_headers(admin_token)
        with httpx.Client(base_url=base_url, timeout=15.0, trust_env=False) as cli:
            deadline_guard = time.monotonic() + 7.5
            while not stop_event.is_set() and time.monotonic() < deadline_guard:
                r = cli.post(f"/api/auctions/{aid}/close", headers=headers)
                if r.status_code == 200 and r.json().get("Result") in ("Sold", "Unsold"):
                    stop_event.set()
                    break
                time.sleep(0.15)

    with ThreadPoolExecutor(max_workers=26) as pool:
        futs = [pool.submit(bidder_task, i) for i in range(20)]
        futs.extend(pool.submit(closer_task) for _ in range(6))
        for fut in futs:
            fut.result()

    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        admin_cli.post(f"/api/auctions/{aid}/close", headers=_auth_headers(admin_token))
        snap = _get_snapshot(admin_cli, admin_token, aid)

    assert not unexpected, f"D3 unexpected errors: {unexpected}"
    assert snap["Status"] == "Sold", snap
    assert snap["ExtendCount"] == 1, snap
    assert snap["DealID"] is not None, snap
    assert snap["DealFinalPrice"] == snap["TopAmount"] == snap["CurrentPrice"] >= 2000, snap
    assert snap["DealBuyerID"] == snap["TopBidderID"], snap
    assert snap["LateBids"] == 0, snap
    assert snap["BidCount"] == snap["ActualBidRows"], snap

    return {
        "scenario": "D3_reserve_crossed_in_extension",
        "passed": True,
        "auction_id": aid,
        "extend_count": snap["ExtendCount"],
        "winner_member_id": snap["DealBuyerID"],
        "final_price": snap["DealFinalPrice"],
        "late_bids": snap["LateBids"],
    }


def _burst_post_bids(
    target_urls: list[str],
    aid: int,
    specs: list[tuple[str, int]],
    max_conns: int,
) -> tuple[float, list[tuple[float, int, dict | str]]]:
    """Send burst concurrent bid POSTs over pre-warmed persistent HTTP/1.1 Keep-Alive sockets."""
    if not specs:
        return 0.0, []
    endpoints: list[tuple[str, int]] = []
    for u in target_urls:
        parsed_url = urlsplit(u)
        endpoints.append((parsed_url.hostname or "127.0.0.1", parsed_url.port or (443 if parsed_url.scheme == "https" else 80)))
    path = f"/api/auctions/{aid}/bids"
    n_workers = max(1, min(max_conns, len(specs)))

    encoded_specs: list[tuple[bytes, dict[str, str]]] = [
        (
            f'{{"amount":{amount}}}'.encode("ascii"),
            {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Connection": "keep-alive",
            },
        )
        for token, amount in specs
    ]

    results: list[tuple[float, int, dict | str] | None] = [None] * len(specs)
    barrier = threading.Barrier(n_workers)
    t0_box = [0.0]

    def _worker(w: int) -> None:
        host, port = endpoints[w % len(endpoints)]
        conn = http.client.HTTPConnection(host, port, timeout=30.0)
        try:
            conn.request("GET", "/api/health", headers={"Connection": "keep-alive"})
            h_resp = conn.getresponse()
            h_resp.read()

            barrier.wait()
            if w == 0:
                t0_box[0] = time.perf_counter()

            for idx in range(w, len(specs), n_workers):
                body_bytes, req_headers = encoded_specs[idx]
                req_t0 = time.perf_counter()
                status = 0
                raw = b""
                for attempt in range(2):
                    try:
                        conn.request("POST", path, body=body_bytes, headers=req_headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                        status = resp.status
                        break
                    except (
                        http.client.RemoteDisconnected,
                        http.client.CannotSendRequest,
                        ConnectionResetError,
                        BrokenPipeError,
                    ) as exc:
                        conn.close()
                        if attempt == 0:
                            conn = http.client.HTTPConnection(host, port, timeout=30.0)
                            continue
                        raw = f"{type(exc).__name__}: {exc}".encode("utf-8")
                dt_ms = (time.perf_counter() - req_t0) * 1000.0
                text = raw.decode("utf-8", errors="replace")
                try:
                    parsed: dict | str = json.loads(text)
                except Exception:
                    parsed = text
                results[idx] = (dt_ms, status, parsed)
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        futs = [pool.submit(_worker, w) for w in range(n_workers)]
        for fut in futs:
            fut.result()

    elapsed = time.perf_counter() - t0_box[0]
    return elapsed, [r for r in results if r is not None]


def _run_burst_worker_file(worker_file: Path) -> None:
    cfg = json.loads(worker_file.read_text(encoding="utf-8"))
    endpoints = [tuple(ep) for ep in cfg["endpoints"]]
    path = cfg["path"]
    items = cfg["items"]
    n_thr = max(1, min(int(cfg["n_thr"]), len(items)))
    start_at = float(cfg["start_at"])
    go_file_raw = cfg.get("go_file")
    go_file = Path(go_file_raw) if go_file_raw else None
    proc_id = int(cfg["proc_id"])
    tokens = cfg["tokens"]

    encoded = [
        (
            int(it["idx"]),
            f'{{"amount":{int(it["amount"])}}}'.encode("ascii"),
            {
                "Authorization": f"Bearer {tokens[int(it['tok_idx'])]}",
                "Content-Type": "application/json",
                "Connection": "keep-alive",
            },
        )
        for it in items
    ]
    out_items: list[tuple[int, float, int, dict | str] | None] = [None] * len(encoded)
    barrier = threading.Barrier(n_thr)
    release_barrier = threading.Barrier(n_thr)
    start_box = [0.0]

    def _worker(w: int) -> None:
        host, port = endpoints[(proc_id * n_thr + w) % len(endpoints)]
        conn = http.client.HTTPConnection(host, port, timeout=30.0)
        try:
            conn.request("GET", "/api/health", headers={"Connection": "keep-alive"})
            conn.getresponse().read()
            barrier.wait()
            if w == 0:
                while time.time() < start_at:
                    time.sleep(0.001)
                if go_file is not None:
                    while not go_file.exists():
                        time.sleep(0.001)
            release_barrier.wait()
            if w == 0:
                start_box[0] = time.time()
            for pos in range(w, len(encoded), n_thr):
                orig_idx, body_bytes, req_headers = encoded[pos]
                req_t0 = time.perf_counter()
                status = 0
                raw = b""
                for attempt in range(2):
                    try:
                        conn.request("POST", path, body=body_bytes, headers=req_headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                        status = resp.status
                        break
                    except (
                        http.client.RemoteDisconnected,
                        http.client.CannotSendRequest,
                        ConnectionResetError,
                        BrokenPipeError,
                    ) as exc:
                        conn.close()
                        if attempt == 0:
                            conn = http.client.HTTPConnection(host, port, timeout=30.0)
                            continue
                        raw = f"{type(exc).__name__}: {exc}".encode("utf-8")
                dt_ms = (time.perf_counter() - req_t0) * 1000.0
                text = raw.decode("utf-8", errors="replace")
                try:
                    parsed: dict | str = json.loads(text)
                except Exception:
                    parsed = text
                out_items[pos] = (orig_idx, dt_ms, status, parsed)
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=n_thr) as pool:
        futs = [pool.submit(_worker, w) for w in range(n_thr)]
        for fut in futs:
            fut.result()

    end_ts = time.time()
    Path(cfg["out_file"]).write_text(
        json.dumps(
            {
                "start_ts": start_box[0] or end_ts,
                "end_ts": end_ts,
                "results": [r for r in out_items if r is not None],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _burst_post_bids_multiproc(
    target_urls: list[str],
    aid: int,
    specs: list[tuple[str, int]],
    max_conns: int,
    n_procs: int = 1,
    pre_fire_hook: Callable[[], None] | None = None,
) -> tuple[float, list[tuple[float, int, dict | str]]]:
    if n_procs <= 1 or len(specs) < n_procs:
        if pre_fire_hook is not None:
            pre_fire_hook()
        return _burst_post_bids(target_urls, aid, specs, max_conns)

    endpoints: list[list[str | int]] = []
    for u in target_urls:
        pu = urlsplit(u)
        endpoints.append([pu.hostname or "127.0.0.1", pu.port or (443 if pu.scheme == "https" else 80)])

    unique_tokens: list[str] = []
    tok_to_idx: dict[str, int] = {}
    indexed_items = []
    for idx, (tok, amt) in enumerate(specs):
        tidx = tok_to_idx.get(tok)
        if tidx is None:
            tidx = len(unique_tokens)
            tok_to_idx[tok] = tidx
            unique_tokens.append(tok)
        indexed_items.append({"idx": idx, "tok_idx": tidx, "amount": amt})

    results_dir = Path(__file__).resolve().parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    in_files: list[Path] = []
    out_files: list[Path] = []
    go_file: Path | None = (results_dir / f"_burst_go_{pid}.flag") if pre_fire_hook is not None else None
    if go_file is not None and go_file.exists():
        go_file.unlink()
    procs: list[subprocess.Popen] = []

    effective_conns = min(max_conns, len(specs))
    base_thr, rem_thr = divmod(effective_conns, n_procs)
    start_at = time.time() + 2.2
    path = f"/api/auctions/{aid}/bids"

    try:
        for p in range(n_procs):
            in_path = results_dir / f"_burst_in_{pid}_{p}.json"
            out_path = results_dir / f"_burst_out_{pid}_{p}.json"
            in_files.append(in_path)
            out_files.append(out_path)
            cfg = {
                "proc_id": p,
                "endpoints": endpoints,
                "path": path,
                "tokens": unique_tokens,
                "items": indexed_items[p::n_procs],
                "n_thr": max(1, base_thr + (1 if p < rem_thr else 0)),
                "start_at": start_at,
                "go_file": str(go_file) if go_file is not None else None,
                "out_file": str(out_path),
            }
            in_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

        for in_path in in_files:
            procs.append(
                subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--_burst-worker-file", str(in_path)]
                )
            )
        if pre_fire_hook is not None:
            hook_at = start_at - 0.025
            while time.time() < hook_at:
                time.sleep(0.001)
            pre_fire_hook()
            if go_file is not None:
                go_file.write_text("1", encoding="ascii")
        for proc in procs:
            rc = proc.wait(timeout=60)
            if rc != 0:
                raise RuntimeError(f"Burst worker failed with exit code {rc}")

        merged: list[tuple[float, int, dict | str] | None] = [None] * len(specs)
        starts: list[float] = []
        ends: list[float] = []
        for out_path in out_files:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
            starts.append(float(payload["start_ts"]))
            ends.append(float(payload["end_ts"]))
            for orig_idx, dt_ms, st, parsed in payload["results"]:
                merged[int(orig_idx)] = (float(dt_ms), int(st), parsed)

        elapsed = max(0.001, max(ends) - min(starts))
        return elapsed, [r for r in merged if r is not None]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
        for fpath in in_files + out_files + ([go_file] if go_file is not None else []):
            try:
                if fpath.exists():
                    fpath.unlink()
            except OSError:
                pass


def _prewarm_tokens_on_targets(target_urls: list[str], buyer_admins: list[dict]) -> None:
    def _warm_one(url: str) -> None:
        with httpx.Client(base_url=url, timeout=10.0, trust_env=False) as cli:
            for acct in buyer_admins:
                cli.get("/api/auth/me", headers=_auth_headers(acct["token"]))

    with ThreadPoolExecutor(max_workers=max(1, len(target_urls))) as pool:
        list(pool.map(_warm_one, target_urls))


def run_d4_big_jump_500_concurrency(
    base_url: str,
    admin_token: str,
    buyer_admins: list[dict],
    target_urls: list[str] | None = None,
    storm_procs: int = 1,
) -> dict:
    """D4: 大幅跳價後毫秒級失敗偵測、即時更新最高標價與 500 同時併發搶標一致驗證。"""
    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        aid = _create_test_auction(
            admin_cli,
            admin_token,
            title="Perf D4 Rapid Big Jump 500 Concurrency",
            start_price=1000,
            bid_increment=100,
            extend_window_sec=0,
            extend_sec=0,
            max_extend_count=0,
        )
        # Duration=1m allows 60s -> extend to 300s test window so D4 never expires mid-spike
        _set_timing(admin_cli, admin_token, aid, 300_000)

        # D4a: User 0 -> 1000, User 1 jumps -> 6000, User 2 immediately bids stale 1100
        r0 = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 1000},
            headers=_auth_headers(buyer_admins[0]["token"]),
        )
        assert r0.status_code == 201, r0.text
        r1 = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 6000},
            headers=_auth_headers(buyer_admins[1]["token"]),
        )
        assert r1.status_code == 201, r1.text

        r2 = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 1100},
            headers=_auth_headers(buyer_admins[2]["token"]),
        )
        assert r2.status_code == 409, f"D4a expected 409, got {r2.status_code}: {r2.text}"
        d4a_body = r2.json()
        assert d4a_body["code"] == "OUTBID_RAPID_JUMP", d4a_body
        assert d4a_body["bid_failed"] is True, d4a_body
        assert d4a_body["outbid_by_rapid_jump"] is True, d4a_body
        assert 0 <= d4a_body["prev_bid_delta_ms"] <= 2000, d4a_body
        assert d4a_body["price_jump_amount"] == 5000, d4a_body
        assert d4a_body["user_failure_count"] == 1, d4a_body
        assert d4a_body["latest_auction"]["CurrentPrice"] == 6000, d4a_body
        assert d4a_body["latest_auction"]["MinNextBid"] == 6100, d4a_body

        r_fail = admin_cli.get(
            "/api/me/bid-failures",
            params={"aid": aid},
            headers=_auth_headers(buyer_admins[2]["token"]),
        )
        assert r_fail.status_code == 200, r_fail.text
        fail_rows = r_fail.json()
        assert len(fail_rows) == 1 and fail_rows[0]["FailureID"] == d4a_body["failure_id"], fail_rows

        r_follow = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 6100},
            headers=_auth_headers(buyer_admins[2]["token"]),
        )
        assert r_follow.status_code == 201, r_follow.text

    burst_urls = target_urls or [base_url]
    _prewarm_tokens_on_targets(burst_urls, buyer_admins)

    def _fire_d4b_jump() -> None:
        # D4b: Jump to 20,000 immediately before releasing the 500 concurrent HTTP bids
        with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as jump_cli:
            r_jump = jump_cli.post(
                f"/api/auctions/{aid}/bids",
                json={"amount": 20000},
                headers=_auth_headers(buyer_admins[0]["token"]),
            )
            assert r_jump.status_code == 201, r_jump.text

    spike_specs = [
        (
            buyer_admins[i % len(buyer_admins)]["token"],
            20000 + (i - 494) * 200 if i >= 495 else 15000 + (i % 50) * 100,
        )
        for i in range(500)
    ]
    _, burst_results = _burst_post_bids_multiproc(
        burst_urls,
        aid,
        spike_specs,
        max_conns=500 if storm_procs > 1 else 200,
        n_procs=min(storm_procs, 4),
        pre_fire_hook=_fire_d4b_jump,
    )
    spike_results = [(st, body) for _, st, body in burst_results]
    unexpected = [(st, body) for st, body in spike_results if st not in (201, 409)]
    assert not unexpected, f"D4b unexpected errors ({len(unexpected)}): {unexpected[:5]}"

    accepted_201 = [body for st, body in spike_results if st == 201]
    outbid_409 = [body for st, body in spike_results if st == 409]
    assert 1 <= len(accepted_201) <= 5, f"Expected 1..5 accepted bids in spike, got {len(accepted_201)}"
    assert len(accepted_201) + len(outbid_409) == 500

    deltas_ms: list[int] = []
    rapid_flagged = 0
    for body in outbid_409:
        assert isinstance(body, dict), body
        assert body.get("bid_failed") is True, body
        assert int(body.get("failure_id") or 0) > 0, body
        assert body.get("latest_auction", {}).get("CurrentPrice", 0) >= 20000, body
        assert body.get("latest_auction", {}).get("MinNextBid", 0) >= 20100, body
        if body.get("outbid_by_rapid_jump"):
            rapid_flagged += 1
        if body.get("prev_bid_delta_ms") is not None:
            deltas_ms.append(int(body["prev_bid_delta_ms"]))

    assert rapid_flagged >= 1, "Expected millisecond rapid-jump flags during 500-concurrency spike"

    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        snap = _get_snapshot(admin_cli, admin_token, aid)

    assert snap["BidCount"] == snap["ActualBidRows"], snap
    assert snap["CurrentPrice"] == snap["TopAmount"], snap
    assert snap["FailureLogCount"] == 1 + len(outbid_409), (snap, len(outbid_409))
    assert snap["RapidJumpFailureCount"] == 1 + rapid_flagged, (snap, rapid_flagged)

    return {
        "scenario": "D4_big_jump_500_concurrency",
        "passed": True,
        "auction_id": aid,
        "d4a_delta_ms": d4a_body["prev_bid_delta_ms"],
        "d4a_jump_amount": d4a_body["price_jump_amount"],
        "d4a_min_next_bid": d4a_body["latest_auction"]["MinNextBid"],
        "d4b_total_requests": 500,
        "d4b_accepted_201": len(accepted_201),
        "d4b_outbid_409": len(outbid_409),
        "d4b_rapid_jump_flagged": rapid_flagged,
        "d4b_delta_ms_min": min(deltas_ms) if deltas_ms else None,
        "d4b_delta_ms_median": round(statistics.median(deltas_ms), 2) if deltas_ms else None,
        "d4b_delta_ms_max": max(deltas_ms) if deltas_ms else None,
        "final_price": snap["CurrentPrice"],
        "failure_log_count": snap["FailureLogCount"],
    }


def run_d4c_hot_bid_storm(
    base_url: str,
    admin_token: str,
    buyer_admins: list[dict],
    storm_bids: int,
    max_conns: int = 200,
    target_urls: list[str] | None = None,
    storm_procs: int = 1,
) -> dict:
    """D4c: 熱門商品大幅跳價後瞬間送出 N 筆高併發 Keep-Alive 搶標（驗證吞吐量 bids/s、延遲分佈與 1:1 失標持久化）。"""
    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        aid = _create_test_auction(
            admin_cli,
            admin_token,
            title=f"Perf D4c {storm_bids}-Bid Hot Storm",
            start_price=1000,
            bid_increment=100,
            extend_window_sec=0,
            extend_sec=0,
            max_extend_count=0,
        )
        _set_timing(admin_cli, admin_token, aid, 300_000)

        r0 = admin_cli.post(
            f"/api/auctions/{aid}/bids",
            json={"amount": 1000},
            headers=_auth_headers(buyer_admins[0]["token"]),
        )
        assert r0.status_code == 201, r0.text

    burst_urls = target_urls or [base_url]
    _prewarm_tokens_on_targets(burst_urls, buyer_admins)

    def _fire_d4c_jump() -> None:
        with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as jump_cli:
            r1 = jump_cli.post(
                f"/api/auctions/{aid}/bids",
                json={"amount": 50000},
                headers=_auth_headers(buyer_admins[1]["token"]),
            )
            assert r1.status_code == 201, r1.text

    win_start = storm_bids - 5
    storm_specs = [
        (
            buyer_admins[i % len(buyer_admins)]["token"],
            50000 + (i - win_start + 1) * 200 if i >= win_start else 15000 + (i % 340) * 100,
        )
        for i in range(storm_bids)
    ]
    elapsed_sec, storm_results = _burst_post_bids_multiproc(
        burst_urls,
        aid,
        storm_specs,
        max_conns=max_conns,
        n_procs=storm_procs,
        pre_fire_hook=_fire_d4c_jump,
    )
    unexpected = [(st, body) for _, st, body in storm_results if st not in (201, 409)]
    assert not unexpected, f"D4c unexpected errors ({len(unexpected)}): {unexpected[:5]}"

    accepted_201 = [body for _, st, body in storm_results if st == 201]
    outbid_409 = [body for _, st, body in storm_results if st == 409]
    assert 1 <= len(accepted_201) <= 5, f"Expected 1..5 accepted bids in D4c storm, got {len(accepted_201)}"
    assert len(accepted_201) + len(outbid_409) == storm_bids

    latencies_ms = sorted(dt_ms for dt_ms, _, _ in storm_results)
    rapid_flagged = 0
    for body in outbid_409:
        assert isinstance(body, dict), body
        assert body.get("bid_failed") is True, body
        assert int(body.get("failure_id") or 0) > 0, body
        if body.get("outbid_by_rapid_jump"):
            rapid_flagged += 1

    with httpx.Client(base_url=base_url, timeout=20.0, trust_env=False) as admin_cli:
        snap = _get_snapshot(admin_cli, admin_token, aid)

    assert snap["CurrentPrice"] == snap["TopAmount"] == 51000, snap
    assert snap["BidCount"] == snap["ActualBidRows"], snap
    assert snap["FailureLogCount"] == len(outbid_409), (snap, len(outbid_409))

    n_lat = len(latencies_ms)
    return {
        "scenario": f"D4c_hot_bid_storm_{storm_bids}",
        "passed": True,
        "auction_id": aid,
        "storm_bids": storm_bids,
        "max_conns": max_conns,
        "conns_used": min(max_conns, storm_bids),
        "elapsed_sec": round(elapsed_sec, 4),
        "bids_per_sec": round(storm_bids / max(elapsed_sec, 0.001), 2),
        "accepted_201": len(accepted_201),
        "outbid_409": len(outbid_409),
        "rapid_jump_flagged": rapid_flagged,
        "p50_ms": round(latencies_ms[n_lat // 2], 2),
        "p95_ms": round(latencies_ms[min(n_lat - 1, int(n_lat * 0.95))], 2),
        "p99_ms": round(latencies_ms[min(n_lat - 1, int(n_lat * 0.99))], 2),
        "max_ms": round(latencies_ms[-1], 2),
        "final_price": snap["CurrentPrice"],
        "failure_log_count": snap["FailureLogCount"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run concurrent deadline & extension verification.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--target-urls", default="", help="Comma-separated backend URLs for direct L4 bursts")
    parser.add_argument("--tokens", default="perf/results/_tokens.json")
    parser.add_argument("--out", default="perf/results/deadline_report.json")
    parser.add_argument("--storm-bids", type=int, default=0)
    parser.add_argument("--storm-conns", type=int, default=200)
    parser.add_argument("--storm-procs", type=int, default=1)
    parser.add_argument("--_burst-worker-file", default="")
    args = parser.parse_args()

    if args._burst_worker_file:
        _run_burst_worker_file(Path(args._burst_worker_file))
        return

    target_urls = [u.strip().rstrip("/") for u in args.target_urls.split(",") if u.strip()] or [args.base_url]
    tokens_data = json.loads(Path(args.tokens).read_text(encoding="utf-8"))
    admin_token = tokens_data["admin"]["token"]
    buyer_admins = tokens_data["admins"]

    results = [
        run_d1_extension_and_close_race(args.base_url, admin_token, buyer_admins),
        run_d2_reserve_unmet(args.base_url, admin_token, buyer_admins),
        run_d3_reserve_crossed_in_extension(args.base_url, admin_token, buyer_admins),
        run_d4_big_jump_500_concurrency(args.base_url, admin_token, buyer_admins, target_urls, args.storm_procs),
    ]
    if args.storm_bids > 0:
        results.append(
            run_d4c_hot_bid_storm(
                args.base_url,
                admin_token,
                buyer_admins,
                args.storm_bids,
                args.storm_conns,
                target_urls,
                args.storm_procs,
            )
        )
    report = {"all_passed": all(r["passed"] for r in results), "scenarios": results}

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
