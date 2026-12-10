"""Post-deploy smoke check: poll the PUBLIC health endpoint until it reports ok/degraded.

    python -m pm.smoke --url http://127.0.0.1:8001 --timeout 60

Exit 0 when status is "ok" or "degraded" (degraded = app is up, a dependency is not), exit 1 when
the timeout passes first. Prints exactly one line.
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx

HEALTHY = {"ok", "degraded"}


def check(url: str, timeout: float, interval: float = 2.0) -> tuple[bool, str]:
    endpoint = url.rstrip("/") + "/api/health"
    deadline = time.monotonic() + timeout
    last = "no response"
    while True:
        try:
            r = httpx.get(endpoint, timeout=5.0)
            if r.status_code == 200:
                status = str(r.json().get("status"))
                if status in HEALTHY:
                    return True, f"smoke OK: status={status}"
                last = f"status={status}"
            else:
                last = f"http {r.status_code}"
        except (httpx.HTTPError, ValueError) as e:
            last = f"{type(e).__name__}"
        if time.monotonic() + interval > deadline:
            return False, f"smoke FAILED after {timeout:g}s: {last}"
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pm.smoke")
    ap.add_argument("--url", required=True)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    ok, line = check(args.url, args.timeout, args.interval)
    print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
