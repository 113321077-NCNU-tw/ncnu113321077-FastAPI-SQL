"""Locust 最高 2,000-VU（同時執行請求上限 500）壓力測試腳本。
權重分配：公開瀏覽 65% / 相容檢查 20% / 出價與大幅跳價搶標留言 12% / 帳號後台 3%。
"""
from __future__ import annotations

import contextlib
import json
import os
import random
import re
import threading
from pathlib import Path

for _proxy_key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_key, None)
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

from gevent.lock import BoundedSemaphore  # noqa: E402
from geventhttpclient.client import HTTPClientPool  # noqa: E402
from locust import FastHttpUser, LoadTestShape, between, events, task  # noqa: E402

BASE_DIR = Path(__file__).resolve().parents[1]
TOKENS_FILE = Path(os.getenv("PERF_TOKENS_FILE", str(BASE_DIR / "perf" / "results" / "_tokens.json")))

if not TOKENS_FILE.exists():
    raise RuntimeError(f"Missing perf tokens file: {TOKENS_FILE}. Run perf/seed_perf_db.py first.")

_DATA = json.loads(TOKENS_FILE.read_text(encoding="utf-8"))
OPEN_AIDS: list[int] = _DATA["open_aids"]
HOT_AIDS: list[int] = _DATA["hot_aids"]
COMPAT_AIDS: list[int] = _DATA["compat_aids"]
PAUSED_AIDS: list[int] = _DATA["paused_aids"]
MEMBERS: list[dict] = _DATA["members"]
ADMINS: list[dict] = _DATA["admins"]

PERF_MAX_USERS = max(1, int(os.getenv("PERF_MAX_USERS", "2000")))
PERF_MAX_INFLIGHT = max(1, int(os.getenv("PERF_MAX_INFLIGHT", "500")))
PERF_LOCUST_WORKERS = max(1, int(os.getenv("PERF_LOCUST_WORKERS", "4")))
PERF_WORKER_INDEX = int(os.getenv("PERF_WORKER_INDEX", "0"))
PERF_BACKEND_HOSTS = [h.strip().rstrip("/") for h in os.getenv("PERF_BACKEND_HOSTS", "").split(",") if h.strip()]
PERF_PROFILE = os.getenv("PERF_PROFILE", "standard").strip().lower()
_HYPER = PERF_PROFILE == "hyper"
_base_cap, _rem = divmod(PERF_MAX_INFLIGHT, PERF_LOCUST_WORKERS)
_PER_WORKER_CAP = max(1, _base_cap + (1 if PERF_WORKER_INDEX < _rem else 0))
_ASSIGNED_HOSTS: list[str] = []
if PERF_BACKEND_HOSTS:
    if PERF_LOCUST_WORKERS >= len(PERF_BACKEND_HOSTS):
        _ASSIGNED_HOSTS = [PERF_BACKEND_HOSTS[PERF_WORKER_INDEX % len(PERF_BACKEND_HOSTS)]]
    else:
        _ASSIGNED_HOSTS = PERF_BACKEND_HOSTS[PERF_WORKER_INDEX::PERF_LOCUST_WORKERS] or [PERF_BACKEND_HOSTS[0]]
_HOST_RR_IDX = 0
_WORKER_SEM = BoundedSemaphore(_PER_WORKER_CAP)
_INFLIGHT_CUR = 0
_INFLIGHT_PEAK = 0

_PRICE_LOCK = threading.Lock()
_PRICE_HINTS: dict[int, int] = {int(k): int(v) for k, v in _DATA.get("price_hints", {}).items()}
_MIN_BID_RE = re.compile(r"至少\s*(\d+)")

COMPAT_QUERIES = [
    "B650",
    "4070ts",
    "7800X3D",
    "D5 32G",
    "Z890",
    "A7CR",
    "機殼 35公分 850W",
    "HD600 300歐姆",
    "RTX 4070 super 650w",
    "B650M DDR5",
]


@events.quitting.add_listener
def _report_peak_inflight(environment, **kwargs) -> None:
    if _INFLIGHT_PEAK > 0:
        print(f"[locust-worker:{os.getpid()}] peak_inflight={_INFLIGHT_PEAK}/{_PER_WORKER_CAP}", flush=True)


class CappedFastHttpUser(FastHttpUser):
    """Enforces max simultaneous in-flight HTTP concurrency per worker."""

    abstract = True
    network_timeout = 30.0
    connection_timeout = 30.0
    client_pool = HTTPClientPool(
        concurrency=_PER_WORKER_CAP,
        network_timeout=30.0,
        connection_timeout=30.0,
        insecure=True,
    )

    def __init__(self, environment) -> None:
        super().__init__(environment)
        if _ASSIGNED_HOSTS:
            global _HOST_RR_IDX
            assigned = _ASSIGNED_HOSTS[_HOST_RR_IDX % len(_ASSIGNED_HOSTS)]
            _HOST_RR_IDX += 1
            self.client.base_url = assigned

    @contextlib.contextmanager
    def _inflight_slot(self):
        global _INFLIGHT_CUR, _INFLIGHT_PEAK
        _WORKER_SEM.acquire()
        _INFLIGHT_CUR += 1
        if _INFLIGHT_CUR > _INFLIGHT_PEAK:
            _INFLIGHT_PEAK = _INFLIGHT_CUR
        try:
            yield
        finally:
            _INFLIGHT_CUR -= 1
            _WORKER_SEM.release()

    def cget(self, path: str, **kwargs):
        with self._inflight_slot():
            return self.client.get(path, **kwargs)

    def cpost(self, path: str, **kwargs):
        with self._inflight_slot():
            return self.client.post(path, **kwargs)

    @contextlib.contextmanager
    def cpost_catch(self, path: str, **kwargs):
        with self._inflight_slot():
            with self.client.post(path, catch_response=True, **kwargs) as resp:
                yield resp


class PublicBrowserUser(CappedFastHttpUser):
    weight = 75 if _HYPER else 65
    wait_time = between(0.05, 0.15) if _HYPER else between(0.8, 2.0)

    @task(5)
    def list_all(self) -> None:
        self.cget("/api/public/auctionlist/cid/0?status=Active&sort=ending", name="/api/public/auctionlist/cid/0")

    @task(3)
    def list_category(self) -> None:
        cid = random.choice((10, 11, 12, 13, 14, 20, 30))
        self.cget(f"/api/public/auctionlist/cid/{cid}", name="/api/public/auctionlist/cid/[cid]")

    @task(2)
    def category_tree(self) -> None:
        self.cget("/api/public/categorytree/rootid/0", name="/api/public/categorytree/rootid/0")

    @task(6)
    def auction_detail(self) -> None:
        aid = random.choice(OPEN_AIDS)
        self.cget(f"/api/public/auction/aid/{aid}", name="/api/public/auction/aid/[aid]")

    @task(3)
    def auction_bids(self) -> None:
        aid = random.choice(OPEN_AIDS)
        self.cget(f"/api/public/bids/aid/{aid}", name="/api/public/bids/aid/[aid]")

    @task(2)
    def auction_comments(self) -> None:
        aid = random.choice(OPEN_AIDS)
        self.cget(f"/api/public/comments/aid/{aid}", name="/api/public/comments/aid/[aid]")

    @task(2)
    def auction_specs_and_images(self) -> None:
        aid = random.choice(OPEN_AIDS)
        self.cget(f"/api/public/specs/aid/{aid}", name="/api/public/specs/aid/[aid]")
        self.cget(f"/api/public/images/aid/{aid}", name="/api/public/images/aid/[aid]")


class CompatCheckerUser(CappedFastHttpUser):
    weight = 15 if _HYPER else 20
    wait_time = between(0.05, 0.15) if _HYPER else between(0.8, 2.0)

    @task(7)
    def custom_compat(self) -> None:
        aid = random.choice(COMPAT_AIDS)
        q = random.choice(COMPAT_QUERIES)
        self.cpost(
            f"/api/auctions/{aid}/compatibility/custom",
            json={"free_text": q},
            name="/api/auctions/[aid]/compatibility/custom",
        )

    @task(2)
    def compat_rules(self) -> None:
        cid = random.choice((11, 12, 13, 14, 15, 16, 31, 32))
        self.cget(f"/api/public/compatrules/cid/{cid}", name="/api/public/compatrules/cid/[cid]")

    @task(1)
    def synonyms(self) -> None:
        self.cget("/api/public/synonyms/cid/0", name="/api/public/synonyms/cid/0")


class ActiveBidderUser(CappedFastHttpUser):
    weight = 9 if _HYPER else 12
    wait_time = between(0.05, 0.20) if _HYPER else between(1.0, 2.5)

    def on_start(self) -> None:
        acct = random.choice(MEMBERS)
        self.headers = {"Authorization": f"Bearer {acct['token']}"}

    def _place_bid(self, aid: int, label: str, extra_jump: int = 0) -> None:
        with _PRICE_LOCK:
            amount = _PRICE_HINTS.get(aid, 1000) + extra_jump
        with self.cpost_catch(
            f"/api/auctions/{aid}/bids",
            json={"amount": amount},
            headers=self.headers,
            name=label,
        ) as resp:
            text = resp.text or ""
            if resp.status_code in (200, 201):
                cur = int(resp.json().get("CurrentPrice", amount))
                with _PRICE_LOCK:
                    _PRICE_HINTS[aid] = max(_PRICE_HINTS.get(aid, cur), cur + 50)
                resp.success()
            elif resp.status_code == 409:
                try:
                    data = resp.json()
                except Exception:
                    data = {}
                latest = data.get("latest_auction") or {}
                if latest.get("MinNextBid") is not None:
                    needed = int(latest["MinNextBid"])
                    with _PRICE_LOCK:
                        _PRICE_HINTS[aid] = max(_PRICE_HINTS.get(aid, needed), needed)
                else:
                    m = _MIN_BID_RE.search(text)
                    if m:
                        needed = int(m.group(1))
                        with _PRICE_LOCK:
                            _PRICE_HINTS[aid] = max(_PRICE_HINTS.get(aid, needed), needed)
                if "已結束" in text or "暫停" in text or data.get("bid_failed") is True:
                    resp.success()
                else:
                    resp.failure(f"409 missing structured bid_failed/reason: {text[:120]}")
            else:
                resp.failure(f"Unexpected status {resp.status_code}: {text[:120]}")

    @task(4)
    def bid_hot_auction(self) -> None:
        jump = random.choice((500, 1000, 2000)) if random.random() < 0.15 else 0
        self._place_bid(random.choice(HOT_AIDS), "/api/auctions/[hot]/bids", extra_jump=jump)

    @task(4)
    def bid_open_auction(self) -> None:
        self._place_bid(random.choice(OPEN_AIDS), "/api/auctions/[open]/bids")

    @task(2)
    def add_comment(self) -> None:
        aid = random.choice(OPEN_AIDS)
        self.cpost(
            f"/api/auctions/{aid}/comments",
            json={"content": "Locust 2000-VU 壓測提問：功能是否正常？"},
            headers=self.headers,
            name="/api/auctions/[aid]/comments",
        )

    @task(2)
    def my_bids(self) -> None:
        self.cget("/api/me/bids", headers=self.headers, name="/api/me/bids")

    @task(1)
    def probe_paused(self) -> None:
        aid = random.choice(PAUSED_AIDS)
        with self.cpost_catch(
            f"/api/auctions/{aid}/bids",
            json={"amount": 1500},
            headers=self.headers,
            name="/api/auctions/[paused]/bids",
        ) as resp:
            if resp.status_code == 409:
                resp.success()
            else:
                resp.failure(f"Paused item returned {resp.status_code}, expected 409")


class AuthAndAdminUser(CappedFastHttpUser):
    weight = 1 if _HYPER else 3
    wait_time = between(0.20, 0.50) if _HYPER else between(1.5, 3.0)

    def on_start(self) -> None:
        self.acct = random.choice(ADMINS)
        self.headers = {"Authorization": f"Bearer {self.acct['token']}"}

    @task(6)
    def auth_me(self) -> None:
        self.cget("/api/auth/me", headers=self.headers, name="/api/auth/me")

    @task(3)
    def admin_auctions(self) -> None:
        self.cget("/api/admin/auctions", headers=self.headers, name="/api/admin/auctions")

    @task(2)
    def my_listings(self) -> None:
        self.cget("/api/me/listings", headers=self.headers, name="/api/me/listings")

    @task(1)
    def login_valid(self) -> None:
        self.cpost(
            "/api/auth/login",
            json={"account": self.acct["account"], "password": "PerfPass123!"},
            name="/api/auth/login",
        )


class StepLoadShape(LoadTestShape):
    """動態階梯加壓（standard 90s 或 hyper 60s；同時在途請求鎖定 <= PERF_MAX_INFLIGHT）。"""

    _duration_sec = int(os.getenv("PERF_DURATION_SEC", "60" if _HYPER else "90"))
    if PERF_MAX_USERS <= 800:
        stages = [
            {"duration": 15, "users": max(1, round(PERF_MAX_USERS * 0.25)), "spawn_rate": 40},
            {"duration": 30, "users": max(1, round(PERF_MAX_USERS * 0.625)), "spawn_rate": 60},
            {"duration": max(31, _duration_sec), "users": PERF_MAX_USERS, "spawn_rate": 60},
        ]
    elif _HYPER:
        stages = [
            {"duration": 10, "users": max(1, round(PERF_MAX_USERS * 0.25)), "spawn_rate": max(100, round(PERF_MAX_USERS * 0.08))},
            {"duration": 20, "users": max(1, round(PERF_MAX_USERS * 0.60)), "spawn_rate": max(150, round(PERF_MAX_USERS * 0.12))},
            {"duration": max(21, _duration_sec), "users": PERF_MAX_USERS, "spawn_rate": max(200, round(PERF_MAX_USERS * 0.16))},
        ]
    else:
        stages = [
            {"duration": 15, "users": max(1, round(PERF_MAX_USERS * 0.25)), "spawn_rate": 100},
            {"duration": 30, "users": max(1, round(PERF_MAX_USERS * 0.60)), "spawn_rate": 150},
            {"duration": max(31, _duration_sec), "users": PERF_MAX_USERS, "spawn_rate": 200},
        ]

    def tick(self):
        run_time = self.get_run_time()
        for stage in self.stages:
            if run_time < stage["duration"]:
                return stage["users"], stage["spawn_rate"]
        return None
