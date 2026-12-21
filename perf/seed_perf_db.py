"""建立隔離效能測試資料庫 AuctionDB_Perf 的基準資料與測試權杖。"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ["DB_NAME"] = "AuctionDB_Perf"

from app.core.config import settings  # noqa: E402
from app.core.db import call_sp, call_sp_one  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402

TOKENS_PATH = BASE_DIR / "perf" / "results" / "_tokens.json"

CATEGORY_TEMPLATES: list[tuple[int, str, str, list[dict[str, str]]]] = [
    (
        11,
        "AMD Ryzen 7 7800X3D",
        "AMD",
        [{"key": "cpu_socket", "value": "AM5"}, {"key": "cpu_tdp_w", "value": "120"}],
    ),
    (
        12,
        "ASUS TUF B650-PLUS WIFI",
        "ASUS",
        [
            {"key": "cpu_socket", "value": "AM5"},
            {"key": "ram_type", "value": "DDR5"},
            {"key": "mb_form_factor", "value": "ATX"},
            {"key": "pcie_slot", "value": "PCIe 4.0 x16"},
        ],
    ),
    (
        13,
        "Kingston FURY DDR5 32GB",
        "Kingston",
        [{"key": "ram_type", "value": "DDR5"}, {"key": "ram_capacity_gb", "value": "32"}],
    ),
    (
        14,
        "RTX 4070 Ti SUPER 16G",
        "MSI",
        [
            {"key": "gpu_length_mm", "value": "307"},
            {"key": "gpu_recommended_psu_w", "value": "700"},
            {"key": "pcie_slot", "value": "PCIe 4.0 x16"},
        ],
    ),
    (
        15,
        "Seasonic GX-850 850W PSU",
        "Seasonic",
        [{"key": "psu_watt", "value": "850"}],
    ),
    (
        16,
        "Lian Li Lancool 216 ATX",
        "LianLi",
        [{"key": "case_max_gpu_length_mm", "value": "392"}, {"key": "case_form_factor", "value": "ATX"}],
    ),
    (
        31,
        "Sony A7CR Full-Frame Body",
        "Sony",
        [{"key": "mount", "value": "Sony E"}, {"key": "sensor_format", "value": "Full-Frame"}],
    ),
    (
        32,
        "Sony FE 24-70mm F2.8 GM II",
        "Sony",
        [{"key": "mount", "value": "Sony E"}, {"key": "focal_length", "value": "24-70mm"}],
    ),
]


def main() -> None:
    assert settings.DB_NAME == "AuctionDB_Perf", f"Refusing to seed non-perf DB: {settings.DB_NAME}"

    admin_row = call_sp_one("sp_GetMemberForLogin", Account="admin")
    if not admin_row:
        raise RuntimeError("admin 帳號不存在，請先執行 sql\\CreateAuctionDB.bat localhost\\SQLEXPRESS AuctionDB_Perf 1")
    admin_id = int(admin_row["MemberID"])

    existing = call_sp_one("sp_GetMemberForLogin", Account="perf_u001")
    if existing:
        raise RuntimeError("AuctionDB_Perf 已包含 perf_u001，請先用 ResetDB=1 重建 AuctionDB_Perf 再重新 seed")

    pw_hash = hash_password("PerfPass123!")

    def _register_one(idx: int) -> dict:
        acc = f"perf_u{idx:03d}"
        row = call_sp_one(
            "sp_RegisterMember",
            Account=acc,
            Email=f"{acc}@perf.local",
            DisplayName=f"壓測用戶 {idx:03d}",
            PasswordHash=pw_hash,
            ClientIP="127.0.0.1",
        )
        mid = int(row["MemberID"])
        role_id = 1 if idx <= 20 else 2
        role_name = "Admin" if role_id == 1 else "Member"
        if role_id == 1:
            call_sp_one("sp_SetMemberRole", MemberID=mid, AdminID=admin_id, RoleID=1)
        return {
            "member_id": mid,
            "account": acc,
            "role": role_name,
            "token": create_access_token(mid, role_name),
        }

    print("[seed] Registering 120 perf accounts (20 Admin, 100 Member)...")
    accounts: list[dict] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_register_one, i) for i in range(1, 121)]
        for fut in as_completed(futs):
            accounts.append(fut.result())
    accounts.sort(key=lambda a: a["account"])

    admins = [a for a in accounts if a["role"] == "Admin"]
    members = [a for a in accounts if a["role"] == "Member"]
    admin_token = create_access_token(admin_id, "Admin")

    images_json = json.dumps(["https://placehold.co/400x300/png"])

    def _create_one(spec: tuple[int, int, int, bool, bool, str]) -> dict:
        idx, seller_id, tpl_idx, is_test, bidding_paused, tag = spec
        cat_id, title_base, brand, cat_specs = CATEGORY_TEMPLATES[tpl_idx]
        row = call_sp_one(
            "sp_CreateAuction",
            SellerID=seller_id,
            CategoryID=cat_id,
            Title=f"[{tag}#{idx:04d}] {title_base}",
            Description="800-VU benchmark item",
            ItemCondition="LikeNew",
            OriginalBrand=brand,
            OriginalModel=f"PERF-{idx:04d}",
            OriginalURL=f"https://example.com/perf/{idx}",
            StartPrice=1000,
            ReservePrice=None,
            BidIncrement=50,
            DurationMinutes=1440,
            SpecsJson=json.dumps(cat_specs, ensure_ascii=False),
            ImagesJson=images_json,
            ClientIP="127.0.0.1",
            IsTest=is_test,
            BiddingPaused=bidding_paused,
        )
        return {
            "aid": int(row["AuctionID"]),
            "cat_id": cat_id,
            "tag": tag,
            "next_min_bid": 1000,
        }

    auction_jobs: list[tuple[int, int, int, bool, bool, str]] = []
    for i in range(1, 1161):
        seller_id = admins[(i - 1) % len(admins)]["member_id"]
        auction_jobs.append((i, seller_id, (i - 1) % len(CATEGORY_TEMPLATES), False, False, "OPEN"))
    for i in range(1161, 1171):
        auction_jobs.append((i, admin_id, (i - 1) % 6, False, False, "HOT"))
    for i in range(1171, 1181):
        auction_jobs.append((i, admin_id, (i - 1) % 6, False, True, "PAUSED"))
    for i in range(1181, 1201):
        auction_jobs.append((i, admin_id, (i - 1) % 6, True, True, "TEST"))

    print("[seed] Creating 1,200 auctions across 8 categories...")
    created_items: list[dict] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_create_one, job) for job in auction_jobs]
        for fut in as_completed(futs):
            created_items.append(fut.result())

    open_items = sorted([x for x in created_items if x["tag"] == "OPEN"], key=lambda x: x["aid"])
    hot_aids = sorted([x["aid"] for x in created_items if x["tag"] == "HOT"])
    paused_aids = sorted([x["aid"] for x in created_items if x["tag"] == "PAUSED"])
    test_aids = sorted([x["aid"] for x in created_items if x["tag"] == "TEST"])
    compat_aids = [x["aid"] for x in open_items if x["cat_id"] in (11, 12, 13, 14, 15, 16)][:250]

    # Seed 6,000 bids (10 each on first 600 open auctions) + 3,000 comments (5 each on same 600)
    def _seed_activity(item_idx_and_info: tuple[int, dict]) -> tuple[int, int]:
        seq, info = item_idx_and_info
        aid = info["aid"]
        price = 1000
        for step in range(10):
            buyer_id = members[(seq * 7 + step) % len(members)]["member_id"]
            call_sp_one(
                "sp_PlaceBid",
                AuctionID=aid,
                BidderID=buyer_id,
                Amount=price,
                ClientIP="127.0.0.1",
            )
            price += 50
        for cstep in range(5):
            commenter_id = members[(seq * 3 + cstep) % len(members)]["member_id"]
            call_sp_one(
                "sp_AddComment",
                AuctionID=aid,
                MemberID=commenter_id,
                Content=f"壓測歷史留言 #{cstep + 1}",
                ClientIP="127.0.0.1",
            )
        return aid, price

    print("[seed] Seeding 6,000 bids and 3,000 comments on 600 auctions...")
    open_price_map: dict[str, int] = {str(x["aid"]): 1000 for x in open_items}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_seed_activity, (idx, item)) for idx, item in enumerate(open_items[:600])]
        for fut in as_completed(futs):
            aid, next_price = fut.result()
            open_price_map[str(aid)] = next_price

    TOKENS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "db_name": settings.DB_NAME,
        "admin": {"member_id": admin_id, "account": "admin", "token": admin_token},
        "admins": admins,
        "members": members,
        "open_aids": [x["aid"] for x in open_items],
        "hot_aids": hot_aids,
        "compat_aids": compat_aids,
        "paused_aids": paused_aids,
        "test_aids": test_aids,
        "price_hints": {**open_price_map, **{str(a): 1000 for a in hot_aids}},
    }
    TOKENS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[seed] Done: accounts={len(accounts)}, auctions={len(created_items)} "
        f"(open={len(open_items)}, hot={len(hot_aids)}, paused={len(paused_aids)}, test={len(test_aids)}), "
        f"tokens saved -> {TOKENS_PATH}"
    )


if __name__ == "__main__":
    main()
