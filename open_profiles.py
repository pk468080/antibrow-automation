"""Open profiles ONE AT A TIME and run the task in recording.py (your original file).

For each profile in profiles.json: launch with its proxy, open Google, run
recording.run_task(page), close, then move to the next. Progress is saved in
progress.json so a re-run resumes where it stopped.

    python open_profiles.py --query "suomitoday com"
    python open_profiles.py --query "..." --profile profile-007
    python open_profiles.py --query "..." --start 21 --limit 10
    python open_profiles.py --reset          # forget progress, start over
    python open_profiles.py --delay 3        # seconds between profiles

SEARCH_QUERY can also come from the environment (the dashboard sets it).
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads ANTIBROW_API_KEY from .env in this folder
except ImportError:
    pass

from antibrow import launch, LicenseError, ConcurrencyLimitError

import recording  # your original recording.py (sync Playwright, run_task(page))

PROGRESS = Path("progress.json")


def load_progress():
    return set(json.loads(PROGRESS.read_text())) if PROGRESS.exists() else set()


def save_progress(done):
    PROGRESS.write_text(json.dumps(sorted(done), indent=2))


def run_one(p, args):
    browser = None
    try:
        browser = launch(
            profile=p["name"],
            proxy=p["proxy"],
            headless=args.headless,
            geoip=args.geoip,
            # macOS ignores headless, so in "invisible" mode at least open the
            # window behind your other apps instead of in front.
            focus_window=not args.headless,
        )
        page = browser.new_page()

        # recording.py expects the Google page to be open already
        # (a fresh antibrow page is blank), so open it here.
       # page.goto("https://www.google.com/", wait_until="domcontentloaded", timeout=60000)

        recording.run_task(page)
        return True
    except LicenseError:
        raise SystemExit(
            "\nNo Antibrow license/API key found. Run:\n"
            "  python -m antibrow login\n"
            "or put ANTIBROW_API_KEY=<your key> in .env"
        )
    except ConcurrencyLimitError:
        raise SystemExit(
            "\nConcurrent-browser limit reached. Close other Antibrow windows "
            "(free plan = 1 at a time)."
        )
    except Exception as e:
        print(f"[{p['name']}] FAILED: {type(e).__name__}: {e}")
        return False
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default="profiles.json")
    ap.add_argument("--query", help="search query (or set SEARCH_QUERY)")
    ap.add_argument("--profile", help="run only this profile name")
    ap.add_argument("--start", type=int, default=1, help="1-based index to start from")
    ap.add_argument("--limit", type=int, default=0, help="max profiles to run (0 = all)")
    ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--show", action="store_true",
                    help="show the browser window (default is invisible/headless)")
    ap.add_argument("--geoip", action="store_true")
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()
    args.headless = not args.show  # invisible by default

    if args.query:
        os.environ["SEARCH_QUERY"] = args.query
    query = os.environ.get("SEARCH_QUERY", "").strip() or recording.SEARCH_QUERY_DEFAULT.strip()
    if not query:
        raise SystemExit("No search query. Set SEARCH_QUERY_DEFAULT in recording.py or use --query.")
    print(f"Search query: {query}", flush=True)

    profiles = json.loads(Path(args.profiles).read_text())
    if args.reset and PROGRESS.exists():
        PROGRESS.unlink()
    done = load_progress()

    if args.profile:
        queue = [p for p in profiles if p["name"] == args.profile]
        if not queue:
            raise SystemExit(f"No profile named {args.profile}")
    else:
        queue = [p for p in profiles[args.start - 1:] if p["name"] not in done]
    if args.limit:
        queue = queue[:args.limit]

    print(f"{len(queue)} profiles to run (one at a time)", flush=True)
    ok = fail = 0
    for n, p in enumerate(queue, start=1):
        print(f"\n--- {n}/{len(queue)}: {p['name']} ---", flush=True)
        if run_one(p, args):
            ok += 1
            done.add(p["name"])
            save_progress(done)
        else:
            fail += 1
        time.sleep(args.delay)

    print(f"\nFinished. ok={ok} failed={fail}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Progress saved.")
        sys.exit(1)