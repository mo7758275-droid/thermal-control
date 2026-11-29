"""Railway telemetry backend, no third-party dependencies. Read-only hardware pilot."""
import os, json, hmac, time, math, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PUBLIC = Path(__file__).parent / 'public'
DEVICE_TOKEN = os.getenv('DEVICE_TOKEN', '')
DASHBOARD_TOKEN = os.getenv('DASHBOARD_TOKEN', '')
lock = threading.Lock()
latest = None

def authorized(header, token):
    return bool(token and len(token) >= 24 and hmac.compare_digest(header.encode(), ('Bearer '+token).encode()))

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, mime='application/json'):
        if mime == 'application/json': body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/health': return self.reply(200, {'ok': True, 'configured': len(DEVICE_TOKEN)>=24 and len(DASHBOARD_TOKEN)>=24 and DEVICE_TOKEN!=DASHBOARD_TOKEN})
        if path == '/api/status':
            if not authorized(self.headers.get('Authorization',''), DASHBOARD_TOKEN): return self.reply(401, {'error':'Unauthorized'})
            with lock: sample = None if latest is None else dict(latest)
            if sample is None or time.time()-sample['timestamp']>30:
                return self.reply(200, {'connected':False,'temperature':None,'fan':None,'heater':None,'hardware_enabled':False})
            sample['connected'] = sample['temperature'] is not None
            return self.reply(200, sample)
        assets={'/':('index.html','text/html; charset=utf-8'),'/styles.css':('styles.css','text/css; charset=utf-8'),'/camera.js':('camera.js','text/javascript; charset=utf-8'),'/dashboard.js':('dashboard.js','text/javascript; charset=utf-8')}
        if path in assets:
            name,mime=assets[path]; return self.reply(200,(PUBLIC/name).read_bytes(),mime)
        return self.reply(404, {'error':'Not found'})
    def do_POST(self):
        global latest
        if urlsplit(self.path).path != '/api/telemetry': return self.reply(403, {'error':'Relay commands disabled in pilot'})
        if not authorized(self.headers.get('Authorization',''), DEVICE_TOKEN): return self.reply(401, {'error':'Unauthorized'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=2048: raise ValueError()
            self.connection.settimeout(5)
            payload=json.loads(self.rfile.read(n)); t=payload['temperature']
            if t is not None and (type(t) not in (int,float) or not math.isfinite(t) or not -55<=t<=125): raise ValueError()
            if payload.get('hardware_enabled') is not False: raise ValueError()
        except (ValueError, TypeError, KeyError, OSError): return self.reply(400, {'error':'Invalid telemetry'})
        with lock: latest={'temperature':t,'fan':None,'heater':None,'hardware_enabled':False,'timestamp':time.time()}
        return self.reply(200, {'ok':True})

if __name__=='__main__':
    if len(DEVICE_TOKEN)<24 or len(DASHBOARD_TOKEN)<24 or DEVICE_TOKEN==DASHBOARD_TOKEN:
        raise SystemExit('Configure distinct DEVICE_TOKEN and DASHBOARD_TOKEN (24+ characters)')
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8080'))),Handler).serve_forever()
