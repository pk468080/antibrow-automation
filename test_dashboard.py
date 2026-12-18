"""Offline integration tests with stub scripts; no real browser or network requests."""
import base64, importlib.util, json, os, shutil, tempfile, threading, time, unittest, urllib.request, urllib.error
from pathlib import Path

SOURCE=Path(__file__).resolve().parent
class DashboardTests(unittest.TestCase):
    def test_offline_workflow(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for file in ('dashboard.py','dashboard_runner.py'): shutil.copy(SOURCE/file,root/file)
            (root/'recording.py').write_text('SEARCH_QUERY_DEFAULT = "qa"\n')
            (root/'create_profiles.py').write_text('''import argparse,json
from pathlib import Path
p=argparse.ArgumentParser(); p.add_argument('--proxies'); p.add_argument('--android',type=int); p.add_argument('--desktop',type=int); p.add_argument('--prefix'); a=p.parse_args()
proxies=Path(a.proxies).read_text().splitlines(); out=Path('profiles.json'); old=json.loads(out.read_text()) if out.exists() else []
for i,proxy in enumerate(proxies): old.append({'name':a.prefix+str(i+1),'proxy':proxy,'device_type':'android' if i<a.android else 'desktop'})
out.write_text(json.dumps(old)); print('created')
''')
            (root/'open_profiles.py').write_text('''import argparse,json,time
from pathlib import Path
PROGRESS=Path('progress.json')
def main():
 p=argparse.ArgumentParser();p.add_argument('--profile');p.add_argument('--query');p.add_argument('--show',action='store_true');a=p.parse_args()
 time.sleep(.35)
 if a.query=='blocked': print('CAPTCHA / unusual-traffic');return
 if a.query=='failure' and not Path('allow_success').exists(): print('early return');return
 print('Task finished.');print('Task completed.');PROGRESS.write_text(json.dumps([a.profile]))
''')
            spec=importlib.util.spec_from_file_location('dashboard_test',root/'dashboard.py');d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
            d.init(); d.AUTH=('admin','example-strong-password');server=d.ThreadingHTTPServer(('127.0.0.1',0),d.Handler);d.PORT=server.server_port
            threading.Thread(target=server.serve_forever,daemon=True).start()
            base=f'http://127.0.0.1:{d.PORT}'; auth='Basic '+base64.b64encode(b'admin:example-strong-password').decode()
            def req(path,data=None,token=True):
                headers={'Authorization':auth,'Content-Type':'application/json'}
                if token: headers['X-Local-Token']=d.TOKEN
                r=urllib.request.urlopen(urllib.request.Request(base+path,headers=headers,data=None if data is None else json.dumps(data).encode()),timeout=5)
                return json.loads(r.read()) if 'application/json' in r.headers['Content-Type'] else r.read()
            def wait(pred,timeout=12):
                end=time.monotonic()+timeout
                while time.monotonic()<end:
                    if pred(): return
                    time.sleep(.05)
                self.fail('Timed out')
            try:
                with self.assertRaises(urllib.error.HTTPError) as e: urllib.request.urlopen(base+'/')
                self.assertEqual(e.exception.code,401)
                with self.assertRaises(urllib.error.HTTPError) as e: req('/reset',{},token=False)
                self.assertEqual(e.exception.code,403)
                req('/save',{'scheme':'socks5','mode':'replace','kind':'bulk','text':'host.test:1080:user:pass\nhost.test:1080:user:pass\nother.test:1080:user:pass'})
                self.assertEqual(req('/state')['duplicates'],1)
                req('/dedupe',{});self.assertEqual(req('/state')['total'],2)
                self.assertTrue((root/'proxies.txt').read_text().startswith('socks5://user:pass@'))
                req('/create',{'count_mode':'all','android':1,'desktop':1,'prefix':'test-'})
                wait(lambda:not d.busy());self.assertEqual(len(d.profiles()),2)
                j=req('/fresh',{'query':'qa'})['job'];wait(lambda:d.ACTIVE['process'] is not None)
                req('/pause',{});wait(lambda:d.sql('SELECT status FROM jobs WHERE id=?',(j,),True)[0]['status']=='paused')
                req('/continue',{});wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j)['stats']['completed'],2)
                self.assertFalse((root/'progress.json').exists());self.assertTrue((root/'dashboard_data'/(j+'.json')).exists())
                self.assertIn(b'test-1',req('/report?job='+j))
                j2=req('/fresh',{'query':'failure'})['job'];wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j2)['stats']['failed'],2)
                (root/'allow_success').touch();req('/retry',{'job':j2});wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j2)['stats']['completed'],2)
                j3=req('/fresh',{'query':'blocked'})['job'];wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j3)['stats']['blocked'],1)
                with self.assertRaises(urllib.error.HTTPError): req('/retry',{'job':j3})
                j4=req('/fresh',{'query':'qa'})['job'];wait(lambda:d.ACTIVE['process'] is not None);req('/stop',{});wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j4)['stats']['pending'],2)
                req('/resume',{'job':j4});wait(lambda:not d.busy());self.assertEqual(req('/state?job='+j4)['stats']['completed'],2)
                self.assertGreaterEqual(len(req('/state')['keywords']),3)
                d.init();self.assertEqual(req('/state?job='+j)['stats']['completed'],2)
                print('Offline HTTP, auth, CSRF, proxy import/dedup, profile creation, pause, resume, stop, retry, blocked status, CSV and persistence passed.')
            finally:server.shutdown();server.server_close()
if __name__=='__main__':unittest.main()
