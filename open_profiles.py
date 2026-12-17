
"""
Open AntiBrow profiles ONE AT A TIME.

- Loads profiles.json
- Uses saved HTTP proxy configuration
- Runs recording.run_task(page)
- Closes browser after each profile
- Saves completed profiles in progress.json

Examples:
    python open_profiles.py --query "suomitoday com"
    python open_profiles.py --profile android-001 --query "example"
    python open_profiles.py --start 21 --limit 10
    python open_profiles.py --delay 3
    python open_profiles.py --reset
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from antibrow import (
    launch,
    LicenseError,
    ConcurrencyLimitError,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import recording


PROGRESS = Path("progress.json")


def load_progress():
    if not PROGRESS.exists():
        return set()

    return set(json.loads(PROGRESS.read_text()))


def save_progress(done):
    temporary = PROGRESS.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(sorted(done), indent=2))
    temporary.replace(PROGRESS)


def validate_proxy(proxy):
    """
    Do not silently convert SOCKS5 to HTTP.
    Reject old proxy entries so the user can update them explicitly.
    """

    if not isinstance(proxy, str) or not proxy.strip():
        raise ValueError("Missing proxy configuration")

    if proxy.startswith("socks5://"):
        raise ValueError(
            "This profile still has a SOCKS5 proxy. "
            "Update its proxy mapping to the confirmed HTTP endpoint."
        )

    return proxy


def run_one(profile, args):
    browser = None

    try:
        proxy_url = validate_proxy(profile["proxy"])

        print(f"Launching {profile['name']}...", flush=True)

        browser = launch(
            profile=profile["name"],
            proxy=proxy_url,
            proxy_auth="native",
            headless=args.headless,
            geoip=args.geoip,
            focus_window=not args.headless,
        )

        page = (
            browser.pages[0]
            if browser.pages
            else browser.new_page()
        )

        print("Running recording task...", flush=True)

        recording.run_task(page)

        print(f"[{profile['name']}] Task completed.", flush=True)

        return True

    except LicenseError:
        raise SystemExit(
            "AntiBrow license missing. Run: python -m antibrow login"
        )

    except ConcurrencyLimitError:
        raise SystemExit(
            "Concurrent-browser limit reached. "
            "Close other AntiBrow windows before continuing."
        )

    except Exception as exc:
        print(
            f"[{profile['name']}] FAILED: "
            f"{type(exc).__name__}: {exc}",
            flush=True,
        )
        return False

    finally:
        if browser is not None:
            try:
                browser.close()
                print("Browser closed.", flush=True)
            except Exception as exc:
                print(f"Browser cleanup warning: {exc}", flush=True)


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--profiles", default="profiles.json")
    parser.add_argument("--query")
    parser.add_argument("--profile")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--geoip", action="store_true")
    parser.add_argument("--reset", action="store_true")

    args = parser.parse_args()

    if args.start < 1:
        raise SystemExit("--start must be at least 1.")

    if args.limit < 0 or args.delay < 0:
        raise SystemExit("--limit and --delay cannot be negative.")

    args.headless = not args.show

    if args.query:
        os.environ["SEARCH_QUERY"] = args.query

    query = (
        os.environ.get("SEARCH_QUERY", "").strip()
        or getattr(recording, "SEARCH_QUERY_DEFAULT", "").strip()
    )

    if not query:
        raise SystemExit(
            "No search query. Use --query or set SEARCH_QUERY."
        )

    print(f"Search query: {query}", flush=True)

    # recording.run_task can read this environment variable.
    os.environ["SEARCH_QUERY"] = query

    profile_file = Path(args.profiles)

    if not profile_file.exists():
        raise SystemExit(f"Profile file not found: {profile_file}")

    profiles = json.loads(profile_file.read_text())

    if not isinstance(profiles, list):
        raise SystemExit("profiles.json must contain a JSON list.")

    if args.reset and PROGRESS.exists():
        PROGRESS.unlink()
        print("Progress reset.", flush=True)

    done = load_progress()

    if args.profile:
        queue = [
            p for p in profiles
            if p.get("name") == args.profile
        ]

        if not queue:
            raise SystemExit(f"Profile not found: {args.profile}")

    else:
        queue = [
            p for p in profiles[args.start - 1:]
            if p.get("name") not in done
        ]

    if args.limit:
        queue = queue[:args.limit]

    print(
        f"{len(queue)} profiles queued. "
        "Execution mode: one browser at a time.",
        flush=True,
    )

    successful = 0
    failed = 0

    for number, profile in enumerate(queue, start=1):
        print(
            f"\n--- {number}/{len(queue)}: {profile['name']} ---",
            flush=True,
        )

        if run_one(profile, args):
            successful += 1
            done.add(profile["name"])
            save_progress(done)
        else:
            failed += 1

        if number < len(queue):
            time.sleep(args.delay)

    print("\nExecution finished.")
    print(f"Successful: {successful}")
    print(f"Failed: {failed}")
    print(f"Completed profiles saved: {len(done)}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Previously completed progress is preserved.")
        sys.exit(1)
