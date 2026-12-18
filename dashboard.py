"""Local dashboard for authorized browser QA. Start with python dashboard.py."""
import ast, base64, csv, getpass, hmac, io, json, os, re, secrets, signal, sqlite3, subprocess, sys, tempfile, threading, time, uuid
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
PROXIES = ROOT / 'proxies.txt'
CREATE_SCRIPT = 'create_profiles.py'
RUN_SCRIPT = 'open_profiles.py'
PORT = 8000
DATA = ROOT / 'dashboard_data'
DB = DATA / 'dashboard.sqlite3'
LOCK = threading.RLock()
TOKEN = secrets.token_urlsafe(32)
SCHEMES = {'http','https','socks5'}
ACTIVE = {'job':None,'process':None,'pause':False,'stop':False,'kind':None}
AUTH = ('','')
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



@contextmanager
def connect():
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()

def sql(query, args=(), fetch=False):
    with LOCK, connect() as c:
        result = c.execute(query, args)
        return [dict(r) for r in result.fetchall()] if fetch else result.lastrowid

def init():
    DATA.mkdir(mode=0o700, exist_ok=True)
    with connect() as c:
        c.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, keyword TEXT, show_browser INTEGER, status TEXT, created REAL, updated REAL);
        CREATE TABLE IF NOT EXISTS tasks(job TEXT, seq INTEGER, profile TEXT, proxy_id TEXT, status TEXT, attempts INTEGER DEFAULT 0, seconds REAL DEFAULT 0, detail TEXT DEFAULT '', PRIMARY KEY(job,seq));
        CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT, ts REAL, line TEXT);
        CREATE TABLE IF NOT EXISTS keywords(keyword TEXT PRIMARY KEY, used REAL);
        CREATE TABLE IF NOT EXISTS checks(proxy_id TEXT PRIMARY KEY, status TEXT, ms INTEGER, checked REAL);
        ''')
        if 'proxy_id' not in {r[1] for r in c.execute('PRAGMA table_info(tasks)')}:
            c.execute('ALTER TABLE tasks ADD COLUMN proxy_id TEXT')
        c.execute("UPDATE jobs SET status='interrupted' WHERE status IN ('running','paused','stopping')")
        c.execute("UPDATE tasks SET status='pending',detail='Interrupted; completion unknown' WHERE status='running'")
    DB.chmod(0o600)

def busy(): return ACTIVE['kind'] is not None

def proxy_id(p):
    import hashlib
    return hashlib.sha256(p.encode()).hexdigest()

def safe_proxy(p):
    x=urlsplit(p)
    return f'{x.scheme}://{x.hostname}:{x.port}'

def save(data):
    scheme, mode=data.get('scheme'),data.get('mode')
    if scheme not in SCHEMES or mode not in ('append','replace'): raise ValueError('Choose protocol and save mode.')
    if data.get('kind')=='manual':
        entries=[make_proxy(scheme,data.get('host',''),data.get('port',''),data.get('username',''),data.get('password',''))]
    else: entries=parse_text(data.get('text',''),scheme)
    if not entries: raise ValueError('No proxy entries.')
    atomic_write(PROXIES,(current() if mode=='append' else [])+entries)
    return f'Saved {len(entries)} entries.'

def profiles():
    path=ROOT/'profiles.json'
    if not path.exists(): return []
    p=json.loads(path.read_text())
    if not isinstance(p,list) or any(not isinstance(x,dict) or not isinstance(x.get('name'),str) or not isinstance(x.get('proxy'),str) for x in p):
        raise ValueError('Invalid profiles.json.')
    if len({x['name'] for x in p})!=len(p): raise ValueError('Duplicate profile names in profiles.json.')
    return p

def log(job,line):
    line=re.sub(r'(?i)((?:https?|socks5)://)[^\s/@]+:[^\s/@]+@',r'\1[redacted]@',line.rstrip())
    for p in current():
        x=urlsplit(p)
        for secret in (x.password,unquote(x.password or '')):
            if secret: line=line.replace(secret,'[redacted]')
    sql('INSERT INTO logs(job,ts,line) VALUES(?,?,?)',(job,time.time(),line[:4000]))

def setjob(job,status): sql('UPDATE jobs SET status=?,updated=? WHERE id=?',(status,time.time(),job))

def run_process(args,job):
    with LOCK:
        if ACTIVE['stop']: return -2,[]
        process=subprocess.Popen(args,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace',start_new_session=True,env=os.environ.copy())
        ACTIVE['process']=process
    markers=[]
    try:
        for line in process.stdout:
            log(job,line)
            if 'Task finished.' in line or 'Task completed.' in line: markers.append(line.strip())
            if 'CAPTCHA' in line or 'unusual-traffic' in line: markers.append('BLOCKED')
        return process.wait(),markers
    finally:
        with LOCK:
            if process.poll() is None:
                process.terminate(); process.wait()
            if process.stdout is not None: process.stdout.close()
            ACTIVE['process']=None

def reset_active():
    with LOCK: ACTIVE.update(job=None,process=None,pause=False,stop=False,kind=None)

def start_thread(kind,job,target,*args):
    if busy(): raise ValueError('Another operation is active.')
    ACTIVE.update(kind=kind,job=job,pause=False,stop=False,process=None)
    def wrapper():
        try: target(*args)
        except Exception as e:
            log(job,'Operation failed: '+type(e).__name__)
            if kind=='run':
                sql("UPDATE tasks SET status='pending', detail='Interrupted; completion unknown' WHERE job=? AND status='running'",(job,))
                setjob(job,'interrupted')
        finally: reset_active()
    threading.Thread(target=wrapper,daemon=True).start()

def checker():
    import requests
    if any(urlsplit(p).scheme=='socks5' for p in current()):
        import socks  # installed by requests[socks]
    for p in dict.fromkeys(current()):
        if ACTIVE['stop']: break
        t=time.monotonic()
        try:
            with requests.Session() as session:
                session.trust_env=False
                r=session.get('https://example.com/',proxies={'http':p,'https':p},timeout=(5,8),allow_redirects=False,stream=True)
                status='working' if r.status_code==200 else f'HTTP {r.status_code}'
        except requests.RequestException: status='failed'
        sql('INSERT OR REPLACE INTO checks VALUES(?,?,?,?)',(proxy_id(p),status,round((time.monotonic()-t)*1000),time.time()))
    log('system','Proxy connectivity check ended. This does not verify geographic location or other websites.')

def integer(v,min_value,max_value):
    try: n=int(v)
    except (ValueError,TypeError): raise ValueError('Invalid numeric setting.') from None
    if not min_value<=n<=max_value: raise ValueError(f'Value must be {min_value}–{max_value}.')
    return n

def create(data):
    if not (ROOT/CREATE_SCRIPT).is_file(): raise ValueError('Missing '+CREATE_SCRIPT)
    p=current(); n=len(p)
    if not n: raise ValueError('Save proxies first.')
    mode=data.get('count_mode','all')
    count=n if mode=='all' else (n+1)//2 if mode=='half' else integer(data.get('count'),1,n)
    a=integer(data.get('android'),0,count); d=integer(data.get('desktop'),0,count)
    if a+d!=count: raise ValueError('Android + Desktop must equal selected count.')
    # Use a separate selection file; the persistent proxy list is never truncated.
    prefix=str(data.get('prefix','')).strip() or 'batch-'+uuid.uuid4().hex[:8]+'-'
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,50}',prefix): raise ValueError('Invalid profile prefix.')
    if any(x['name'].startswith(prefix) for x in profiles()): raise ValueError('Prefix already in use; choose a new prefix.')
    def work():
        path=DATA/'selected_proxies.txt'; atomic_write(path,p[:count])
        try:
            code,_=run_process([sys.executable,'-u',str(ROOT/CREATE_SCRIPT),'--proxies',str(path),'--android',str(a),'--desktop',str(d),'--prefix',prefix],'system')
            log('system',f'Profile creation exited {code}. See profiles.json for saved mappings.')
        finally: path.unlink(missing_ok=True)
    start_thread('create','system',work)
    return f'Creating {count} profiles with prefix {prefix}.'

def make_job(data):
    if not (ROOT/RUN_SCRIPT).is_file(): raise ValueError('Missing '+RUN_SCRIPT)
    p=profiles(); available=set(current())
    if not p: raise ValueError('Create profiles first.')
    prefix=str(data.get('run_prefix','')).strip()
    if prefix: p=[x for x in p if x['name'].startswith(prefix)]
    if not p: raise ValueError('No matching profiles.')
    if any(normalize(x['proxy']) not in available for x in p): raise ValueError('Selected profile mappings do not match saved proxies.')
    q=str(data.get('query','')).strip() or default_query()
    if not q or len(q)>500 or '\x00' in q: raise ValueError('Enter a keyword (1–500 characters).')
    job=uuid.uuid4().hex[:16]; now=time.time()
    with connect() as c:
        c.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?)',(job,q,int(data.get('show') is True),'ready',now,now))
        c.executemany('INSERT INTO tasks(job,seq,profile,proxy_id,status) VALUES(?,?,?,?,?)',[(job,i,x['name'],proxy_id(normalize(x['proxy'])),'pending') for i,x in enumerate(p,1)])
        c.execute('INSERT OR REPLACE INTO keywords VALUES(?,?)',(q,now))
    return job

def job_work(job):
    record=sql('SELECT * FROM jobs WHERE id=?',(job,),True)[0]
    setjob(job,'running')
    for task in sql("SELECT * FROM tasks WHERE job=? AND status='pending' ORDER BY seq",(job,),True):
        while ACTIVE['pause'] and not ACTIVE['stop']:
            setjob(job,'paused'); time.sleep(.25)
        if ACTIVE['stop']: break
        setjob(job,'running')
        seq=task['seq']; t=time.monotonic()
        sql("UPDATE tasks SET status='running',attempts=attempts+1 WHERE job=? AND seq=?",(job,seq))
        log(job,f"Starting {seq}: {task['profile']}")
        args=[sys.executable,'-u',str(ROOT/'dashboard_runner.py'),str(DATA/(job+'.json')),'--profile',task['profile'],'--query='+record['keyword']]
        if record['show_browser']: args.append('--show')
        code,marks=run_process(args,job)
        duration=time.monotonic()-t
        if ACTIVE['stop']: status,detail='pending','Stopped; completion unknown'
        elif 'BLOCKED' in marks: status,detail='blocked','Challenge detected; automatic retries disabled'
        elif code==0 and 'Task finished.' in marks and any('Task completed.' in x for x in marks): status,detail='completed','Original task reported completion'
        else: status,detail='failed',f'Exit {code}; no confirmed task completion'
        sql('UPDATE tasks SET status=?,seconds=?,detail=? WHERE job=? AND seq=?',(status,duration,detail,job,seq))
        log(job,f"{task['profile']}: {status}")
        if status=='blocked':
            setjob(job,'blocked'); return
        # Keep the original runner's default delay between profiles.
        if not ACTIVE['stop'] and sql("SELECT seq FROM tasks WHERE job=? AND status='pending' LIMIT 1",(job,),True):
            for _ in range(8):
                if ACTIVE['stop']: break
                time.sleep(.25)
    setjob(job,'stopped' if ACTIVE['stop'] else 'finished')

def resume(job,retry=False):
    if busy(): raise ValueError('Stop current operation first.')
    r=sql('SELECT * FROM jobs WHERE id=?',(job,),True)
    if not r: raise ValueError('Job not found.')
    if r[0]['status']=='blocked': raise ValueError('Job stopped due to a challenge; no automated resume or retry.')
    p={x['name']:normalize(x['proxy']) for x in profiles()}; available=set(current())
    tasks=sql('SELECT * FROM tasks WHERE job=?',(job,),True)
    if any(p.get(x['profile']) not in available or proxy_id(p[x['profile']]) != x['proxy_id'] for x in tasks): raise ValueError('Saved profile or proxy mapping is missing.')
    if retry: sql("UPDATE tasks SET status='pending' WHERE job=? AND status='failed'",(job,))
    if not sql("SELECT seq FROM tasks WHERE job=? AND status='pending'",(job,),True): raise ValueError('No pending profiles. Use Fresh Run or Retry Failed.')
    start_thread('run',job,job_work,job)
    return 'Job started.'

def state(selected=''):
    with LOCK:
        try: p=current(); error=''
        except (ValueError,OSError): p=[]; error='Invalid proxies.txt; replace or repair it.'
        counts=Counter(urlsplit(x).scheme for x in p); duplicates=len(p)-len(set(p))
        checks={r['proxy_id']:r for r in sql('SELECT * FROM checks',fetch=True)}
        rows=[{'proxy':safe_proxy(x),'count':n,**{k:v for k,v in checks.get(proxy_id(x),{}).items() if k!='proxy_id'}} for x,n in Counter(p).items()]
        jobs=sql('SELECT * FROM jobs ORDER BY created DESC LIMIT 100',fetch=True)
        selected=selected or (jobs[0]['id'] if jobs else '')
        tasks=sql('SELECT * FROM tasks WHERE job=? ORDER BY seq',(selected,),True)
        stats=Counter(x['status'] for x in tasks); samples=[x['seconds'] for x in tasks if x['status'] in ('completed','failed') and x['seconds']>0]
        eta=(sum(samples)/len(samples))*(stats['pending']+stats['running']) if samples else None
        logjob=ACTIVE['job'] if ACTIVE['job'] else (selected or 'system')
        logs=sql('SELECT line FROM logs WHERE job=? ORDER BY id DESC LIMIT 250',(logjob,),True)
        try: profile_count=len(profiles())
        except (ValueError,OSError): profile_count=0; error+=' Invalid profiles.json.'
        try:
            import psutil
            disk=psutil.disk_usage(str(ROOT)); monitor={'cpu':psutil.cpu_percent(),'ram':psutil.virtual_memory().percent,'disk':disk.percent,'uptime':time.time()-psutil.boot_time()}
        except Exception: monitor={}
        return dict(total=len(p),counts=dict(counts),duplicates=duplicates,proxies=rows[:1000],profile_count=profile_count,error=error,jobs=jobs,selected=selected,tasks=[{k:v for k,v in t.items() if k!='proxy_id'} for t in tasks],stats=dict(stats),eta=eta,active=ACTIVE['kind'],active_job=ACTIVE['job'],pause=ACTIVE['pause'],logs=[r['line'] for r in reversed(logs)],system_logs=[r['line'] for r in reversed(sql("SELECT line FROM logs WHERE job='system' ORDER BY id DESC LIMIT 250",fetch=True))],default_query=default_query(),keywords=sql('SELECT keyword FROM keywords ORDER BY used DESC LIMIT 100',fetch=True),monitor=monitor)

HTML = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Browser QA Control Center</title><style>
*{box-sizing:border-box}body{margin:0;background:#f0f4f8;color:#182437;font:14px system-ui,sans-serif}main{max-width:1200px;margin:auto;padding:25px 18px}h1{margin:0;font-size:29px}h2{font-size:18px;margin:0 0 12px}p,small{color:#53647a;line-height:1.5}section{background:white;border:1px solid #dce4ed;border-radius:12px;padding:18px;margin-bottom:16px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}.stat{background:#f3f6fa;padding:12px;border-radius:8px}.stat b{display:block;font-size:24px}label{display:block;font-weight:600;margin:10px 0 5px}input,select,textarea{width:100%;font:inherit;padding:9px;border:1px solid #cbd5e1;border-radius:6px;background:white}input[type=checkbox]{width:auto}textarea{min-height:90px}button,a.download{display:inline-block;text-decoration:none;font:600 13px system-ui;border:0;border-radius:7px;background:#2257c5;color:white;padding:10px 13px;cursor:pointer;margin:8px 4px 0 0}button.secondary,a.download{background:#e5ebf3;color:#24364c}button.danger{background:#a82a35}button:disabled{opacity:.45;cursor:not-allowed}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#101d2e;color:#d2e5fa;padding:14px;border-radius:7px;height:220px;overflow:auto;font-size:12px}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:8px;border-bottom:1px solid #e5eaf1;overflow-wrap:anywhere}.scroll{max-height:250px;overflow:auto}progress{width:100%;height:16px}#notice{position:sticky;bottom:8px;padding:12px;background:#182437;color:white;border-radius:8px;min-height:20px} @media(max-width:700px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:1fr 1fr}}
</style></head><body><main><h1>Browser QA Control Center</h1><p>Persistent proxy storage · Existing task scripts · SQLite job history · Local or SSH tunnel access</p>
<section><h2>Overview</h2><div class="stats"><div class="stat">Saved proxies<b id="total">0</b></div><div class="stat">Duplicate entries<b id="duplicates">0</b></div><div class="stat">Saved profiles<b id="profile_count">0</b></div><div class="stat">Current operation<b id="active">Idle</b></div></div><p id="error"></p><p id="monitor"></p></section>
<section><h2>Proxy manager</h2><div class="grid"><div><label>Protocol</label><select id="scheme"><option value="http">HTTP</option><option value="socks5">SOCKS5</option><option value="https">HTTPS</option></select><label>Save mode</label><select id="mode"><option value="append">Append</option><option value="replace">Replace</option></select><label>Upload TXT</label><input id="file" type="file" accept=".txt,text/plain"><button class="idle" id="upload">Save file</button><label>Paste proxies</label><textarea id="bulk" placeholder="host:port:username:password"></textarea><button class="idle" id="paste">Save pasted proxies</button></div><div><label>Host</label><input id="host"><label>Port</label><input id="port" type="number" min="1" max="65535"><label>Username</label><input id="username" autocomplete="off"><label>Password</label><input id="password" type="password" autocomplete="new-password"><button class="idle" id="manual">Save proxy</button></div></div><p id="counts"></p><button class="idle" id="check">Check connectivity</button><button class="idle secondary" id="dedupe">Remove exact duplicates</button><button class="idle danger" id="reset">Reset proxies.txt</button><p><small>Checks use HTTPS example.com; no search requests. Exact duplicate detection compares the full normalized proxy URL, not shared exit IPs. Passwords are hidden here.</small></p><div class="scroll"><table><thead><tr><th>Endpoint</th><th>Entries</th><th>Last check</th><th>Latency</th></tr></thead><tbody id="proxies"></tbody></table></div></section>
<div class="grid"><section><h2>Create profiles</h2><label>How many proxies?</label><select id="count_mode"><option value="all">All</option><option value="half">Half (rounded up)</option><option value="custom">Custom</option></select><label>Custom count</label><input id="count" type="number" min="1" value="1"><label>Android count</label><input id="android" type="number" min="0" value="0"><label>Desktop count</label><input id="desktop" type="number" min="0" value="0"><button class="secondary" id="auto">Auto 60:40</button><p id="allocation"></p><label>New profile prefix (optional)</label><input id="prefix" placeholder="Automatic unique prefix"><button class="idle" id="create">Create profiles</button><p><small>Uses the first selected entries; the full proxies.txt stays intact.</small></p></section>
<section><h2>Task settings</h2><label>Keyword</label><input id="query" maxlength="500" list="keywords" autocomplete="off"><datalist id="keywords"></datalist><label>Profile prefix filter (optional)</label><input id="run_prefix" placeholder="All saved profiles"><label><input type="checkbox" id="show"> Show browser windows</label><button class="idle" id="fresh">Fresh Run (new job)</button><p><small>Creates a new job from the first selected profile. Run / Resume below uses the selected job's saved keyword and pending profiles. Your recording.py is unchanged. Use only for authorized testing; stop on challenges.</small></p></section></div>
<section><h2>Execution center</h2><label>Job history</label><select id="job"></select><button class="idle" id="resume">Run / Resume</button><button id="pause" class="secondary">Pause after current profile</button><button id="unpause" class="secondary">Continue paused job</button><button class="danger" id="stop">Stop</button><button class="idle secondary" id="retry">Retry failed profiles</button><a class="download" id="report" href="#">Download CSV</a><p id="jobstatus"></p><progress id="progress" max="1" value="0"></progress><p id="stats"></p><div class="scroll"><table><thead><tr><th>#</th><th>Profile</th><th>Status</th><th>Attempts</th><th>Seconds</th><th>Detail</th></tr></thead><tbody id="tasks"></tbody></table></div><h2 style="margin-top:15px">Live logs</h2><pre id="logs"></pre><details><summary>Proxy check and profile creation logs</summary><pre id="system_logs"></pre></details></section><div id="notice" role="status">Ready.</div></main>
<script>
const token='__TOKEN__',$=id=>document.getElementById(id);let busy=false,initialized=false,total=0,selected='';
async function api(path,data){const r=await fetch(path,{method:data===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},...(data===undefined?{}:{body:JSON.stringify(data)})});if(r.status===401)throw Error('Authentication required; reload.');const j=await r.json();if(!r.ok)throw Error(j.error||'Request failed');return j;}
function rows(el,list){const body=$(el);body.replaceChildren();for(const row of list){const tr=document.createElement('tr');for(const value of row){const td=document.createElement('td');td.textContent=value??'—';tr.append(td)}body.append(tr)}}
function count(){return $('count_mode').value==='all'?total:$('count_mode').value==='half'?Math.ceil(total/2):Number($('count').value)||0}
function auto(){const n=count(),a=Math.round(n*.6);$('android').value=a;$('desktop').value=n-a;allocation()}
function allocation(){$('allocation').textContent=`Selected ${count()} of ${total}; allocated ${Number($('android').value)+Number($('desktop').value)}`}
async function refresh(){try{const s=await api('/state?job='+encodeURIComponent(selected));if(!initialized){$('query').value=s.default_query;initialized=true;total=s.total;auto()}else if(total!==s.total){total=s.total;auto()}for(const k of ['total','duplicates','profile_count'])$(k).textContent=s[k];$('active').textContent=s.active||'Idle';$('error').textContent=s.error;$('counts').textContent=Object.entries(s.counts).map(([k,v])=>`${k.toUpperCase()}: ${v}`).join(' · ');$('monitor').textContent=s.monitor.cpu===undefined?'Server monitoring unavailable. Install psutil.':`CPU ${s.monitor.cpu}% · RAM ${s.monitor.ram}% · Disk ${s.monitor.disk}% · Uptime ${Math.floor(s.monitor.uptime/3600)}h`;rows('proxies',s.proxies.map(p=>[p.proxy,p.count,p.status||'Not checked',p.ms===undefined?'—':p.ms+' ms']));$('keywords').replaceChildren(...s.keywords.map(k=>{const o=document.createElement('option');o.value=k.keyword;return o}));const jobs=$('job');jobs.replaceChildren(...s.jobs.map(j=>{const o=document.createElement('option');o.value=j.id;o.textContent=`${new Date(j.created*1000).toLocaleString()} · ${j.keyword} · ${j.status}`;return o}));selected=s.selected;jobs.value=selected;const j=s.jobs.find(x=>x.id===selected);$('jobstatus').textContent=j?`${j.keyword} · ${j.status}`:'No jobs yet';const st=s.stats,n=s.tasks.length,finished=(st.completed||0)+(st.failed||0)+(st.blocked||0);$('progress').max=n||1;$('progress').value=finished;$('stats').textContent=`${finished}/${n} processed · ${st.completed||0} completed · ${st.failed||0} failed · ${st.blocked||0} blocked · ${st.pending||0} pending · ${st.running||0} running · ETA ${s.eta===null?'—':Math.ceil(s.eta/60)+' min (active time estimate)'}`;rows('tasks',s.tasks.map(t=>[t.seq,t.profile,t.status,t.attempts,Math.round(t.seconds),t.detail]));$('report').href='/report?job='+encodeURIComponent(selected);const l=$('logs'),bottom=l.scrollHeight-l.scrollTop-l.clientHeight<40;l.textContent=s.logs.join('\n');$('system_logs').textContent=s.system_logs.join('\n');if(bottom)l.scrollTop=l.scrollHeight;document.querySelectorAll('.idle').forEach(x=>x.disabled=!!s.active||busy);$('resume').disabled=!!s.active||busy;$('retry').disabled=!!s.active||!st.failed||busy;$('stop').disabled=!s.active||busy;$('pause').disabled=s.active!=='run'||s.pause||busy;$('unpause').disabled=s.active!=='run'||!s.pause||busy;allocation()}catch(e){$('notice').textContent=e.message}}
async function act(path,data,after){if(busy)return;busy=true;try{const r=await api(path,data);$('notice').textContent=r.message;if(r.job)selected=r.job;if(after)after()}catch(e){$('notice').textContent=e.message;alert(e.message)}finally{busy=false;await refresh()}}
function settings(){return {scheme:$('scheme').value,mode:$('mode').value}}function confirmSave(){return $('mode').value!=='replace'||confirm('Replace saved proxy list? Existing profiles are unchanged.')} $('upload').onclick=async()=>{const f=$('file').files[0];if(!f)return alert('Select TXT file');if(f.size>2000000)return alert('File too large');if(confirmSave())act('/save',{...settings(),kind:'bulk',text:await f.text()},()=>{$('file').value=''})};$('paste').onclick=()=>{if(confirmSave())act('/save',{...settings(),kind:'bulk',text:$('bulk').value},()=>{$('bulk').value=''})};$('manual').onclick=()=>{if(confirmSave())act('/save',{...settings(),kind:'manual',host:$('host').value,port:$('port').value,username:$('username').value,password:$('password').value},()=>{$('password').value=''})};$('reset').onclick=()=>{if(confirm('Clear proxies.txt only?'))act('/reset',{})};$('dedupe').onclick=()=>{if(confirm('Remove exact duplicate entries? Existing profiles are unchanged.'))act('/dedupe',{})};$('check').onclick=()=>act('/check',{});$('count_mode').onchange=auto;$('count').oninput=auto;$('auto').onclick=auto;$('android').oninput=allocation;$('desktop').oninput=allocation;$('create').onclick=()=>act('/create',{count_mode:$('count_mode').value,count:$('count').value,android:$('android').value,desktop:$('desktop').value,prefix:$('prefix').value});$('fresh').onclick=()=>{if(confirm('Create a new independent job from the first selected profile?'))act('/fresh',{query:$('query').value,run_prefix:$('run_prefix').value,show:$('show').checked})};$('job').onchange=()=>{selected=$('job').value;refresh()};$('resume').onclick=()=>selected?act('/resume',{job:selected}):act('/fresh',{query:$('query').value,run_prefix:$('run_prefix').value,show:$('show').checked});$('retry').onclick=()=>act('/retry',{job:selected});$('pause').onclick=()=>act('/pause',{});$('unpause').onclick=()=>act('/continue',{});$('stop').onclick=()=>act('/stop',{});refresh();setInterval(refresh,1500);
</script></body></html>'''

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def respond(self,code,data,kind='application/json; charset=utf-8',extra=None):
        raw=(json.dumps(data) if kind.startswith('application/json') else data).encode('utf-8')
        self.send_response(code); self.send_header('Content-Type',kind); self.send_header('Content-Length',str(len(raw))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Referrer-Policy','no-referrer')
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(raw)
    def auth(self):
        if self.headers.get('Host') not in (f'localhost:{PORT}',f'127.0.0.1:{PORT}'):
            self.respond(403,{'error':'Use localhost or SSH tunnel.'});return False
        try:
            header=self.headers.get('Authorization',''); scheme,encoded=header.split(' ',1)
            value=base64.b64decode(encoded,validate=True).decode('utf-8')
            expected=':'.join(AUTH)
            if scheme.lower()=='basic' and hmac.compare_digest(value.encode(),expected.encode()): return True
        except (ValueError,UnicodeError): pass
        self.respond(401,{'error':'Login required.'},extra={'WWW-Authenticate':'Basic realm="Local QA Dashboard", charset="UTF-8"'});return False
    def token(self): return hmac.compare_digest(self.headers.get('X-Local-Token',''),TOKEN)
    def do_GET(self):
        if not self.auth(): return
        from urllib.parse import parse_qs
        p=urlsplit(self.path); job=parse_qs(p.query).get('job',[''])[0]
        if p.path=='/': return self.respond(200,HTML.replace('__TOKEN__',TOKEN),'text/html; charset=utf-8')
        if p.path=='/state' and self.token(): return self.respond(200,state(job))
        if p.path=='/report':
            if not re.fullmatch(r'[a-f0-9]{16}',job) or not sql('SELECT id FROM jobs WHERE id=?',(job,),True): return self.respond(404,{'error':'Job not found.'})
            rows=sql('SELECT seq,profile,status,attempts,seconds,detail FROM tasks WHERE job=? ORDER BY seq',(job,),True); buf=io.StringIO(); w=csv.writer(buf); w.writerow(['seq','profile','status','attempts','seconds','detail'])
            def cell(v): return "'"+v if isinstance(v,str) and v.startswith(('=','+','-','@','\t','\r')) else v
            for row in rows: w.writerow([cell(v) for v in row.values()])
            return self.respond(200,buf.getvalue(),'text/csv; charset=utf-8',{'Content-Disposition':f'attachment; filename="job-{job}.csv"'})
        self.respond(404,{'error':'Not found.'})
    def do_POST(self):
        if not self.auth(): return
        if not self.token(): return self.respond(403,{'error':'Invalid request token.'})
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=5_000_000: raise ValueError('Invalid request size.')
            data=json.loads(self.rfile.read(size))
            if not isinstance(data,dict): raise ValueError('Invalid request.')
            with LOCK:
                route=self.path; job=None
                if route not in ('/pause','/continue','/stop') and busy(): raise ValueError('Another operation is running.')
                if route=='/save': msg=save(data)
                elif route=='/reset': atomic_write(PROXIES,[]);msg='Proxies cleared; profiles and job history retained.'
                elif route=='/dedupe': p=current();atomic_write(PROXIES,list(dict.fromkeys(p)));msg=f'Removed {len(p)-len(set(p))} duplicate entries.'
                elif route=='/check':
                    if not current(): raise ValueError('Save proxies first.')
                    start_thread('check','system',checker);msg='Connectivity check started.'
                elif route=='/create': msg=create(data)
                elif route=='/fresh': job=make_job(data);msg=resume(job)
                elif route in ('/resume','/retry'): job=data.get('job','');msg=resume(job,route=='/retry')
                elif route=='/pause':
                    if ACTIVE['kind']!='run': raise ValueError('No active execution job.')
                    ACTIVE['pause']=True;msg='Pause requested. Current profile will finish.'
                elif route=='/continue':
                    if ACTIVE['kind']!='run': raise ValueError('No active execution job.')
                    ACTIVE['pause']=False;msg='Continue requested.'
                elif route=='/stop':
                    if not busy(): raise ValueError('No active operation.')
                    ACTIVE['stop']=True;ACTIVE['pause']=False
                    if ACTIVE['process'] and ACTIVE['process'].poll() is None: ACTIVE['process'].send_signal(signal.SIGINT)
                    msg='Stop requested; waiting for cleanup.'
                else: return self.respond(404,{'error':'Not found.'})
            self.respond(200,{'message':msg,**({'job':job} if job else {})})
        except (ValueError,TypeError,KeyError,OSError,sqlite3.Error) as e: self.respond(400,{'error':str(e) if isinstance(e,ValueError) else 'Operation failed; check local files.'})

if __name__=='__main__':
    os.umask(0o077)
    user=os.environ.get('DASHBOARD_USER','admin');password=os.environ.get('DASHBOARD_PASSWORD') or getpass.getpass('Dashboard password (minimum 12 characters): ')
    if len(password)<12 or ':' in user: raise SystemExit('Use a password of at least 12 characters and a username without colon.')
    AUTH=(user,password); init()
    server=ThreadingHTTPServer(('127.0.0.1',PORT),Handler)
    print(f'Dashboard: http://127.0.0.1:{PORT} · username: {user}',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt:
        with LOCK:
            ACTIVE['stop']=True;ACTIVE['pause']=False
            if ACTIVE['process'] and ACTIVE['process'].poll() is None: ACTIVE['process'].send_signal(signal.SIGINT)
        for _ in range(100):
            if not busy(): break
            time.sleep(.1)
    finally: server.server_close()
