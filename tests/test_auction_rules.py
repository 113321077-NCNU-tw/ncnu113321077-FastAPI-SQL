"""商業規則與一致性測試"""
from concurrent.futures import ThreadPoolExecutor
import uuid

from conftest import anon_client, create_auction, new_client
from app.core.db import query_view


def test_concurrent_bids_stay_consistent(seller, bidders):
    """5 個人同時各出 6 次價（共 30 個 request 同時送出）：
    - 不會有兩筆同金額（UNIQUE）
    - Auction.CurrentPrice = Bid 表最高價、BidCount = Bid 表筆數
    - 每筆成功的出價都 >= 前一筆 + 增額"""
    seller_client, _ = seller
    aid = create_auction(seller_client, start_price=1000, bid_increment=10, bidding_paused=False)

    def bid(args):
        client, amount = args
        return client.post(f"/api/auctions/{aid}/bids", json={"amount": amount}).status_code

    jobs = [(bidders[i % 5][0], 1000 + 10 * n) for n, i in enumerate(range(30))]
    with ThreadPoolExecutor(max_workers=30) as pool:
        codes = list(pool.map(bid, jobs))

    assert set(codes) <= {201, 409}, codes
    ok = codes.count(201)
    bids = new_client().get(f"/api/public/bids/aid/{aid}").json()
    auction = new_client().get(f"/api/public/auction/aid/{aid}").json()

    assert len(bids) == ok == auction["BidCount"]
    assert auction["CurrentPrice"] == max(b["Amount"] for b in bids)
    amounts = sorted(b["Amount"] for b in bids)
    assert len(amounts) == len(set(amounts))
    assert all(b - a >= 10 for a, b in zip(amounts, amounts[1:]))
    assert sum(1 for b in bids if b["IsHighest"]) == 1


def test_bid_within_last_window_extends_end_time(seller, bidders):
    seller_client, _ = seller
    # 拍賣 1 分鐘 < 延標視窗 2 分鐘 → 第一筆出價就會觸發延標
    aid = create_auction(seller_client, duration_minutes=1, bidding_paused=False)
    before = new_client().get(f"/api/public/auction/aid/{aid}").json()
    r = bidders[0][0].post(f"/api/auctions/{aid}/bids", json={"amount": 1000})
    assert r.status_code == 201 and r.json()["Extended"] is True
    after = new_client().get(f"/api/public/auction/aid/{aid}").json()
    assert after["EndTime"] > before["EndTime"]
    assert after["ExtendCount"] == 1
    assert after["OriginalEndTime"] == before["OriginalEndTime"]       # 原定時間保留，可追溯


def test_comment_count_includes_hidden_comments(seller, bidders):
    seller_client, _ = seller
    aid = create_auction(seller_client)
    for text in ("第一則", "第二則"):
        assert bidders[1][0].post(f"/api/auctions/{aid}/comments", json={"content": text}).status_code == 201
    auction = new_client().get(f"/api/public/auction/aid/{aid}").json()
    comments = new_client().get(f"/api/public/comments/aid/{aid}").json()
    assert auction["CommentCount"] == len(comments) == 2


def test_cancel_only_without_bids(seller, bidders):
    seller_client, _ = seller
    aid = create_auction(seller_client, bidding_paused=False)
    assert bidders[2][0].post(f"/api/auctions/{aid}/cancel").status_code == 403    # 不是賣家
    assert bidders[2][0].post(f"/api/auctions/{aid}/bids", json={"amount": 1000}).status_code == 201
    assert seller_client.post(f"/api/auctions/{aid}/cancel").status_code == 409    # 已有人出價


def test_missing_required_spec_is_rejected(seller):
    seller_client, _ = seller
    r = seller_client.post("/api/auctions", json={
        "category_id": 14, "title": "缺規格的顯示卡", "item_condition": "Good",
        "original_brand": "X", "original_model": "Y", "original_url": "https://example.com",
        "start_price": 100, "duration_minutes": 60, "specs": [{"key": "gpu_length_mm", "value": "300"}]})
    assert r.status_code == 400


def test_new_images_are_pending_until_reviewed(seller):
    seller_client, _ = seller
    aid = create_auction(seller_client)
    assert new_client().get(f"/api/public/images/aid/{aid}").json() == []
    pending = query_view("vd_admin_pending_image", {"aid": aid})
    assert len(pending) == 1


def test_compatibility_custom_fault_tolerance_and_multilang(seller):
    """自訂相容性檢查：多餘空白 / 大小寫 / 全形字元 / 中英日多語同義詞 / 單位換算"""
    seller_client, _ = seller
    c = new_client()

    cpu_aid = create_auction(
        seller_client,
        category_id=11,
        title="相容測試 AM5 CPU",
        specs=[{"key": "cpu_socket", "value": "am5"}],   # 測試上架規格也支援容錯正規化
    )
    lens_aid = create_auction(
        seller_client,
        category_id=32,
        title="相容測試 Sony E 鏡頭",
        specs=[{"key": "mount", "value": "Sony E"}],
    )
    gpu_aid = create_auction(
        seller_client,
        category_id=14,
        title="相容測試 242mm 顯卡",
        specs=[{"key": "gpu_length_mm", "value": "24.2cm"}, {"key": "gpu_recommended_psu_w", "value": "650W"}],
    )

    # 1. 空白 + 連字號 + 多餘中文贅詞 + 全形英數
    for val in ("  am - 5 腳位 ", "ＡＭ５"):
        r = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom",
                   json={"device_category_id": 12, "specs": [{"key": "cpu_socket", "value": val}]})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["overall"] == "相容", (val, data)
        assert data["details"][0]["DeviceValue"] == "AM5"
        assert data["details"][0]["MatchNote"]

    # 2. 中英日多語系同義詞
    for body in (
        {"free_text": "索尼 e 接環"},
        {"free_text": "ソニー Eマウント"},
        {"device_category_id": 31, "specs": [{"key": "mount", "value": "E-mount"}]},
    ):
        r = c.post(f"/api/auctions/{lens_aid}/compatibility/custom", json=body)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["overall"] == "相容", (body, data)
        assert data["details"][0]["DeviceValue"] == "Sony E"

    # 3. 自由文字數值擷取與單位換算（33 公分 -> 330 mm，750 瓦 -> 750 W）
    r = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom",
               json={"free_text": "機殼 33 公分，電供 750 瓦"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["overall"] == "相容", data
    assert len(data["details"]) == 2
    vals = {d["DeviceSpecName"]: float(d["DeviceValue"]) for d in data["details"]}
    assert vals["機殼最大顯卡長度"] == 330.0
    assert vals["電源瓦數"] == 750.0

    # 4. 公開字典 View 可查詢
    syn_res = c.get("/api/public/synonyms/cid/0")
    assert syn_res.status_code == 200
    assert len(syn_res.json()) > 50


def test_compatibility_custom_keyword_detection_and_numeric_tolerance(seller):
    """自訂相容性檢查：硬體型號關鍵字偵測 + 板型階層 + 數值容錯比例"""
    seller_client, _ = seller
    c = new_client()

    cpu_aid = create_auction(
        seller_client, category_id=11, title="關鍵字測試 AM5 CPU",
        specs=[{"key": "cpu_socket", "value": "AM5"}],
    )
    lens_aid = create_auction(
        seller_client, category_id=32, title="關鍵字測試 Sony E 鏡頭",
        specs=[{"key": "mount", "value": "Sony E"}],
    )
    gpu_aid = create_auction(
        seller_client, category_id=14, title="數值容錯測試 650W 顯卡",
        specs=[{"key": "gpu_length_mm", "value": "242"}, {"key": "gpu_recommended_psu_w", "value": "650"}],
    )
    mb_aid = create_auction(
        seller_client, category_id=12, title="板型階層測試 mATX 主機板",
        specs=[{"key": "cpu_socket", "value": "AM5"}, {"key": "ram_type", "value": "DDR5"}, {"key": "mb_form_factor", "value": "mATX"}],
    )

    # 1. 型號關鍵字偵測（B650 -> AM5 相容；Z790 -> LGA1700 不相容）
    r_ok = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom", json={"free_text": "華碩 B650 主機板"})
    assert r_ok.status_code == 200
    assert r_ok.json()["overall"] == "相容", r_ok.json()
    assert r_ok.json()["details"][0]["DeviceValue"] == "AM5"

    r_bad = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom", json={"free_text": "我有 Intel Z790 主機板"})
    assert r_bad.status_code == 200
    assert r_bad.json()["overall"] == "不相容", r_bad.json()
    assert r_bad.json()["details"][0]["DeviceValue"] == "LGA1700"

    # 2. 相機型號關鍵字（Sony A7M4 -> Sony E 相容；Canon EOS R5 -> Canon RF 不相容且不誤觸 E）
    r_cam_ok = c.post(f"/api/auctions/{lens_aid}/compatibility/custom", json={"free_text": "我有 Sony A7M4 機身"})
    assert r_cam_ok.status_code == 200 and r_cam_ok.json()["overall"] == "相容"

    r_cam_bad = c.post(f"/api/auctions/{lens_aid}/compatibility/custom", json={"free_text": "Canon EOS R5 機身"})
    assert r_cam_bad.status_code == 200
    assert r_cam_bad.json()["overall"] == "不相容", r_cam_bad.json()
    assert r_cam_bad.json()["details"][0]["DeviceValue"] == "Canon RF"

    # 3. 數值容錯（620W 配 650W：0% 嚴格不相容，5% 容錯通過）
    r_strict = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom", json={
        "device_category_id": 15,
        "specs": [{"key": "psu_watt", "value": "620W"}],
        "tolerance_pct": 0,
    })
    assert r_strict.status_code == 200 and r_strict.json()["overall"] == "不相容"

    r_tol = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom", json={
        "device_category_id": 15,
        "specs": [{"key": "psu_watt", "value": "620W"}],
        "tolerance_pct": 5,
    })
    assert r_tol.status_code == 200 and r_tol.json()["overall"] == "相容", r_tol.json()

    # 4. 多規則自由文字一次比對（mATX 主機板搭配 7800X3D + 五代記憶體 + 標準大板 ATX 機殼）
    r_multi = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "7800X3D 五代記憶體 大板機殼"})
    assert r_multi.status_code == 200
    mdata = r_multi.json()
    assert mdata["overall"] == "相容", mdata
    assert len(mdata["details"]) == 3


def test_compatibility_community_abbreviations(seller):
    """常見論壇/社群簡稱：D4/D5、4070s/4070ts/5090、78x3d/147k、A74/R62/Z63/XT5、NR200/GX850/HD600"""
    seller_client, _ = seller
    c = new_client()

    cpu_aid = create_auction(
        seller_client, category_id=11, title="簡稱測試 AM5 CPU",
        specs=[{"key": "cpu_socket", "value": "AM5"}],
    )
    mb_aid = create_auction(
        seller_client, category_id=12, title="簡稱測試 B650 主機板",
        specs=[{"key": "cpu_socket", "value": "AM5"}, {"key": "ram_type", "value": "DDR5"}, {"key": "mb_form_factor", "value": "ATX"}],
    )
    ram_d4_aid = create_auction(
        seller_client, category_id=13, title="簡稱測試 D4 記憶體",
        specs=[{"key": "ram_type", "value": "DDR4"}, {"key": "ram_capacity_gb", "value": "32"}],
    )
    psu_aid = create_auction(
        seller_client, category_id=15, title="簡稱測試 650W 電供",
        specs=[{"key": "psu_watt", "value": "650"}],
    )
    case_aid = create_auction(
        seller_client, category_id=16, title="簡稱測試 280mm 機殼",
        specs=[{"key": "case_max_gpu_length_mm", "value": "280"}, {"key": "case_form_factor", "value": "ATX"}],
    )
    lens_aid = create_auction(
        seller_client, category_id=32, title="簡稱測試 Sony E 鏡頭",
        specs=[{"key": "mount", "value": "Sony E"}],
    )

    # 1. D4 / B760D4 / D5 簡稱
    for ft in ("D4", "B760D4"):
        r = c.post(f"/api/auctions/{ram_d4_aid}/compatibility/custom", json={"free_text": ft})
        assert r.status_code == 200 and r.json()["overall"] == "相容", (ft, r.json())
        assert r.json()["details"][0]["DeviceValue"] == "DDR4"

    # B650 + D4: 明確指定 D4 時不可被 B650 晶片組推論蓋過
    r_d4_bad = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "B650 + D4"})
    assert r_d4_bad.status_code == 200
    assert r_d4_bad.json()["overall"] == "不相容", r_d4_bad.json()
    res_map = {d["DeviceSpecName"]: d["Result"] for d in r_d4_bad.json()["details"]}
    assert res_map["記憶體規格"] == "不相容"

    r_mb_ok = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "78x3d + D5 + 大板"})
    assert r_mb_ok.status_code == 200 and r_mb_ok.json()["overall"] == "相容", r_mb_ok.json()

    # 2. CPU 簡稱（147k -> LGA1700；78x3d -> AM5）
    r_147k = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom", json={"free_text": "147k"})
    assert r_147k.status_code == 200 and r_147k.json()["overall"] == "不相容"
    assert r_147k.json()["details"][0]["DeviceValue"] == "LGA1700"

    # 3. 顯卡簡稱：不自動帶入瓦數與卡長判相容（維持「資料不足」並附上 ⚠️ 黃字參考提示）；搭配明確數值才判定相容
    r_psu_4070s = c.post(f"/api/auctions/{psu_aid}/compatibility/custom", json={"free_text": "4070s"})
    assert r_psu_4070s.status_code == 200 and r_psu_4070s.json()["overall"] == "資料不足", r_psu_4070s.json()
    d_psu_s = r_psu_4070s.json()["details"][0]
    assert d_psu_s["DeviceValue"] is None
    assert "⚠️" in d_psu_s["MatchNote"] and "650W" in d_psu_s["MatchNote"]

    r_psu_4070ts = c.post(f"/api/auctions/{psu_aid}/compatibility/custom", json={"free_text": "4070ts"})
    assert r_psu_4070ts.status_code == 200 and r_psu_4070ts.json()["overall"] == "資料不足", r_psu_4070ts.json()
    d_psu_ts = r_psu_4070ts.json()["details"][0]
    assert d_psu_ts["DeviceValue"] is None
    assert "⚠️" in d_psu_ts["MatchNote"] and "700~750W" in d_psu_ts["MatchNote"]

    r_case_4070s = c.post(f"/api/auctions/{case_aid}/compatibility/custom", json={"free_text": "4070s"})
    assert r_case_4070s.status_code == 200 and r_case_4070s.json()["overall"] == "資料不足", r_case_4070s.json()
    d_case_s = r_case_4070s.json()["details"][0]
    assert d_case_s["DeviceValue"] is None
    assert "⚠️" in d_case_s["MatchNote"] and "242mm" in d_case_s["MatchNote"]

    r_case_4070ts = c.post(f"/api/auctions/{case_aid}/compatibility/custom", json={"free_text": "4070ts"})
    assert r_case_4070ts.status_code == 200 and r_case_4070ts.json()["overall"] == "資料不足", r_case_4070ts.json()
    d_case_ts = r_case_4070ts.json()["details"][0]
    assert d_case_ts["DeviceValue"] is None
    assert "⚠️" in d_case_ts["MatchNote"] and "300~336mm" in d_case_ts["MatchNote"]

    # 若明確輸入瓦數 / 長度（例如 "4070s 650W" 或 "4070s 242mm"），則依明確數值判定相容
    r_psu_explicit = c.post(f"/api/auctions/{psu_aid}/compatibility/custom", json={"free_text": "4070s 650W"})
    assert r_psu_explicit.status_code == 200 and r_psu_explicit.json()["overall"] == "相容", r_psu_explicit.json()
    r_case_explicit = c.post(f"/api/auctions/{case_aid}/compatibility/custom", json={"free_text": "4070s 242mm"})
    assert r_case_explicit.status_code == 200 and r_case_explicit.json()["overall"] == "相容", r_case_explicit.json()

    # 結構化欄位若直接輸入顯卡簡稱 4070s，一樣回傳資料不足＋⚠️提示（不拋 400、不自動判相容）
    r_struct_hint = c.post(
        f"/api/auctions/{case_aid}/compatibility/custom",
        json={"device_category_id": 14, "specs": [{"key": "gpu_length_mm", "value": "4070s"}]},
    )
    assert r_struct_hint.status_code == 200 and r_struct_hint.json()["overall"] == "資料不足", r_struct_hint.json()
    assert "⚠️" in r_struct_hint.json()["details"][0]["MatchNote"]

    # 4. 攝影簡稱（A74 相容；R62 / Z63 / XT5 不相容且分別對應 Canon RF / Nikon Z / Fujifilm X）
    assert c.post(f"/api/auctions/{lens_aid}/compatibility/custom", json={"free_text": "A74"}).json()["overall"] == "相容"
    for txt, exp in (("R62", "Canon RF"), ("Z63", "Nikon Z"), ("XT5", "Fujifilm X")):
        rr = c.post(f"/api/auctions/{lens_aid}/compatibility/custom", json={"free_text": txt})
        assert rr.status_code == 200 and rr.json()["overall"] == "不相容"
        assert rr.json()["details"][0]["DeviceValue"] == exp, (txt, rr.json())


def test_compatibility_pcie_and_unrelated_rules(seller, bidders):
    """主機板↔顯卡 PCIe 雙向規則、GPU 部分相容、雙向「無適用規則」與閃燈機身簡稱"""
    seller_client, _ = seller
    buyer_client, _ = bidders[0]
    c = new_client()

    cpu_aid = create_auction(seller_client, category_id=11, title="規則測試 7800X3D", specs=[{"key": "cpu_socket", "value": "AM5"}])
    mb_aid = create_auction(
        seller_client, category_id=12, title="規則測試 B650 主機板",
        specs=[{"key": "cpu_socket", "value": "AM5"}, {"key": "ram_type", "value": "DDR5"}, {"key": "mb_form_factor", "value": "mATX"}],
    )
    ram_aid = create_auction(
        seller_client, category_id=13, title="規則測試 DDR5 記憶體",
        specs=[{"key": "ram_type", "value": "DDR5"}, {"key": "ram_capacity_gb", "value": "32"}],
    )
    gpu_aid = create_auction(
        seller_client, category_id=14, title="規則測試 RTX 4070 Ti Super",
        specs=[{"key": "gpu_length_mm", "value": "310"}, {"key": "gpu_recommended_psu_w", "value": "700"}],
    )
    cam_aid = create_auction(
        seller_client, category_id=31, title="規則測試 Sony A7CR",
        specs=[{"key": "mount", "value": "Sony E"}, {"key": "sensor_format", "value": "全片幅"}, {"key": "flash_hotshoe", "value": "Sony"}],
    )
    lens_aid = create_auction(seller_client, category_id=32, title="規則測試 Sony E 鏡頭", specs=[{"key": "mount", "value": "Sony E"}])
    flash_aid = create_auction(seller_client, category_id=33, title="規則測試 Sony 閃燈", specs=[{"key": "flash_hotshoe", "value": "Sony"}])
    hp_aid = create_auction(seller_client, category_id=21, title="規則測試 HD600", specs=[{"key": "headphone_impedance_ohm", "value": "300"}])

    # 1. B650 主機板介面輸入 4070ts → 相容（PCIe x16 插槽通用，並附 ⚠️ 提醒）
    r_mb_gpu = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "4070ts"})
    assert r_mb_gpu.status_code == 200
    assert r_mb_gpu.json()["overall"] == "相容", r_mb_gpu.json()
    assert len(r_mb_gpu.json()["details"]) == 1
    assert r_mb_gpu.json()["details"][0]["DeviceValue"] == "PCIe x16"
    assert "⚠️" in r_mb_gpu.json()["details"][0]["MatchNote"]

    # 相關但不相容的輸入，必須確實輸出「不相容」（例如 4070ts + D4 在 DDR5 主機板上）
    r_mb_bad_ram = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "4070ts + D4"})
    assert r_mb_bad_ram.status_code == 200 and r_mb_bad_ram.json()["overall"] == "不相容", r_mb_bad_ram.json()

    # 2. 4070ts 顯卡介面輸入 B650 或 4070ts → 部分相容（PCIe 相容；機殼、電供維持資料不足）
    for q in ("B650", "4070ts"):
        r_gpu_partial = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom", json={"free_text": q})
        assert r_gpu_partial.status_code == 200
        gdata = r_gpu_partial.json()
        assert gdata["overall"] == "部分相容", (q, gdata)
        by_spec = {d["DeviceSpecName"]: d["Result"] for d in gdata["details"]}
        assert by_spec["PCIe 介面"] == "相容"
        assert by_spec["機殼最大顯卡長度"] == "資料不足"
        assert by_spec["電源瓦數"] == "資料不足"

    # 若一次補齊 B650 + NR200 + 850W → 相容
    r_gpu_all = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom", json={"free_text": "B650 + NR200 + 850W"})
    assert r_gpu_all.status_code == 200 and r_gpu_all.json()["overall"] == "相容", r_gpu_all.json()

    # 3. 雙向「無適用規則」：在 GPU 介面輸入相機/記憶體/CPU/耳機/無關字詞 → 無適用規則（不誤判資料不足）
    for unrelated in ("A7CR", "D4", "DDR5", "78x3d", "HD600", "隨便輸入"):
        rr = c.post(f"/api/auctions/{gpu_aid}/compatibility/custom", json={"free_text": unrelated})
        assert rr.status_code == 200
        assert rr.json()["overall"] == "無適用規則", (unrelated, rr.json())
        assert rr.json()["details"] == []

    # 對調：在相機/鏡頭/記憶體/CPU/耳機介面輸入 4070ts → 同樣回傳「無適用規則」
    for other_aid in (cam_aid, lens_aid, ram_aid, cpu_aid, hp_aid):
        rr = c.post(f"/api/auctions/{other_aid}/compatibility/custom", json={"free_text": "4070ts"})
        assert rr.status_code == 200
        assert rr.json()["overall"] == "無適用規則", (other_aid, rr.json())
        assert rr.json()["details"] == []

    # 4. 已儲存設備（fn_CheckCompatibility）行為一致：4070ts 對 A7CR = 無適用規則；4070ts 對 B650 = 相容
    d_cam = buyer_client.post("/api/me/devices", json={
        "category_id": 31, "name": "我的 Sony A7CR", "specs": [{"key": "mount", "value": "Sony E"}],
    }).json()["DeviceID"]
    d_mb = buyer_client.post("/api/me/devices", json={
        "category_id": 12, "name": "我的 B650 主機板", "specs": [{"key": "cpu_socket", "value": "AM5"}],
    }).json()["DeviceID"]

    r_saved_cam = buyer_client.get(f"/api/auctions/{gpu_aid}/compatibility", params={"device_id": d_cam})
    assert r_saved_cam.status_code == 200 and r_saved_cam.json()["overall"] == "無適用規則"
    r_saved_mb = buyer_client.get(f"/api/auctions/{gpu_aid}/compatibility", params={"device_id": d_mb})
    assert r_saved_mb.status_code == 200 and r_saved_mb.json()["overall"] == "相容"

    # 5. 閃光燈熱靴也支援常見機身簡稱，且無關品類同樣無適用規則
    assert c.post(f"/api/auctions/{flash_aid}/compatibility/custom", json={"free_text": "A7CR"}).json()["overall"] == "相容"
    assert c.post(f"/api/auctions/{flash_aid}/compatibility/custom", json={"free_text": "R62"}).json()["overall"] == "不相容"
    assert c.post(f"/api/auctions/{flash_aid}/compatibility/custom", json={"free_text": "4070ts"}).json()["overall"] == "無適用規則"

    # 6. 資料庫完整性與防碰撞：7800X3D 對 AM5 800 系列 (B850 等) vs Intel/AM4；防 7900XT/7700XT/DDR5-5600 誤判
    for ok_board in ("B850", "B850M", "B840", "X870E"):
        rk = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom", json={"free_text": ok_board})
        assert rk.status_code == 200 and rk.json()["overall"] == "相容", (ok_board, rk.json())
        assert rk.json()["details"][0]["DeviceValue"] == "AM5"

    for bad_board, exp_sock in (
        ("Z890", "LGA1851"), ("B860", "LGA1851"), ("H810", "LGA1851"),
        ("Z790", "LGA1700"), ("B760", "LGA1700"),
        ("B550", "AM4"), ("B560", "LGA1200"), ("Z390", "LGA1151"),
    ):
        rb = c.post(f"/api/auctions/{cpu_aid}/compatibility/custom", json={"free_text": bad_board})
        assert rb.status_code == 200 and rb.json()["overall"] == "不相容", (bad_board, rb.json())
        assert rb.json()["details"][0]["DeviceValue"] == exp_sock

    z790_aid = create_auction(
        seller_client, category_id=12, title="規則測試 Z790 主機板",
        specs=[{"key": "cpu_socket", "value": "LGA1700"}, {"key": "ram_type", "value": "DDR5"}, {"key": "mb_form_factor", "value": "ATX"}],
    )
    for rx_gpu in ("7900XT", "7700XT"):
        rg = c.post(f"/api/auctions/{z790_aid}/compatibility/custom", json={"free_text": rx_gpu})
        assert rg.status_code == 200 and rg.json()["overall"] == "相容", (rx_gpu, rg.json())
        assert len(rg.json()["details"]) == 1 and rg.json()["details"][0]["DeviceValue"] == "PCIe x16"

    r_ram_5600 = c.post(f"/api/auctions/{mb_aid}/compatibility/custom", json={"free_text": "DDR5-5600"})
    assert r_ram_5600.status_code == 200 and r_ram_5600.json()["overall"] == "相容", r_ram_5600.json()

    case_atx_aid = create_auction(
        seller_client, category_id=16, title="規則測試 ATX 機殼",
        specs=[{"key": "case_max_gpu_length_mm", "value": "340"}, {"key": "case_form_factor", "value": "ATX"}],
    )
    r_case_3080 = c.post(f"/api/auctions/{case_atx_aid}/compatibility/custom", json={"free_text": "3080"})
    assert r_case_3080.status_code == 200 and r_case_3080.json()["overall"] == "資料不足", r_case_3080.json()
    assert "⚠️" in r_case_3080.json()["details"][0]["MatchNote"]

    r_case_b850m = c.post(f"/api/auctions/{case_atx_aid}/compatibility/custom", json={"free_text": "B850M"})
    assert r_case_b850m.status_code == 200 and r_case_b850m.json()["overall"] == "相容", r_case_b850m.json()
    assert r_case_b850m.json()["details"][0]["DeviceValue"] == "mATX"

    r_hp_k7 = c.post(f"/api/auctions/{hp_aid}/compatibility/custom", json={"free_text": "K7"})
    assert r_hp_k7.status_code == 200 and r_hp_k7.json()["overall"] == "相容", r_hp_k7.json()


def test_deadline_extension_and_close_concurrency(seller, bidders):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from app.core.db import call_sp

    seller_client, _ = seller
    bidder_clients = [c for c, _ in bidders]

    aid = create_auction(
        seller_client,
        start_price=1000,
        bid_increment=100,
        duration_minutes=1,
        extend_window_sec=3,
        extend_sec=2,
        max_extend_count=2,
        bidding_paused=False,
    )

    r_timing = seller_client.post(
        f"/api/admin/auctions/{aid}/test-timing",
        json={"milliseconds_from_now": 2500},
    )
    assert r_timing.status_code == 200, r_timing.text

    stop_event = threading.Event()
    lock = threading.Lock()
    accepted_bids = []
    unexpected_errors = []
    highest_seen = {"amount": 1000}

    def bidder_worker(idx: int):
        client = bidder_clients[idx]
        deadline_guard = time.monotonic() + 12.0
        while not stop_event.is_set() and time.monotonic() < deadline_guard:
            with lock:
                amount = highest_seen["amount"] + 100 + (idx % 3) * 100
                highest_seen["amount"] = amount
            resp = client.post(f"/api/auctions/{aid}/bids", json={"amount": amount})
            if resp.status_code in (200, 201):
                data = resp.json()
                with lock:
                    accepted_bids.append((data.get("BidID"), data.get("CurrentPrice")))
                    highest_seen["amount"] = max(highest_seen["amount"], int(data.get("CurrentPrice", amount)))
            elif resp.status_code == 409:
                detail = resp.text
                if "結束" in detail or "Closed" in detail or "已成交" in detail or "已流標" in detail:
                    break
                r_cur = client.get(f"/api/public/auction/aid/{aid}")
                if r_cur.status_code == 200:
                    row = r_cur.json()
                    if isinstance(row, dict):
                        with lock:
                            highest_seen["amount"] = max(
                                highest_seen["amount"], int(row.get("CurrentPrice") or 1000)
                            )
                        if row.get("Status") != "Active":
                            break
            else:
                with lock:
                    unexpected_errors.append((resp.status_code, resp.text))
                break
            time.sleep(0.15)

    def closer_http_worker():
        time.sleep(1.5)
        deadline_guard = time.monotonic() + 14.0
        while not stop_event.is_set() and time.monotonic() < deadline_guard:
            resp = seller_client.post(f"/api/auctions/{aid}/close")
            if resp.status_code == 200:
                res = resp.json().get("Result")
                if res in ("Sold", "Unsold"):
                    stop_event.set()
                    break
            elif resp.status_code not in (409, 404):
                with lock:
                    unexpected_errors.append((resp.status_code, resp.text))
            time.sleep(0.2)

    def closer_batch_worker():
        time.sleep(1.6)
        deadline_guard = time.monotonic() + 14.0
        while not stop_event.is_set() and time.monotonic() < deadline_guard:
            try:
                call_sp("sp_CloseExpiredAuctions")
            except Exception as exc:
                with lock:
                    unexpected_errors.append(("sp", str(exc)))
            time.sleep(0.25)

    with ThreadPoolExecutor(max_workers=len(bidder_clients) + 4) as pool:
        futures = [pool.submit(bidder_worker, i) for i in range(len(bidder_clients))]
        futures.extend(pool.submit(closer_http_worker) for _ in range(3))
        futures.append(pool.submit(closer_batch_worker))
        for fut in futures:
            fut.result()

    # Ensure closed if closers raced just as last extension ended
    seller_client.post(f"/api/auctions/{aid}/close")

    assert not unexpected_errors, f"Unexpected errors during concurrency: {unexpected_errors}"
    assert len(accepted_bids) >= 2, f"Expected multiple accepted bids, got {accepted_bids}"

    r_snap = seller_client.get(f"/api/admin/auctions/{aid}/deadline-snapshot")
    assert r_snap.status_code == 200, r_snap.text
    snap = r_snap.json()

    assert snap["Status"] == "Sold", snap
    assert 1 <= snap["ExtendCount"] <= 2, snap
    assert snap["EndTime"] > snap["OriginalEndTime"], snap
    assert snap["LateBids"] == 0, snap
    assert snap["BidCount"] == snap["ActualBidRows"], snap
    assert snap["DealBuyerID"] == snap["TopBidderID"], snap
    assert snap["DealFinalPrice"] == snap["TopAmount"] == snap["CurrentPrice"], snap
    assert snap["DealWinningBidID"] == snap["HighestBidID"] == snap["TopBidID"], snap


def test_rapid_big_jump_outbid_updates_price_and_records_failure(seller, bidders):
    seller_client, _ = seller
    bidder_clients = [c for c, _ in bidders]

    aid = create_auction(
        seller_client,
        start_price=1000,
        bid_increment=100,
        duration_minutes=5,
        bidding_paused=False,
    )

    # Initial valid bid and immediate large jump by another buyer
    r0 = bidder_clients[0].post(f"/api/auctions/{aid}/bids", json={"amount": 1000})
    assert r0.status_code == 201, r0.text
    r1 = bidder_clients[1].post(f"/api/auctions/{aid}/bids", json={"amount": 6000})
    assert r1.status_code == 201, r1.text

    # Millisecond follow-up stale bid from bidder 2 fails and returns latest highest price + failure record
    r2 = bidder_clients[2].post(f"/api/auctions/{aid}/bids", json={"amount": 1100})
    assert r2.status_code == 409, r2.text
    body = r2.json()
    assert body["code"] == "OUTBID_RAPID_JUMP", body
    assert body["bid_failed"] is True, body
    assert body["outbid_by_rapid_jump"] is True, body
    assert 0 <= body["prev_bid_delta_ms"] <= 2000, body
    assert body["price_jump_amount"] == 5000, body
    assert body["user_failure_count"] == 1, body
    assert body["latest_auction"]["CurrentPrice"] == 6000, body
    assert body["latest_auction"]["MinNextBid"] == 6100, body
    assert "失敗" in body["detail"]

    # Backend failure history endpoint records the failed attempt for bidder 2
    r_fail_log = bidder_clients[2].get(f"/api/me/bid-failures", params={"aid": aid})
    assert r_fail_log.status_code == 200, r_fail_log.text
    failures = r_fail_log.json()
    assert len(failures) == 1, failures
    assert failures[0]["FailureID"] == body["failure_id"]
    assert failures[0]["AttemptAmount"] == 1100
    assert failures[0]["CurrentPrice"] == 6000
    assert failures[0]["IsRapidJumpOutbid"] is True

    # Another stale bid increments bidder 2's failure count cleanly, then valid bid succeeds
    r3 = bidder_clients[2].post(f"/api/auctions/{aid}/bids", json={"amount": 1200})
    assert r3.status_code == 409, r3.text
    assert r3.json()["user_failure_count"] == 2

    r_ok = bidder_clients[2].post(f"/api/auctions/{aid}/bids", json={"amount": 6100})
    assert r_ok.status_code == 201, r_ok.text
    assert r_ok.json()["CurrentPrice"] == 6100


def test_auctionlist_pagination_search_and_limit_guard(seller):
    seller_client, _ = seller
    client = new_client()
    marker = f"W9Page_{uuid.uuid4().hex[:8]}"
    for price, tag in ((1200, f"{marker} Low"), (3500, f"{marker} High"), (2400, f"{marker} Mid")):
        create_auction(
            seller_client,
            title=f"{tag} Kingston DDR5 32GB",
            start_price=price,
            bidding_paused=False,
        )

    r_page1 = client.get(
        "/api/public/auctionlist/cid/0",
        params={"status": "Active", "sort": "price_desc", "search": marker, "skip": 0, "limit": 2},
    )
    assert r_page1.status_code == 200, r_page1.text
    assert int(r_page1.headers["x-total-count"]) == 3
    rows1 = r_page1.json()
    assert [row["Price"] for row in rows1] == [3500, 2400]

    r_page2 = client.get(
        "/api/public/auctionlist/cid/0",
        params={"status": "Active", "sort": "price_desc", "search": marker, "skip": 2, "limit": 2},
    )
    assert r_page2.status_code == 200, r_page2.text
    assert int(r_page2.headers["x-total-count"]) == 3
    rows2 = r_page2.json()
    assert [row["Price"] for row in rows2] == [1200]

    r_beyond = client.get(
        "/api/public/auctionlist/cid/0",
        params={"status": "Active", "search": marker, "skip": 10, "limit": 2},
    )
    assert r_beyond.status_code == 200, r_beyond.text
    assert int(r_beyond.headers["x-total-count"]) == 3
    assert r_beyond.json() == []

    # 非 Admin 不得透過搜尋參數看到測試用商品 (IsTest=1)
    r_anon = anon_client().get(
        "/api/public/auctionlist/cid/0",
        params={"status": "Active", "search": marker, "skip": 0, "limit": 10},
    )
    assert r_anon.status_code == 200, r_anon.text
    assert int(r_anon.headers["x-total-count"]) == 0
    assert r_anon.json() == []

    assert client.get("/api/public/auctionlist/cid/0", params={"limit": 201}).status_code == 422
    assert client.get("/api/public/auctionlist/cid/0", params={"skip": -1}).status_code == 422
    assert client.get("/api/public/auctionlist/cid/0", params={"status": "Active", "sort": "ending"}).status_code == 200


def test_categorytree_includes_active_count():
    """vd_categorytree 需包含與 vd_category 一致的 ActiveCount，讓前端無需重複呼叫 /category/pcid/0。"""
    c = anon_client()
    r_tree = c.get("/api/public/categorytree/rootid/0")
    r_top = c.get("/api/public/category/pcid/0")
    assert r_tree.status_code == 200 and r_top.status_code == 200
    tree = r_tree.json()
    top = r_top.json()
    assert tree and top
    tree_by_cid = {row["cid"]: row for row in tree}
    for row in top:
        cid = row["cid"]
        assert cid in tree_by_cid
        assert isinstance(tree_by_cid[cid]["ActiveCount"], int)
        assert tree_by_cid[cid]["ActiveCount"] == row["ActiveCount"]

