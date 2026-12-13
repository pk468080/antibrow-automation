"""File 1: create one antibrow profile per proxy in proxies.txt.

A profile's identity (fingerprint) is frozen on its first launch, so each profile
is launched once, headless, and closed straight away. The profile-to-proxy
mapping is saved in profiles.json for open_profiles.py.

    python create_profiles.py
    python create_profiles.py --prefix acct --proxies proxies.txt
"""
import argparse
import asyncio
import json
from pathlib import Path

from antibrow import launch_async, LicenseError

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads ANTIBROW_API_KEY from .env in this folder
except ImportError:
    pass


def parse_proxy(line: str) -> str:
    line = line.strip()
    if "://" in line:
        return line
    if "@" in line:
        return "http://" + line
    parts = line.split(":")
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    if len(parts) == 4:
        host, port, user, pwd = parts
        return f"http://{user}:{pwd}@{host}:{port}"
    raise ValueError(f"Unrecognised proxy format: {line}")


def load_proxies(path: str):
    return [parse_proxy(l) for l in Path(path).read_text().splitlines()
            if l.strip() and not l.strip().startswith("#")]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxies", default="proxies.txt")
    ap.add_argument("--prefix", default="profile")
    ap.add_argument("--out", default="profiles.json")
    ap.add_argument("--geoip", action="store_true",
                    help="resolve timezone/WebRTC from the proxy (slower, can time out)")
    args = ap.parse_args()

    proxies = load_proxies(args.proxies)
    width = max(3, len(str(len(proxies))))
    out = Path(args.out)
    existing = json.loads(out.read_text()) if out.exists() else []
    done = {p["name"] for p in existing}
    profiles = list(existing)

    print(f"{len(proxies)} proxies found, {len(done)} profiles already recorded")

    for i, proxy in enumerate(proxies, start=1):
        name = f"{args.prefix}-{i:0{width}d}"
        if name in done:
            print(f"[{name}] already created, skipping")
            continue
        try:
            browser = await launch_async(
                profile=name, proxy=proxy, headless=True, geoip=args.geoip
            )
            await browser.close()
            profiles.append({"name": name, "proxy": proxy})
            out.write_text(json.dumps(profiles, indent=2))  # save after each one
            print(f"[{name}] created")
        except LicenseError:
            raise SystemExit(
                "\nNo Antibrow license/API key found. Run:\n"
                "  python -m antibrow login\n"
                "or: export ANTIBROW_API_KEY=<your key>\n"
                "Get a free key at https://antibrow.com"
            )
        except Exception as e:
            print(f"[{name}] FAILED: {type(e).__name__}: {e}")

    print(f"\nDone. {len(profiles)}/{len(proxies)} profiles in {out}")


if __name__ == "__main__":
    asyncio.run(main())