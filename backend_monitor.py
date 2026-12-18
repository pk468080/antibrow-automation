"""Read-only monitoring for the supplied local profile and progress files."""
import json
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlsplit


def read_json(path, expected):
    try:
        with path.open(encoding='utf-8-sig') as f:
            value = json.load(f)
        if not isinstance(value, expected):
            return None, 'Unexpected JSON structure'
        return value, 'Available'
    except FileNotFoundError:
        return None, 'Not found'
    except (OSError, UnicodeError, ValueError):
        return None, 'Unreadable or invalid JSON'


def proxy_status(value):
    # Do not display endpoints or credentials, even in malformed records.
    if not isinstance(value, str) or not value.strip():
        return 'Missing'
    try:
        u = urlsplit(value)
        if u.scheme.lower() not in ('http', 'https'):
            return 'Non-HTTP or unsupported'
        if not u.hostname or not u.port:
            return 'Invalid endpoint'
        if u.path not in ('', '/') or u.query or u.fragment:
            return 'Invalid endpoint'
        return 'HTTP configured' if u.scheme == 'http' else 'HTTPS configured'
    except ValueError:
        return 'Invalid endpoint'


def snapshot(folder):
    folder = Path(folder).expanduser()
    profiles, ps = read_json(folder / 'profiles.json', list)
    progress, ds = read_json(folder / 'progress.json', list)
    rows, seen = [], set()
    invalid, duplicates = 0, 0
    done = {v for v in (progress or []) if isinstance(v, str)}
    invalid_progress = sum(not isinstance(v, str) for v in (progress or []))
    for p in profiles or []:
        if not isinstance(p, dict) or not isinstance(p.get('name'), str) or not p['name'].strip():
            invalid += 1
            continue
        name = p['name']
        if name in seen:
            duplicates += 1
            continue
        seen.add(name)
        device = p.get('device_type')
        rows.append({'Profile': name, 'Device': device if device in ('android', 'desktop') else 'unknown',
                     'Proxy configuration': proxy_status(p.get('proxy')),
                     'Progress': ('Unknown' if progress is None and ds != 'Not found' else 'Recorded complete' if name in done else 'Not recorded complete')})
    files = []
    for name, status in [('profiles.json', ps), ('progress.json', ds), ('create_profiles.py', None), ('open_profiles.py', None), ('recording.py', None), ('proxies.txt', None)]:
        path = folder / name
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
            status = status or ('Present' if path.is_file() else 'Not a file')
        except OSError:
            modified = '—'
            status = status or 'Not found / inaccessible'
        files.append({'File': name, 'Status': status, 'Last modified': modified})
    return {'rows': rows, 'files': files, 'total': len(seen), 'completed': len(done & seen),
            'unmatched': len(done - seen), 'invalid': invalid, 'duplicates': duplicates,
            'invalid_progress': invalid_progress, 'profiles_status': ps, 'progress_status': ds}
