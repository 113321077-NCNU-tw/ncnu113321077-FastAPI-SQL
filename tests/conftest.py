"""整合測試：直接打真的資料庫（AuctionDB）。會新增測試用會員與拍賣，請勿在正式資料庫執行。
執行：venv\\Scripts\\pytest -v
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

PASSWORD = "Test-Passw0rd!"
ADMIN_ACCOUNT = "admin"
ADMIN_PASS = "Passw0rd!"

_ADMIN_TOKEN_CACHE: str | None = None
_CREATED_TEST_AUCTIONS: list[int] = []


def anon_client() -> TestClient:
    return TestClient(app)


def _get_admin_token() -> str:
    global _ADMIN_TOKEN_CACHE
    if _ADMIN_TOKEN_CACHE is None:
        c = anon_client()
        r = c.post("/api/auth/login", json={"account": ADMIN_ACCOUNT, "password": ADMIN_PASS})
        assert r.status_code == 200, r.text
        _ADMIN_TOKEN_CACHE = r.json()["access_token"]
    return _ADMIN_TOKEN_CACHE


def admin_client() -> TestClient:
    token = _get_admin_token()
    c = TestClient(app)
    c.cookies.set("access_token", token)
    c.headers.update({"Authorization": f"Bearer {token}"})
    return c


def new_client() -> TestClient:
    """預設以 Admin 身分進行測試與查詢（確保可檢視／操作測試用商品）。"""
    return admin_client()


def register_and_login(prefix: str = "t", as_admin: bool = True) -> tuple[TestClient, dict]:
    c = anon_client()
    account = f"{prefix}_{uuid.uuid4().hex[:10]}"
    r = c.post("/api/auth/register", json={
        "account": account, "email": f"{account}@test.local", "display_name": account, "password": PASSWORD})
    assert r.status_code == 201, r.text
    member_id = r.json()["MemberID"]

    if as_admin:
        rp = admin_client().patch(f"/api/admin/members/{member_id}", json={"role_id": 1})
        assert rp.status_code == 200, rp.text

    r = c.post("/api/auth/login", json={"account": account, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c, r.json()


def create_auction(client: TestClient, **overrides) -> int:
    body = {
        "category_id": 13,                      # 記憶體
        "title": "測試用 DDR5 記憶體",
        "item_condition": "Good",
        "original_brand": "TestBrand",
        "original_model": "T-1",
        "original_url": "https://example.com/t-1",
        "start_price": 1000,
        "bid_increment": 10,
        "duration_minutes": 60,
        "specs": [{"key": "ram_type", "value": "DDR5"}, {"key": "ram_capacity_gb", "value": "32"}],
        "images": ["https://placehold.co/100x100/png"],
        "is_test": True,
        "bidding_paused": True,
    }
    body.update(overrides)
    r = client.post("/api/auctions", json=body)
    assert r.status_code == 201, r.text
    aid = r.json()["AuctionID"]
    if body.get("is_test", True):
        _CREATED_TEST_AUCTIONS.append(aid)
    return aid


@pytest.fixture(autouse=True)
def _ensure_test_auctions_paused_after_test():
    yield
    if _CREATED_TEST_AUCTIONS:
        adm = admin_client()
        while _CREATED_TEST_AUCTIONS:
            aid = _CREATED_TEST_AUCTIONS.pop()
            adm.post(f"/api/admin/auctions/{aid}/bidding-pause", json={"bidding_paused": True, "is_test": True})


@pytest.fixture(scope="session")
def seller():
    return register_and_login("seller", as_admin=True)


@pytest.fixture(scope="session")
def bidders():
    return [register_and_login("bidder", as_admin=True) for _ in range(5)]


@pytest.fixture(scope="session")
def regular_member():
    return register_and_login("member", as_admin=False)
