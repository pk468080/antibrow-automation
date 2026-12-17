
"""
Create AntiBrow profiles:
- Default: 60 Android + 40 Desktop
- One proxy per profile
- HTTP proxy support
- Evenly interleaved device types
- Saves progress after every successful profile

Examples:
    python create_profiles.py
    python create_profiles.py --android 60 --desktop 40
    python create_profiles.py --shuffle
    python create_profiles.py --android 2 --desktop 2
"""

import argparse
import asyncio
import json
import random
from pathlib import Path
from urllib.parse import quote

from antibrow import launch_async, LicenseError

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def parse_proxy(line: str) -> str:
    """Convert supported proxy formats into HTTP proxy URLs."""

    line = line.strip()

    if not line:
        raise ValueError("Empty proxy entry")

    # Explicit protocol supplied by user.
    if "://" in line:
        return line

    # username:password@host:port
    if "@" in line:
        return "http://" + line

    parts = line.split(":")

    # host:port
    if len(parts) == 2:
        host, port = parts
        return f"http://{host}:{port}"

    # host:port:username:password
    if len(parts) == 4:
        host, port, user, password = parts

        return (
            f"http://{quote(user, safe='')}:"
            f"{quote(password, safe='')}@"
            f"{host}:{port}"
        )

    raise ValueError("Unrecognised proxy format")


def load_proxies(path: str):
    file = Path(path)

    if not file.exists():
        raise SystemExit(f"Proxy file not found: {path}")

    proxies = []

    for number, line in enumerate(file.read_text().splitlines(), start=1):
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        try:
            proxies.append(parse_proxy(line))
        except ValueError as exc:
            raise SystemExit(f"Invalid proxy on line {number}: {exc}")

    return proxies


def mixed_sequence(n_android, n_desktop, shuffle=False, seed=None):
    total = n_android + n_desktop

    if total == 0:
        return []

    if shuffle:
        sequence = (
            ["android"] * n_android
            + ["desktop"] * n_desktop
        )
        random.Random(seed).shuffle(sequence)
        return sequence

    sequence = []
    android_count = 0
    desktop_count = 0

    for i in range(total):
        android_target = (i + 1) * n_android / total
        desktop_target = (i + 1) * n_desktop / total

        if (
            android_count < n_android
            and (
                android_target - android_count
                >= desktop_target - desktop_count
                or desktop_count >= n_desktop
            )
        ):
            sequence.append("android")
            android_count += 1
        else:
            sequence.append("desktop")
            desktop_count += 1

    return sequence


def build_plan(
    proxies,
    n_android,
    n_desktop,
    prefix="",
    shuffle=False,
    seed=None,
):
    total = n_android + n_desktop

    if len(proxies) < total:
        raise SystemExit(
            f"Need {total} proxies, but only {len(proxies)} found."
        )

    width = max(3, len(str(max(n_android, n_desktop, 1))))

    counters = {
        "android": 0,
        "desktop": 0,
    }

    plan = []

    sequence = mixed_sequence(
        n_android,
        n_desktop,
        shuffle,
        seed,
    )

    for proxy, device_type in zip(proxies, sequence):
        counters[device_type] += 1

        name = (
            f"{prefix}{device_type}-"
            f"{counters[device_type]:0{width}d}"
        )

        plan.append({
            "name": name,
            "device_type": device_type,
            "proxy": proxy,
        })

    return plan


def save_profiles(path, profiles):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(profiles, indent=2))
    temporary.replace(path)


async def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--proxies", default="proxies.txt")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--android", type=int, default=60)
    parser.add_argument("--desktop", type=int, default=40)
    parser.add_argument("--shuffle", action="store_true")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--out", default="profiles.json")
    parser.add_argument("--geoip", action="store_true")

    args = parser.parse_args()

    if args.android < 0 or args.desktop < 0:
        raise SystemExit("Profile counts cannot be negative.")

    if args.android + args.desktop == 0:
        raise SystemExit("At least one profile is required.")

    proxies = load_proxies(args.proxies)

    plan = build_plan(
        proxies,
        args.android,
        args.desktop,
        args.prefix,
        args.shuffle,
        args.seed,
    )

    output = Path(args.out)

    if output.exists():
        profiles = json.loads(output.read_text())

        if not isinstance(profiles, list):
            raise SystemExit("profiles.json must contain a JSON list.")
    else:
        profiles = []

    existing_names = {
        profile["name"]
        for profile in profiles
        if "name" in profile
    }

    print(f"Proxies found: {len(proxies)}")
    print(f"Profiles planned: {len(plan)}")
    print(f"Already recorded: {len(existing_names)}")

    for item in plan:
        name = item["name"]

        if name in existing_names:
            print(f"[{name}] Already recorded. Skipping.")
            continue

        browser = None

        try:
            print(f"\nCreating {name} ({item['device_type']})")

            browser = await launch_async(
                profile=name,
                proxy=item["proxy"],
                proxy_auth="native",
                headless=True,
                geoip=args.geoip,
                device_type=item["device_type"],
            )

            await browser.close()
            browser = None

            profiles.append(item)
            save_profiles(output, profiles)
            existing_names.add(name)

            print(f"[{name}] Created successfully.")

        except LicenseError:
            raise SystemExit(
                "AntiBrow license missing. Run: python -m antibrow login"
            )

        except Exception as exc:
            print(f"[{name}] FAILED: {type(exc).__name__}: {exc}")

        finally:
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass

    android_total = sum(
        p.get("device_type") == "android" for p in profiles
    )

    desktop_total = sum(
        p.get("device_type") == "desktop" for p in profiles
    )

    print("\nCreation finished.")
    print(f"Recorded profiles: {len(profiles)}")
    print(f"Android: {android_total}")
    print(f"Desktop: {desktop_total}")


if __name__ == "__main__":
    asyncio.run(main())
