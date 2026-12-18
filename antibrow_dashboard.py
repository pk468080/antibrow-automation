"""Local proxy manager and launcher for the existing scripts. Python 3.9+; no dependencies."""
import ast
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
from collections import deque, Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
PROXIES = ROOT / 'proxies.txt'
CREATE_SCRIPT = 'create_profiles.py'  # change if your filename differs
RUN_SCRIPT = 'open_profiles.py'
TOKEN = secrets.token_urlsafe(32)
PORT = 8000
LOCK = threading.RLock()
LOG = deque(maxlen=300)
JOB = {'process': None, 'status': 'Idle'}
SCHEMES = {'http', 'https', 'socks5'}


def make_proxy(scheme, host, port, username='', password=''):
    if scheme not in SCHEMES:
        raise ValueError('Unsupported proxy type.')
    host = host.strip().strip('[]')
    if not host or not re.fullmatch(r'[A-Za-z0-9.:%_-]+', host):
        raise ValueError('Invalid host.')
    if ':' in host:
        import ipaddress
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError('Invalid IPv6 host.') from None
        host = '[' + host + ']'
    try:
        port = int(port)
    except (ValueError, TypeError):
        raise ValueError('Invalid port.') from None
    if not 1 <= port <= 65535:
        raise ValueError('Port must be between 1 and 65535.')
    if bool(username) != bool(password):
        raise ValueError('Provide both username and password, or leave both blank.')
    auth = f'{quote(username, safe="")}:{quote(password, safe="")}@' if username else ''
    return f'{scheme}://{auth}{host}:{port}'


def normalize(line, scheme=None):
    line = line.strip()
    raw = line.split(':', 3)
    if len(raw) == 4 and raw[1].isdigit() and '://' not in line:
        return make_proxy(scheme or 'http', *raw)
    if '://' in line or '@' in line or line.startswith('['):
        value = line if '://' in line else 'http://' + line
        try:
            p = urlsplit(value)
            if p.scheme not in SCHEMES or p.path not in ('', '/') or p.query or p.fragment:
                raise ValueError('Invalid proxy URL.')
            return make_proxy(scheme or p.scheme, p.hostname or '', p.port,
                              unquote(p.username or ''), unquote(p.password or ''))
        except ValueError:
            raise ValueError('Invalid proxy URL or credentials.') from None
    parts = line.split(':', 3)
    if len(parts) == 2:
        return make_proxy(scheme or 'http', parts[0], parts[1])
    if len(parts) == 4:
        return make_proxy(scheme or 'http', *parts)
    raise ValueError('Expected host:port, host:port:user:password or a proxy URL.')


def parse_text(text, scheme=None):
    result = []
    for i, line in enumerate(text.lstrip('\ufeff').splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        try:
            result.append(normalize(line, scheme))
        except ValueError as exc:
            raise ValueError(f'Line {i}: {exc}') from None
    return result


def atomic_write(path, lines):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.proxies-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            out.write('\n'.join(lines) + ('\n' if lines else ''))
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def current():
    return parse_text(PROXIES.read_text(encoding='utf-8-sig')) if PROXIES.exists() else []


def busy():
    return JOB['process'] is not None


def default_query():
    """Read the literal default without importing or executing recording.py."""
    try:
        tree = ast.parse((ROOT / 'recording.py').read_text(encoding='utf-8-sig'))
        for node in reversed(tree.body):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == 'SEARCH_QUERY_DEFAULT'
                for target in node.targets
            ):
                value = ast.literal_eval(node.value)
                return value if isinstance(value, str) else ''
    except (OSError, SyntaxError, ValueError, TypeError):
        pass
    return ''


def info():
    with LOCK:
        try:
            proxies = current()
            error = ''
        except (ValueError, UnicodeError):
            proxies = []
            error = 'Existing proxies.txt contains invalid entries. Replace it or repair it manually.'
        counts = Counter(urlsplit(p).scheme for p in proxies)
        return {'total': len(proxies), 'counts': dict(counts), 'error': error,
                'status': JOB['status'], 'busy': busy(), 'logs': list(LOG),
                'default_query': default_query(),
                'profiles_exist': (ROOT / 'profiles.json').exists(),
                'progress_exists': (ROOT / 'progress.json').exists()}


def save(data):
    scheme = data.get('scheme')
    if scheme not in SCHEMES:
        raise ValueError('Select a valid proxy type.')
    mode = data.get('mode')
    if mode not in ('append', 'replace'):
        raise ValueError('Select append or replace.')
    if data.get('kind') == 'manual':
        entries = [make_proxy(scheme, data.get('host', ''), data.get('port', ''),
                              data.get('username', ''), data.get('password', ''))]
    else:
        entries = parse_text(data.get('text', ''), scheme)
    if not entries:
        raise ValueError('No proxy entries supplied.')
    with LOCK:
        if busy():
            raise ValueError('Stop the current job before editing proxies.')
        # Preserve order and duplicates: one input line = one profile in existing script.
        existing = current() if mode == 'append' else []
        atomic_write(PROXIES, existing + entries)
    return f'Saved {len(entries)} entries ({mode}).'


def redact(line):
    return re.sub(r'(?i)((?:https?|socks5)://)[^\s/@]+:[^\s/@]+@', r'\1[redacted]@', line)


def collect(process, private_values):
    try:
        for line in process.stdout:
            line = redact(line.rstrip())
            for value in private_values:
                if value:
                    line = line.replace(value, '[redacted]')
            with LOCK:
                LOG.append(line)
        code = process.wait()
    finally:
        with LOCK:
            JOB['status'] = f'Finished (exit {process.returncode})'
            JOB['process'] = None


def start(data):
    with LOCK:
        if busy():
            raise ValueError('A job is already running.')
        action = data.get('action')
        if action not in ('create', 'run'):
            raise ValueError('Unknown action.')
        script = ROOT / (CREATE_SCRIPT if action == 'create' else RUN_SCRIPT)
        if not script.is_file():
            raise ValueError(f'Missing {script.name}. Put dashboard.py in the existing project folder.')
        proxies = current()
        if action == 'create' and not proxies:
            raise ValueError('Save proxies first.')
        profiles_path = ROOT / 'profiles.json'
        if profiles_path.exists() and action == 'create':
            try:
                profiles = json.loads(profiles_path.read_text())
                saved = [p['proxy'] for p in profiles]
            except (ValueError, TypeError, KeyError):
                raise ValueError('profiles.json is invalid; repair or back it up first.') from None
            if saved and saved != proxies[:len(saved)]:
                raise ValueError('Saved profile mappings do not match the current proxy order. Back up profiles.json and progress.json and use a fresh profile prefix before creating again.')
        if action == 'run':
            if not profiles_path.is_file():
                raise ValueError('Create profiles first.')
            try:
                profiles = json.loads(profiles_path.read_text())
                saved = [p['proxy'] for p in profiles]
            except (ValueError, TypeError, KeyError):
                raise ValueError('profiles.json is invalid; repair or back it up first.') from None
            if not saved:
                raise ValueError('No saved profiles. Create profiles first.')
            if Counter(saved) - Counter(proxies):
                raise ValueError('Saved profiles use proxies that are no longer in proxies.txt. Back up the old mappings and create fresh profiles before running.')
        args = [sys.executable, '-u', str(script)]
        if action == 'create':
            prefix = str(data.get('prefix', '')).strip()
            if prefix:
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,50}', prefix):
                    raise ValueError('Use letters, numbers, hyphens or underscores for the prefix.')
                args.extend(['--prefix', prefix])
        if action == 'run':
            query = data.get('query', '')
            if not isinstance(query, str) or len(query) > 500 or '\x00' in query:
                raise ValueError('Enter a valid keyword (up to 500 characters).')
            query = query.strip()
            if query:
                args.append('--query=' + query)
        # Blank keyword retains the existing runner's environment/default behavior.
        fresh = action == 'run' and data.get('fresh') is True
        if fresh:
            args.extend(['--reset', '--start', '1'])
        if action == 'run' and data.get('show') is True:
            args.append('--show')
        private_values = set()
        for proxy in proxies:
            p = urlsplit(proxy)
            if p.password:
                private_values.update((p.password, unquote(p.password)))
        LOG.clear()
        LOG.append(f'Starting {script.name}')
        if action == 'run':
            LOG.append('Fresh run: reset progress and start at profile 1.' if fresh else 'Resume run: skip completed profiles.')
        process = subprocess.Popen(args, cwd=ROOT, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, errors='replace',
                                   start_new_session=True, env=os.environ.copy())
        JOB.update(process=process, status=('Fresh run — starting from profile 1' if fresh else f'Running {script.name}'))
        threading.Thread(target=collect, args=(process, private_values), daemon=True).start()
        return 'Fresh run started from profile 1.' if fresh else 'Job started.'


HTML = r'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Proxy Control Panel</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f1f5f9;color:#182437;font:15px system-ui,sans-serif}main{max-width:1000px;margin:auto;padding:30px 18px}header{margin-bottom:24px}h1{font-size:30px;margin:0 0 5px}h2{font-size:17px;margin:0 0 15px}p{color:#53647a;line-height:1.5}section{background:white;border:1px solid #dce4ed;border-radius:14px;padding:20px;margin-bottom:16px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.stat{background:#f3f6fa;padding:12px;border-radius:9px}.stat b{display:block;font-size:27px}label{display:block;font-size:13px;font-weight:600;margin:12px 0 6px}input,select,textarea{width:100%;font:inherit;padding:10px;border:1px solid #cbd5e1;border-radius:7px;background:white}textarea{min-height:106px;resize:vertical}button{font:600 14px system-ui;border:0;border-radius:8px;background:#2257c5;color:white;padding:11px 14px;cursor:pointer;margin:10px 5px 0 0}button.secondary{background:#e5ebf3;color:#24364c}button.danger{background:#a82a35}button:disabled{opacity:.45;cursor:not-allowed}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#101d2e;color:#d2e5fa;padding:15px;border-radius:8px;height:245px;overflow:auto;font-size:12px}#notice{min-height:24px;color:#344e75;font-weight:600}small{color:#53647a}code{font-size:13px}input[type=checkbox]{width:auto} @media(max-width:660px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:1fr 1fr}}
</style><main><header><h1>Proxy Control Panel</h1><p>Your existing scripts, one local dashboard. Browser task settings remain in recording.py; the search keyword can be overridden here.</p></header>
<section><h2>Saved proxies · proxies.txt</h2><div class="stats"><div class="stat"><small>Total entries</small><b id="total">0</b></div><div class="stat"><small>HTTP</small><b id="http">0</b></div><div class="stat"><small>HTTPS</small><b id="https">0</b></div><div class="stat"><small>SOCKS5</small><b id="socks5">0</b></div></div><p>Entries persist after closing or restarting the dashboard. Proxy credentials are not displayed.</p><button class="danger edit" id="reset">Reset proxies.txt</button><div id="state"></div></section>
<section><h2>Import settings</h2><div class="grid"><div><label for="scheme">Proxy protocol</label><select id="scheme"><option value="http">HTTP</option><option value="socks5">SOCKS5</option><option value="https">HTTPS</option></select></div><div><label for="mode">Save mode</label><select id="mode"><option value="append">Append to existing proxies</option><option value="replace">Replace all saved proxies</option></select></div></div><p><small>The selected protocol is applied to every newly imported entry, including URLs with an existing protocol. Existing entries are untouched in append mode. Select the actual protocol provided by your proxy vendor.</small></p></section>
<div class="grid"><section><h2>Upload or paste proxy list</h2><label for="file">Upload TXT file</label><input id="file" type="file" accept=".txt,text/plain"><button class="edit" id="upload">Save uploaded file</button><label for="bulk">Or paste one proxy per line</label><textarea id="bulk" placeholder="host:port:username:password"></textarea><button class="edit" id="paste">Save pasted proxies</button></section>
<section><h2>Add a single proxy</h2><label for="host">Host / IP address</label><input id="host" placeholder="proxy.example.com"><label for="port">Port</label><input id="port" type="number" min="1" max="65535" placeholder="1080"><label for="username">Username (optional)</label><input id="username" autocomplete="off"><label for="password">Password (optional)</label><input id="password" type="password" autocomplete="new-password"><button class="edit" id="manual">Save proxy</button></section></div>
<section><h2>Existing script controls</h2><p>Create profiles using proxies.txt, or run saved profiles using the task in recording.py. Changing proxies.txt does not update existing profiles.json.</p><label for="query">Search keyword</label><input id="query" type="text" maxlength="500" placeholder="Enter search keyword" autocomplete="off"><p><small>Run and Fresh Run use this keyword. Leave blank to use the existing runner default. For a new keyword, use Fresh Run to avoid skipping profiles completed for a previous keyword.</small></p><label for="prefix">Optional fresh profile prefix (creation only)</label><input id="prefix" placeholder="e.g. batch2-" maxlength="50"><label><input id="show" type="checkbox"> Show browser windows when running profiles</label><button class="edit secondary" id="create">Create profiles</button><button class="edit" id="run">Run / Resume</button><button class="danger" id="stop" disabled>Stop</button><button class="edit secondary" id="fresh">Fresh Run (from 1)</button><p><small>Run / Resume skips completed profiles. Stop preserves saved progress. Fresh Run clears progress.json through the existing runner and starts again at the first saved profile. It keeps proxies.txt and profiles.json.</small></p><p id="status">Idle</p><pre id="logs"></pre></section><div role="status" id="notice"></div></main>
<script>
const token='__TOKEN__'; const $=id=>document.getElementById(id); let requestBusy=false; let queryInitialized=false;
async function api(path,data){const res=await fetch(path,{method:data===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},...(data===undefined?{}:{body:JSON.stringify(data)})});const json=await res.json();if(!res.ok)throw Error(json.error||'Request failed');return json;}
async function refresh(){try{const s=await api('/state');if(!queryInitialized){if(document.activeElement!==$('query')&&!$('query').value)$('query').value=s.default_query||'';queryInitialized=true;}$('query').disabled=s.busy||requestBusy;$('total').textContent=s.total;for(const p of ['http','https','socks5'])$(p).textContent=s.counts[p]||0;$('state').textContent=s.error||(s.profiles_exist?'profiles.json exists. Proxy changes do not modify its mappings.':'No saved profiles yet.');$('status').textContent=s.status;const log=$('logs');const atBottom=log.scrollHeight-log.scrollTop-log.clientHeight<40;log.textContent=s.logs.join('\n');if(atBottom)log.scrollTop=log.scrollHeight;document.querySelectorAll('.edit').forEach(b=>b.disabled=s.busy||requestBusy);$('stop').disabled=!s.busy||requestBusy;}catch(e){$('status').textContent=e.message;}}
async function act(path,data,clear){if(requestBusy)return;requestBusy=true;try{const r=await api(path,data);$('notice').textContent=r.message;if(clear)clear();}catch(e){$('notice').textContent=e.message;alert(e.message);}finally{requestBusy=false;await refresh();}}
function settings(){return {scheme:$('scheme').value,mode:$('mode').value};}
function confirmSave(){return $('mode').value!=='replace'||confirm('Replace all entries in proxies.txt? Existing profile mappings will not be updated.');}
$('upload').onclick=async()=>{const file=$('file').files[0];if(!file)return alert('Choose a TXT file.');if(file.size>2000000)return alert('File must be under 2 MB.');if(confirmSave())await act('/save',{...settings(),kind:'bulk',text:await file.text()},()=>{$('file').value='';});};
$('paste').onclick=()=>{if(confirmSave())act('/save',{...settings(),kind:'bulk',text:$('bulk').value},()=>{$('bulk').value='';});};
$('manual').onclick=()=>{if(confirmSave())act('/save',{...settings(),kind:'manual',host:$('host').value,port:$('port').value,username:$('username').value,password:$('password').value},()=>{$('password').value='';});};
$('reset').onclick=()=>{if(confirm('Clear proxies.txt? profiles.json and progress.json will be kept.'))act('/reset',{});};
$('create').onclick=()=>act('/start',{action:'create',prefix:$('prefix').value});$('run').onclick=()=>act('/start',{action:'run',query:$('query').value,show:$('show').checked});$('fresh').onclick=()=>{if(confirm('Start again from profile 1? Saved task progress will be reset. Proxies and browser profiles will be kept.'))act('/start',{action:'run',fresh:true,query:$('query').value,show:$('show').checked});};$('stop').onclick=()=>act('/stop',{});refresh();setInterval(refresh,1000);
</script></html>'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, data, html=False):
        raw = (data if html else json.dumps(data)).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self):
        return self.headers.get('Host') in (f'127.0.0.1:{PORT}', f'localhost:{PORT}')

    def authorized(self):
        return self.allowed() and secrets.compare_digest(self.headers.get('X-Local-Token', ''), TOKEN)

    def do_GET(self):
        if not self.allowed():
            return self.send(403, {'error': 'Local access only.'})
        if self.path == '/':
            return self.send(200, HTML.replace('__TOKEN__', TOKEN), html=True)
        if self.path == '/state' and self.authorized():
            return self.send(200, info())
        self.send(404, {'error': 'Not found.'})

    def do_POST(self):
        if not self.authorized():
            return self.send(403, {'error': 'Local access only.'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 5_000_000:
                raise ValueError('Invalid request size.')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError('Invalid request.')
            if self.path == '/save':
                message = save(data)
            elif self.path == '/reset':
                with LOCK:
                    if busy():
                        raise ValueError('Stop the job before resetting proxies.')
                    atomic_write(PROXIES, [])
                message = 'proxies.txt cleared. Existing profiles and progress were kept.'
            elif self.path == '/start':
                message = start(data)
            elif self.path == '/stop':
                with LOCK:
                    if not busy():
                        raise ValueError('No job running.')
                    JOB['process'].send_signal(signal.SIGINT)
                    JOB['status'] = 'Stop requested; waiting for script cleanup.'
                message = 'Stop requested.'
            else:
                return self.send(404, {'error': 'Not found.'})
            return self.send(200, {'message': message})
        except (ValueError, TypeError, AttributeError, OSError) as exc:
            return self.send(400, {'error': str(exc) if isinstance(exc, ValueError) else 'Operation failed. Check inputs and local file permissions.'})


if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    print(f'Dashboard: http://127.0.0.1:{PORT}')
    print(f'Proxy storage: {PROXIES}')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with LOCK:
            if busy():
                JOB['process'].send_signal(signal.SIGINT)
    finally:
        server.server_close()
