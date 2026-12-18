# Dashboard upgrade — authorized browser QA

## Install
1. Stop your old dashboard and any running scripts. Back up `dashboard.py`, `proxies.txt`, `profiles.json` and `progress.json`.
2. Copy `dashboard.py`, `dashboard_runner.py` and `requirements-dashboard.txt` into your existing project directory. Keep `recording.py`, `open_profiles.py`, `create_profiles.py` and `.env` in place. If the creation file has a different name, edit `CREATE_SCRIPT` in `dashboard.py`.
3. In your existing virtualenv: `pip install -r requirements-dashboard.txt`.
4. `python dashboard.py`. Enter a strong password (12+ characters). Visit `http://127.0.0.1:8000` and log in with username `admin` and that password. You may set `DASHBOARD_USER` and `DASHBOARD_PASSWORD` in the launching environment instead; don't put passwords in shell history or source control.

## Existing code requirements
- `create_profiles.py` must support `--proxies`, `--android`, `--desktop`, `--prefix` as in your supplied code.
- `open_profiles.py` must have `PROGRESS` as a module-level Path and `main()`, `--profile`, `--query`, `--show`. Keep its updated protocol validation supporting HTTP/HTTPS/SOCKS5.
- `recording.py` stays unchanged. The adapter redirects `open_profiles.PROGRESS` to a job-specific file and calls the existing `main()`; it does not alter the browser task. The runner is launched once per profile, serially, with a two-second gap between profiles. Use only for authorized QA and respect service restrictions. Detected CAPTCHA/unusual-traffic stops the job, and blocked jobs cannot be resumed or retried through the dashboard.

## Usage and behavior
- Upload or paste proxies using your original `host:port:username:password` format. Select the actual protocol. Saved entries are normalized into URLs in `proxies.txt`. Append, replace, reset, or remove exact duplicates. Duplicate detection compares full normalized entries, not exit IPs. Existing profile mappings are not altered. Connectivity check is one HTTPS request to example.com per distinct proxy, with a finite connection/read timeout; it is not a guarantee of access elsewhere. Results and latency are stored in SQLite; no credentials are returned by this API.
- Choose all, half (rounded up) or a custom count, and matching Android/Desktop counts. Uses first N proxy lines in a temporary file and a new unique profile-name prefix unless one is entered. The full proxy list stays intact. New mappings are appended by the original creation script to profiles.json. To run only the new batch, enter its prefix in the task settings.
- Run/Resume starts a first job if no history exists; otherwise continues the selected job with its saved keyword. Fresh Run always creates a new job (starts at first selected profile) without deleting prior jobs, proxies, profiles, or legacy progress.json. Old progress.json is not imported; first new job starts at its first profile. Pause takes effect after current profile. Stop signals the child process with SIGINT and waits for cleanup. If stopped mid-profile, completion is unknown and the profile remains pending. Retry failed marks failed tasks pending and continues pending tasks, excluding blocked jobs. No automatic retry.
- The supplied task can return early while the runner reports success. The dashboard requires the original `Task finished.` and `Task completed.` log markers plus exit status zero. This is a heuristic, not independent proof of a successful browser outcome; the original task can log completion even after a nonfatal error. If you later change the log markers, update the dashboard classifier. No change to recording.py is required for this version. ETA uses mean duration of finished attempts multiplied by remaining tasks; it excludes pauses, setup and other overhead. The job table counts processed, completed, failed, blocked and pending separately.
- Job histories, statuses, log lines, proxy checks and keyword history persist in `dashboard_data/dashboard.sqlite3`. Per-job original-runner progress is stored in `dashboard_data/<job>.json`. CSV export includes the selected job's task records. Protect this folder and your original files. Passwords in proxies.txt and profiles.json remain plaintext; do not share the directory. Do not run another dashboard/CLI against these files simultaneously. The dashboard is designed for one local operator and one active operation.
- CPU, RAM, disk and host uptime use psutil. Displayed metrics are host-level snapshots.

## Secure remote VPS use
Run the dashboard on your VPS (same installation steps) from an SSH terminal or tmux. It binds to 127.0.0.1:8000 only. From your Mac, use:

```bash
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 USER@VPS_IP
```

Open `http://127.0.0.1:8000` locally while the SSH tunnel is open. Use SSH keys and verify the host key. Do not expose port 8000 to the internet or bind to 0.0.0.0. Browser Basic Auth is protected in transit by SSH, not by direct HTTP. Restarting the server requires a password again unless supplied in its environment. This is not an internet-facing multi-user production server. Closing the SSH tunnel disconnects the UI, not a dashboard running inside tmux on the VPS.

## Testing and limits
Python syntax and simulated runner/HTTP/API tests are provided in the accompanying testing notes. Actual licensed AntiBrow execution, live proxy connectivity, remote deployment and browser rendering have not been verified here. No promise of browser cleanup after a forced OS shutdown; a recovered running task becomes pending and may need manual review. Keep backups.
