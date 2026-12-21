"""一鍵編排 AuctionDB_Perf 壓測：啟動 Uvicorn → 截標併發驗證 → 800-VU Locust → 一致性審計。"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)

BASE_DIR = Path(__file__).resolve().parents[1]
VENV_PYTHON = str(BASE_DIR / "venv" / "Scripts" / "python.exe")


def _kill_tree(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        root = psutil.Process(proc.pid)
        targets = root.children(recursive=True) + [root]
    except (psutil.Error, OSError):
        targets = []

    for child in targets:
        try:
            child.terminate()
        except (psutil.Error, OSError):
            pass

    if targets:
        _, alive = psutil.wait_procs(targets, timeout=3)
        for p in alive:
            try:
                p.kill()
            except (psutil.Error, OSError):
                pass
        if alive:
            psutil.wait_procs(alive, timeout=2)

    if proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except (subprocess.SubprocessError, OSError):
            pass


def _wait_health(base_url: str, timeout_sec: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/api/health", timeout=3.0, trust_env=False)
            if r.status_code == 200:
                return
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Uvicorn failed to become healthy within {timeout_sec}s: {last_err}")


def _parse_locust_csv(stats_csv: Path) -> tuple[dict, list[dict]]:
    rows = list(csv.DictReader(stats_csv.open("r", encoding="utf-8", newline="")))
    aggregated = {}
    endpoints = []
    for row in rows:
        item = {
            "type": row["Type"],
            "name": row["Name"],
            "requests": int(row["Request Count"]),
            "failures": int(row["Failure Count"]),
            "failure_pct": round(
                (int(row["Failure Count"]) / max(int(row["Request Count"]), 1)) * 100.0, 4
            ),
            "median_ms": float(row["Median Response Time"]),
            "p95_ms": float(row["95%"]),
            "p99_ms": float(row["99%"]),
            "avg_ms": round(float(row["Average Response Time"]), 2),
            "max_ms": float(row["Max Response Time"]),
            "rps": round(float(row["Requests/s"]), 2),
        }
        if row["Name"] == "Aggregated":
            aggregated = item
        else:
            endpoints.append(item)
    return aggregated, endpoints


def main() -> None:
    parser = argparse.ArgumentParser(description="Run end-to-end Locust + deadline/rapid-jump + invariant benchmark.")
    parser.add_argument("--label", required=True, help="Result folder label, e.g. baseline or v2_2000vu_500conc")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--workers", type=int, default=1, help="Uvicorn worker processes")
    parser.add_argument("--locust-workers", type=int, default=4, help="Locust worker processes")
    parser.add_argument("--max-users", type=int, default=2000, help="Peak Locust VUs")
    parser.add_argument("--max-inflight", type=int, default=500, help="Max simultaneous in-flight HTTP requests")
    parser.add_argument("--pool-size", type=int, default=None)
    parser.add_argument("--max-overflow", type=int, default=None)
    parser.add_argument("--pool-timeout", type=int, default=60)
    parser.add_argument("--anyio-threads", type=int, default=60)
    parser.add_argument("--pre-ping", default=None)
    parser.add_argument("--request-log", default=None)
    parser.add_argument("--close-job", default=None)
    parser.add_argument("--ttl-cache", default=None)
    parser.add_argument("--profile", default="standard")
    parser.add_argument("--storm-bids", type=int, default=0)
    parser.add_argument("--storm-conns", type=int, default=200)
    parser.add_argument("--storm-procs", type=int, default=1)
    parser.add_argument("--direct-backends", action="store_true")
    parser.add_argument("--prewarm-cache", action="store_true")
    args = parser.parse_args()

    out_dir = BASE_DIR / "perf" / "results" / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    tokens_path = BASE_DIR / "perf" / "results" / "_tokens.json"
    if not tokens_path.exists():
        raise RuntimeError(f"Missing {tokens_path}; run perf/seed_perf_db.py first.")

    base_url = f"http://127.0.0.1:{args.port}"
    srv_env = os.environ.copy()
    for proxy_key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        srv_env.pop(proxy_key, None)
    srv_env["NO_PROXY"] = "127.0.0.1,localhost"
    srv_env["PYTHONUNBUFFERED"] = "1"
    srv_env["DB_NAME"] = "AuctionDB_Perf"
    if args.pool_size is not None:
        srv_env["DB_POOL_SIZE"] = str(args.pool_size)
    if args.max_overflow is not None:
        srv_env["DB_MAX_OVERFLOW"] = str(args.max_overflow)
    srv_env["DB_POOL_TIMEOUT"] = str(args.pool_timeout)
    srv_env["ANYIO_THREAD_LIMIT"] = str(args.anyio_threads)
    if args.pre_ping is not None:
        srv_env["DB_POOL_PRE_PING"] = str(args.pre_ping)
    if args.request_log is not None:
        srv_env["ENABLE_REQUEST_LOG"] = str(args.request_log)
    if args.close_job is not None:
        srv_env["ENABLE_CLOSE_JOB"] = str(args.close_job)
    if args.ttl_cache is not None:
        srv_env["ENABLE_TTL_CACHE"] = str(args.ttl_cache)
    if args.prewarm_cache:
        srv_env["PREWARM_PUBLIC_CACHE"] = "true"

    locust_env = srv_env.copy()
    locust_env["PERF_TOKENS_FILE"] = str(tokens_path)
    locust_env["PERF_MAX_USERS"] = str(args.max_users)
    locust_env["PERF_MAX_INFLIGHT"] = str(args.max_inflight)
    locust_env["PERF_LOCUST_WORKERS"] = str(args.locust_workers)
    locust_env["PERF_PROFILE"] = args.profile

    uvicorn_log = (out_dir / "uvicorn.log").open("w", encoding="utf-8")
    master_log = None
    worker_logs: list = []
    procs_to_cleanup: list[subprocess.Popen] = []
    topology = "multi_port_tcp_lb" if (args.workers > 1 and os.name == "nt") else "single_worker"
    shm_handle = None
    direct_urls: list[str] = []

    try:
        if topology == "multi_port_tcp_lb":
            if str(BASE_DIR) not in sys.path:
                sys.path.insert(0, str(BASE_DIR))
            from app.core.shm_gate import create_shared_gate

            shm_name = f"auction_gate_{os.getpid()}_{int(time.time())}"
            shm_handle = create_shared_gate(shm_name)
            srv_env["BID_GATE_SHM_NAME"] = shm_name

            backend_ports = [args.port + i for i in range(1, args.workers + 1)]
            if args.direct_backends:
                direct_urls = [f"http://127.0.0.1:{p}" for p in backend_ports]
                locust_env["PERF_BACKEND_HOSTS"] = ",".join(direct_urls)
            print(
                f"[bench:{args.label}] Starting {args.workers} independent Uvicorn workers "
                f"on ports {backend_ports[0]}..{backend_ports[-1]} [DB=AuctionDB_Perf, SHM={shm_name}]..."
            )
            for bport in backend_ports:
                cmd = [
                    VENV_PYTHON,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(bport),
                    "--backlog",
                    "2048",
                    "--timeout-keep-alive",
                    "120",
                    "--http",
                    "httptools",
                    "--no-access-log",
                    "--log-level",
                    "warning",
                ]
                bp = subprocess.Popen(
                    cmd,
                    cwd=str(BASE_DIR),
                    env=srv_env,
                    stdout=uvicorn_log,
                    stderr=subprocess.STDOUT,
                )
                procs_to_cleanup.append(bp)
            for bport in backend_ports:
                _wait_health(f"http://127.0.0.1:{bport}", timeout_sec=35.0)
                r_warm = httpx.get(
                    f"http://127.0.0.1:{bport}/api/public/categorytree/rootid/0",
                    timeout=15.0,
                    trust_env=False,
                )
                if r_warm.status_code != 200:
                    raise RuntimeError(f"Warmup failed on port {bport}: HTTP {r_warm.status_code}")
            lb_cmd = [
                VENV_PYTHON,
                str(BASE_DIR / "perf" / "tcp_lb.py"),
                "--listen-host",
                "127.0.0.1",
                "--listen-port",
                str(args.port),
                "--backends",
                ",".join(str(p) for p in backend_ports),
            ]
            lb_proc = subprocess.Popen(
                lb_cmd,
                cwd=str(BASE_DIR),
                env=srv_env,
                stdout=uvicorn_log,
                stderr=subprocess.STDOUT,
            )
            procs_to_cleanup.append(lb_proc)
            _wait_health(base_url, timeout_sec=15.0)
            for _ in range(args.workers * 2):
                httpx.get(f"{base_url}/api/health", timeout=5.0, trust_env=False)
            print(f"[bench:{args.label}] Multi-port TCP balancer healthy at {base_url} -> {backend_ports}.")
        else:
            uvicorn_cmd = [
                VENV_PYTHON,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--backlog",
                "2048",
                "--timeout-keep-alive",
                "120",
                "--http",
                "httptools",
                "--no-access-log",
                "--log-level",
                "info",
            ]
            if args.workers > 1:
                uvicorn_cmd.extend(["--workers", str(args.workers)])
            print(f"[bench:{args.label}] Starting Uvicorn ({args.workers} worker(s)) on {base_url} [DB=AuctionDB_Perf]...")
            srv_proc = subprocess.Popen(
                uvicorn_cmd,
                cwd=str(BASE_DIR),
                env=srv_env,
                stdout=uvicorn_log,
                stderr=subprocess.STDOUT,
            )
            procs_to_cleanup.append(srv_proc)
            _wait_health(base_url, timeout_sec=35.0)
            print(f"[bench:{args.label}] Uvicorn healthy.")

        # 1. Deadline, Extension & Rapid-Jump Concurrency Verification
        deadline_out = out_dir / "deadline_report.json"
        print(f"[bench:{args.label}] Running deadline & rapid-jump concurrency suite (D1/D2/D3/D4)...")
        deadline_cmd = [
            VENV_PYTHON,
            str(BASE_DIR / "perf" / "test_deadline_concurrency.py"),
            "--base-url",
            base_url,
            "--tokens",
            str(tokens_path),
            "--out",
            str(deadline_out),
        ]
        deadline_cmd.extend(["--storm-procs", str(args.storm_procs)])
        if args.storm_bids > 0:
            deadline_cmd.extend(["--storm-bids", str(args.storm_bids), "--storm-conns", str(args.storm_conns)])
        if direct_urls:
            deadline_cmd.extend(["--target-urls", ",".join(direct_urls)])
        subprocess.run(
            deadline_cmd,
            cwd=str(BASE_DIR),
            env=srv_env,
            check=True,
        )

        # 2. Locust 800-VU Load Test (Master + Windows worker processes)
        csv_prefix = out_dir / "locust"
        master_log = (out_dir / "locust_master.log").open("w", encoding="utf-8")
        master_cmd = [
            VENV_PYTHON,
            "-m",
            "locust",
            "-f",
            str(BASE_DIR / "perf" / "locustfile.py"),
            "--master",
            "--expect-workers",
            str(args.locust_workers),
            "--headless",
            "--host",
            base_url,
            "--csv",
            str(csv_prefix),
            "--only-summary",
        ]
        worker_cmd = [
            VENV_PYTHON,
            "-m",
            "locust",
            "-f",
            str(BASE_DIR / "perf" / "locustfile.py"),
            "--worker",
            "--master-host",
            "127.0.0.1",
        ]

        print(
            f"[bench:{args.label}] Starting Locust {args.max_users}-VU "
            f"(max {args.max_inflight} concurrent in-flight) load test (1 master + {args.locust_workers} workers)..."
        )
        master_proc = subprocess.Popen(
            master_cmd,
            cwd=str(BASE_DIR),
            env=locust_env,
            stdout=master_log,
            stderr=subprocess.STDOUT,
        )
        procs_to_cleanup.append(master_proc)
        worker_procs: list[subprocess.Popen] = []
        worker_log_paths: list[Path] = []
        for wi in range(args.locust_workers):
            wlog_path = out_dir / f"locust_worker_{wi}.log"
            wlog = wlog_path.open("w", encoding="utf-8")
            worker_logs.append(wlog)
            worker_log_paths.append(wlog_path)
            w_env = locust_env.copy()
            w_env["PERF_WORKER_INDEX"] = str(wi)
            wp = subprocess.Popen(
                worker_cmd,
                cwd=str(BASE_DIR),
                env=w_env,
                stdout=wlog,
                stderr=subprocess.STDOUT,
            )
            worker_procs.append(wp)
            procs_to_cleanup.append(wp)

        master_rc = master_proc.wait(timeout=210)
        for wp in worker_procs:
            try:
                wp.wait(timeout=15)
            except subprocess.TimeoutExpired:
                _kill_tree(wp)
        for wlog in worker_logs:
            if not wlog.closed:
                wlog.close()
        master_log.close()
        print(f"[bench:{args.label}] Locust finished with exit code {master_rc}.")

        worker_peaks: list[dict] = []
        for wi, wlog_path in enumerate(worker_log_paths):
            content = wlog_path.read_text(encoding="utf-8", errors="replace") if wlog_path.exists() else ""
            m = re.search(r"peak_inflight=(\d+)/(\d+)", content)
            if m:
                worker_peaks.append({"worker": wi, "peak": int(m.group(1)), "cap": int(m.group(2))})
        total_peak_inflight_sum = sum(p["peak"] for p in worker_peaks)
        print(f"[bench:{args.label}] Worker peaks: {worker_peaks}, total_peak_inflight_sum={total_peak_inflight_sum}")

        # 3. Post-Load Invariants & Isolation Audit
        inv_out = out_dir / "invariants.json"
        print(f"[bench:{args.label}] Running post-load invariants audit...")
        subprocess.run(
            [
                VENV_PYTHON,
                str(BASE_DIR / "perf" / "verify_invariants.py"),
                "--base-url",
                base_url,
                "--tokens",
                str(tokens_path),
                "--out",
                str(inv_out),
            ],
            cwd=str(BASE_DIR),
            env=srv_env,
            check=True,
        )

        # 4. Aggregate Summary
        agg, endpoints = _parse_locust_csv(out_dir / "locust_stats.csv")
        deadline_data = json.loads(deadline_out.read_text(encoding="utf-8"))
        inv_data = json.loads(inv_out.read_text(encoding="utf-8"))
        summary = {
            "label": args.label,
            "config": {
                "topology": topology,
                "uvicorn_workers": args.workers,
                "locust_workers": args.locust_workers,
                "max_users": args.max_users,
                "max_inflight": args.max_inflight,
                "pool_size": args.pool_size,
                "max_overflow": args.max_overflow,
                "pool_timeout": args.pool_timeout,
                "anyio_threads": args.anyio_threads,
                "pre_ping": args.pre_ping,
                "request_log": args.request_log,
                "close_job": args.close_job,
                "ttl_cache": args.ttl_cache,
                "profile": args.profile,
                "storm_bids": args.storm_bids,
                "storm_conns": args.storm_conns,
                "storm_procs": args.storm_procs,
                "direct_backends": args.direct_backends,
                "prewarm_public_cache": args.prewarm_cache,
                "shared_gate_shm": shm_handle is not None,
            },
            "locust_exit_code": master_rc,
            "worker_peak_inflight": worker_peaks,
            "total_peak_inflight_sum": total_peak_inflight_sum,
            "locust_aggregated": agg,
            "locust_endpoints": endpoints,
            "deadline_all_passed": deadline_data["all_passed"],
            "invariants_passed": inv_data["passed"],
            "invariants": inv_data["invariants"],
        }
        summary_path = out_dir / "summary.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[bench:{args.label}] Summary -> {summary_path}")
        print(json.dumps(agg, ensure_ascii=False, indent=2))

    finally:
        for p in reversed(procs_to_cleanup):
            _kill_tree(p)
        if shm_handle is not None:
            try:
                shm_handle.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                shm_handle.unlink()
            except Exception:  # noqa: BLE001
                pass
        for wlog in worker_logs:
            if not wlog.closed:
                wlog.close()
        if master_log is not None and not master_log.closed:
            master_log.close()
        if not uvicorn_log.closed:
            uvicorn_log.close()


if __name__ == "__main__":
    main()
