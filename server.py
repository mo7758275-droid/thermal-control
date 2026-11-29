import os, json, hmac, time, math, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
PUBLIC = Path(__file__).parent / 'public'
DEVICE_TOKEN = os.getenv('DEVICE_TOKEN', '')
DASHBOARD_TOKEN = os.getenv('DASHBOARD_TOKEN', '')
lock = threading.Lock()
latest = None
pending = None
vision_lock = threading.Lock() 

def authorized(header, token):
    return bool(len(token)>=24 and hmac.compare_digest(header.encode(), ('Bearer '+token).encode()))

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, mime='application/json', mode=None):
        if mime == 'application/json': body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if mode: self.send_header('X-Thermal-Mode',mode)
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/health': return self.reply(200, {'ok':True,'configured':len(DEVICE_TOKEN)>=24 and len(DASHBOARD_TOKEN)>=24 and DEVICE_TOKEN!=DASHBOARD_TOKEN,'version':3})
        if path == '/api/status':
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock: sample = None if latest is None else dict(latest)
            if sample is None or time.time()-sample['timestamp']>20:
                return self.reply(200,{'connected':False,'temperature':None,'fan':None,'heater':None,'hardware_enabled':False,'heater_test':False})
            sample['connected']=True
            return self.reply(200,sample)
        assets={'/':('index.html','text/html; charset=utf-8'),'/styles.css':('styles.css','text/css; charset=utf-8'),'/camera.js':('camera.js','text/javascript; charset=utf-8'),'/dashboard.js':('dashboard.js','text/javascript; charset=utf-8'),'/vision.js':('vision.js','text/javascript; charset=utf-8')}
        if path in assets:
            name,mime=assets[path]; return self.reply(200,(PUBLIC/name).read_bytes(),mime)
        return self.reply(404,{'error':'Not found'})
    def vision(self):
        if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN):
            return self.reply(401, {'error':'Unauthorized'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=524288 or self.headers.get('Content-Type','').split(';')[0] != 'image/jpeg': raise ValueError()
            self.connection.settimeout(5)
            frame=self.rfile.read(n)
            if len(frame)!=n: raise ValueError()
        except (ValueError, OSError): return self.reply(400,{'error':'Invalid JPEG request'})
        if not vision_lock.acquire(blocking=False): return self.reply(429,{'error':'Model busy; retry'})
        try:
            from gauge_model import predict_jpeg
            result=predict_jpeg(frame)
            return self.reply(200,result)
        except ValueError: return self.reply(400,{'error':'Invalid JPEG frame'})
        except Exception as e:
            print('Vision error:',type(e).__name__,str(e),flush=True)
            return self.reply(503,{'error':'Model unavailable; check Railway logs'})
        finally: vision_lock.release()
    def do_POST(self):
        global latest,pending
        path=urlsplit(self.path).path
        if path == '/api/vision': return self.vision()
        if path not in ('/api/telemetry','/api/command'): return self.reply(404,{'error':'Not found'})
        if not authorized(self.headers.get('Authorization',''),DEVICE_TOKEN if path=='/api/telemetry' else DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=2048: raise ValueError()
            self.connection.settimeout(5)
            p=json.loads(self.rfile.read(n))
            if not isinstance(p,dict): raise ValueError()
        except (ValueError,TypeError,OSError): return self.reply(400,{'error':'Invalid JSON'})
        if path=='/api/command':
            mode=p.get('mode')
            if mode not in ('off','fan','heater'): return self.reply(400,{'error':'Invalid mode'})
            with lock:
                if mode!='off' and (latest is None or time.time()-latest['timestamp']>20 or latest['hardware_enabled'] is not True or latest['temperature'] is None): return self.reply(409,{'error':'Pico not ready'})
                if mode=='heater' and (not latest['heater_test'] or not 0<=latest['temperature']<30): return self.reply(409,{'error':'Heater relay test unavailable or temperature cutoff'})
                pending=(mode,time.monotonic()+10)
            return self.reply(200,{'ok':True,'queued':mode})
        try:
            t=p['temperature']; enabled=p['hardware_enabled']
            if t is not None and (type(t) not in (int,float) or not math.isfinite(t) or not -55<=t<=125): raise ValueError()
            if type(enabled) is not bool: raise ValueError()
            fan=p.get('fan') if enabled else None; heater=p.get('heater') if enabled else None
            test=p.get('heater_test') is True and enabled
            if enabled and (type(fan) is not bool or type(heater) is not bool or (fan and heater) or (heater and not test)): raise ValueError()
        except (ValueError,TypeError,KeyError): return self.reply(400,{'error':'Invalid telemetry'})
        with lock:
            latest={'temperature':t,'fan':fan,'heater':heater,'hardware_enabled':enabled,'heater_test':test,'timestamp':time.time()}
            mode='none'
            if pending:
                wanted,expiry=pending; pending=None
                if time.monotonic()<=expiry and (wanted=='off' or (enabled and t is not None and (wanted=='fan' or (test and 0<=t<30)))): mode=wanted
        return self.reply(200,{'ok':True},mode=mode)

if __name__=='__main__':
    if len(DEVICE_TOKEN)<24 or len(DASHBOARD_TOKEN)<24 or DEVICE_TOKEN==DASHBOARD_TOKEN: raise SystemExit('Configure distinct tokens (24+ characters)')
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8080'))),Handler).serve_forever()
