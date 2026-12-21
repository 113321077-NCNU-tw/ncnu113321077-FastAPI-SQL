"""壓測後資料庫一致性與非管理員測試隔離驗證。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

os.environ["DB_NAME"] = "AuctionDB_Perf"

from app.core.config import settings  # noqa: E402
from app.core.db import call_sp_one  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify DB invariants and test-item isolation after load.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--tokens", default="perf/results/_tokens.json")
    parser.add_argument("--out", default="perf/results/invariants.json")
    args = parser.parse_args()

    assert settings.DB_NAME == "AuctionDB_Perf"
    tokens_data = json.loads(Path(args.tokens).read_text(encoding="utf-8"))
    admin_id = int(tokens_data["admin"]["member_id"])
    member_token = tokens_data["members"][0]["token"]
    test_aids: list[int] = tokens_data["test_aids"]

    inv = call_sp_one("sp_VerifyPerfInvariants", AdminID=admin_id)
    counter_keys = [
        "BidCountMismatch",
        "CommentCountMismatch",
        "PriceMismatch",
        "DuplicateAmount",
        "LateBidAfterEndOrClose",
        "SoldDealMismatch",
        "DealOnNonSoldAuction",
        "BidWhilePausedViolations",
    ]
    violations = {k: inv[k] for k in counter_keys if int(inv[k]) != 0}

    isolation_failures: list[str] = []
    with httpx.Client(base_url=args.base_url, timeout=15.0, trust_env=False) as cli:
        for role_label, headers in [("anon", {}), ("member", {"Authorization": f"Bearer {member_token}"})]:
            r_list = cli.get("/api/public/auctionlist/cid/0", headers=headers)
            if r_list.status_code != 200:
                isolation_failures.append(f"{role_label} list HTTP {r_list.status_code}")
            else:
                listed_aids = {row["aid"] for row in r_list.json()}
                leaked = [tid for tid in test_aids if tid in listed_aids]
                if leaked:
                    isolation_failures.append(f"{role_label} saw test_aids in list: {leaked}")
            for tid in test_aids:
                r_det = cli.get(f"/api/public/auction/aid/{tid}", headers=headers)
                if r_det.status_code != 404:
                    isolation_failures.append(f"{role_label} detail aid={tid} returned {r_det.status_code}")

    passed = (not violations) and (not isolation_failures)
    report = {
        "passed": passed,
        "invariants": inv,
        "violations": violations,
        "isolation_failures": isolation_failures,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not passed:
        sys.exit(1)


if __name__ == "__main__":
    main()
