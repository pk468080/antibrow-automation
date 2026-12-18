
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

    if "://" in line:
        return line

    if "@" in line:
        return "http://" + line

    parts = line.split(":")

    if len(parts) == 2:
        host, port = parts
        return f"http://{host}:{port}"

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

    for number, line in enumerate(
        file.read_text(encoding="utf-8-sig").splitlines(),
        start=1
    ):
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        try:
            proxies.append(parse_proxy(line))
        except ValueError as exc:
            raise SystemExit(
                f"Invalid proxy on line {number}: {exc}"
            )

    if not proxies:
        raise SystemExit("No valid proxies found in proxies.txt")

    return proxies


def calculate_device_counts(total, android=None, desktop=None):
    """
    Automatically allocate 60% Android and 40% Desktop.
    Explicit counts can override the automatic allocation.
    """

    if android is None and desktop is None:
        android = round(total * 0.60)
        desktop = total - android

    elif android is None:
        android = total - desktop

    elif desktop is None:
        desktop = total - android

    if android < 0 or desktop < 0:
        raise SystemExit("Profile counts cannot be negative.")

    if android + desktop != total:
        raise SystemExit(
            f"Your requested profile count is {android + desktop}, "
            f"but proxies.txt contains {total} proxies. "
            "Use counts that add up to the number of proxies."
        )

    return android, desktop


def mixed_sequence(n_android, n_desktop, shuffle=False, seed=None):
    total = n_android + n_desktop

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

    if len(proxies) != total:
        raise SystemExit(
            f"Expected {total} proxies, found {len(proxies)}."
        )

    width = max(
        3,
        len(str(max(n_android, n_desktop, 1)))
    )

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

    temporary.write_text(
        json.dumps(profiles, indent=2),
        encoding="utf-8"
    )

    temporary.replace(path)


async def main():
    parser = argparse.ArgumentParser(
        description="Create one AntiBrow profile per proxy."
    )

    parser.add_argument("--proxies", default="proxies.txt")
    parser.add_argument("--prefix", default="")

    # Automatic counts when not specified.
    parser.add_argument("--android", type=int, default=None)
    parser.add_argument("--desktop", type=int, default=None)

    parser.add_argument("--shuffle", action="store_true")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--out", default="profiles.json")
    parser.add_argument("--geoip", action="store_true")

    args = parser.parse_args()

    proxies = load_proxies(args.proxies)
    total_proxies = len(proxies)

    android, desktop = calculate_device_counts(
        total_proxies,
        args.android,
        args.desktop,
    )

    plan = build_plan(
        proxies,
        android,
        desktop,
        args.prefix,
        args.shuffle,
        args.seed,
    )

    output = Path(args.out)

    if output.exists():
        try:
            profiles = json.loads(
                output.read_text(encoding="utf-8")
            )
        except json.JSONDecodeError:
            raise SystemExit(
                "profiles.json is invalid JSON. "
                "Back it up and repair it before continuing."
            )

        if not isinstance(profiles, list):
            raise SystemExit(
                "profiles.json must contain a JSON list."
            )
    else:
        profiles = []

    existing_names = {
        profile["name"]
        for profile in profiles
        if isinstance(profile, dict) and "name" in profile
    }

    print("\n========== PROFILE PLAN ==========")
    print(f"Valid proxies found: {total_proxies}")
    print(f"Total profiles planned: {len(plan)}")
    print(f"Android profiles: {android}")
    print(f"Desktop profiles: {desktop}")
    print(f"Already recorded: {len(existing_names)}")
    print("==================================\n")

    for index, item in enumerate(plan, start=1):
        name = item["name"]

        if name in existing_names:
            print(
                f"[{index}/{len(plan)}] "
                f"{name} already recorded. Skipping."
            )
            continue

        browser = None

        try:
            print(
                f"\n[{index}/{len(plan)}] "
                f"Creating {name} ({item['device_type']})"
            )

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
                "AntiBrow license missing. "
                "Run: python -m antibrow login"
            )

        except Exception as exc:
            print(
                f"[{name}] FAILED: "
                f"{type(exc).__name__}: {exc}"
            )

        finally:
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass

    android_total = sum(
        p.get("device_type") == "android"
        for p in profiles
    )

    desktop_total = sum(
        p.get("device_type") == "desktop"
        for p in profiles
    )

    print("\n========== CREATION FINISHED ==========")
    print(f"Proxies detected: {total_proxies}")
    print(f"Profiles recorded: {len(profiles)}")
    print(f"Android recorded: {android_total}")
    print(f"Desktop recorded: {desktop_total}")
    print(f"Output file: {output.resolve()}")
    print("=======================================\n")


if __name__ == "__main__":
    asyncio.run(main())
