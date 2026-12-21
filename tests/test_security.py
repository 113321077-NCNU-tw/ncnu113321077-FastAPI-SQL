"""資安測試：SQL injection、method/arg/type 檢查、BOLA、RBAC、JWT 竄改、測試用商品 Admin 隔離與暫停競標"""
from conftest import admin_client, anon_client, create_auction, new_client, register_and_login


def test_sql_injection_is_rejected():
    c = new_client()
    r = c.get("/api/public/category/pcid/20' OR '1'='1")
    assert r.status_code == 400


def test_method_and_arg_whitelist():
    c = new_client()
    assert c.get("/api/public/member/mid/1").status_code == 404          # 不存在的 method
    assert c.get("/api/public/auction/cid/1").status_code == 404         # method 綁定 aid，不能換成 cid
    assert c.get("/api/public/auction/aid/abc").status_code == 400       # 型別錯誤


def test_public_view_does_not_leak_sensitive_columns():
    c = new_client()
    auction = c.get("/api/public/auction/aid/1").json()
    assert "ReservePrice" not in auction                  # 底價不公開，只公開 ReserveMet
    bids = c.get("/api/public/bids/aid/1").json()
    assert bids and all("BidderID" not in b and "***" in b["BidderMask"] for b in bids)


def test_requires_login():
    c = anon_client()
    assert c.post("/api/auctions/1/bids", json={"amount": 99999}).status_code == 401
    assert c.get("/api/me/listings").status_code == 401


def test_tampered_jwt_is_rejected(seller):
    client, _ = seller
    token = client.cookies.get("access_token")
    tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    c = anon_client()
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"})
    assert r.status_code == 401


def test_member_cannot_call_admin_api(regular_member):
    client, _ = regular_member
    assert client.get("/api/admin/reports").status_code == 403
    assert client.get("/api/admin/auctions").status_code == 403


def test_bola_cannot_use_other_members_device(seller, bidders):
    seller_client, _ = seller
    other_client, _ = bidders[0]
    r = other_client.post("/api/me/devices", json={
        "category_id": 12, "name": "別人的主機板", "specs": [{"key": "cpu_socket", "value": "AM5"}]})
    assert r.status_code == 201
    device_id = r.json()["DeviceID"]
    # seller 拿別人的 device_id 來查 → 404（不透露該設備存在）
    r = seller_client.get("/api/auctions/1/compatibility", params={"device_id": device_id})
    assert r.status_code == 404
    # 也不能刪別人的設備
    assert seller_client.delete(f"/api/me/devices/{device_id}").status_code == 404


def test_seller_cannot_bid_own_item(seller):
    client, _ = seller
    aid = create_auction(client, bidding_paused=False)
    r = client.post(f"/api/auctions/{aid}/bids", json={"amount": 1000})
    assert r.status_code == 403


def test_test_item_only_admin_and_bidding_paused(seller, bidders, regular_member):
    """測試用商品僅限 Admin 檢視與使用，預設暫停競標服務且非 Admin 一律拒絕。"""
    seller_client, _ = seller
    other_admin, _ = bidders[1]
    member_client, _ = regular_member
    anon = anon_client()

    # 1. 一般會員不能上架測試用商品或暫停競標商品
    bad_create = member_client.post("/api/auctions", json={
        "category_id": 13, "title": "偷建測試品", "item_condition": "Good",
        "original_brand": "X", "original_model": "Y", "original_url": "https://example.com",
        "start_price": 100, "duration_minutes": 60,
        "specs": [{"key": "ram_type", "value": "DDR5"}, {"key": "ram_capacity_gb", "value": "32"}],
        "is_test": True,
    })
    assert bad_create.status_code == 403

    # 2. Admin 建立的測試用商品（預設 IsTest=True, BiddingPaused=True）
    test_aid = create_auction(seller_client, title="Admin 隔離測試商品")

    # 未登入與一般會員：列表看不到、單筆 404、子資料 404
    for cli in (anon, member_client):
        lst = cli.get("/api/public/auctionlist/cid/0").json()
        assert all(row["aid"] != test_aid for row in lst)
        assert cli.get(f"/api/public/auction/aid/{test_aid}").status_code == 404
        assert cli.get(f"/api/public/specs/aid/{test_aid}").status_code == 404
        assert cli.get(f"/api/public/comments/aid/{test_aid}").status_code == 404
        assert cli.post(f"/api/auctions/{test_aid}/compatibility/custom", json={"free_text": "B650"}).status_code == 403

    # 一般會員無法對測試商品留言、檢舉或出價
    assert member_client.post(f"/api/auctions/{test_aid}/comments", json={"content": "hi"}).status_code == 403
    assert member_client.post(f"/api/auctions/{test_aid}/bids", json={"amount": 1000}).status_code == 403

    # Admin 看得到且可用相容性檢查、留言與後台管理清單
    adm = admin_client()
    assert any(row["aid"] == test_aid and row["IsTest"] and row["BiddingPaused"]
               for row in adm.get("/api/public/auctionlist/cid/0").json())
    detail = adm.get(f"/api/public/auction/aid/{test_aid}").json()
    assert detail["IsTest"] is True and detail["BiddingPaused"] is True
    assert adm.post(f"/api/auctions/{test_aid}/compatibility/custom", json={"free_text": "B650"}).status_code == 200
    assert adm.post(f"/api/auctions/{test_aid}/comments", json={"content": "Admin 測試留言"}).status_code == 201

    # 3. 預設暫停競標服務 → 即使是 Admin 出價也應回 409
    r_paused = other_admin.post(f"/api/auctions/{test_aid}/bids", json={"amount": 1000})
    assert r_paused.status_code == 409, r_paused.text

    # Admin 暫時恢復競標後可出價，再切回暫停又會擋下
    assert adm.post(f"/api/admin/auctions/{test_aid}/bidding-pause", json={"bidding_paused": False}).status_code == 200
    assert other_admin.post(f"/api/auctions/{test_aid}/bids", json={"amount": 1000}).status_code == 201
    assert adm.post(f"/api/admin/auctions/{test_aid}/bidding-pause", json={"bidding_paused": True}).status_code == 200
    assert other_admin.post(f"/api/auctions/{test_aid}/bids", json={"amount": 1050}).status_code == 409


def test_admin_patch_member_merged_endpoint(regular_member):
    """合併後的 PATCH /api/admin/members/{id} 可調整狀態與角色，並立即失效快取；舊路由應為 404。"""
    member_cli, _ = regular_member
    target_cli, target_info = register_and_login("patch_m", as_admin=False)
    target_id = target_info["MemberID"]
    adm = admin_client()

    # 非管理員呼叫應回 403
    assert member_cli.patch(f"/api/admin/members/{target_id}", json={"status": "Suspended"}).status_code == 403
    # 空 body 應被 Pydantic 驗證拒收 422
    assert adm.patch(f"/api/admin/members/{target_id}", json={}).status_code == 422

    # 停權應立即失效會員快取並阻擋 /api/auth/me
    r_susp = adm.patch(f"/api/admin/members/{target_id}", json={"status": "Suspended"})
    assert r_susp.status_code == 200 and r_susp.json()["Status"] == "Suspended"
    assert target_cli.get("/api/auth/me").status_code == 403

    # 同一次請求同時恢復 Active 並升為 Admin
    r_both = adm.patch(f"/api/admin/members/{target_id}", json={"status": "Active", "role_id": 1})
    assert r_both.status_code == 200
    assert r_both.json()["Status"] == "Active" and r_both.json()["RoleID"] == 1
    me_res = target_cli.get("/api/auth/me")
    assert me_res.status_code == 200 and me_res.json()["RoleName"] == "Admin"

    # 舊版拆分的 /status 與 /role 端點已移除（落入根目錄 StaticFiles 拒收 POST，回傳 405）
    assert adm.post(f"/api/admin/members/{target_id}/status", json={"status": "Suspended"}).status_code == 405
    assert adm.post(f"/api/admin/members/{target_id}/role", json={"role_id": 2}).status_code == 405
