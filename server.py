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
manual_mode = None
manual_until = 0.0
manual_started = False
vision_lock = threading.Lock()
TARGET = 40.0
HEATER_ON_BELOW = 40.0
FAN_ON = 40.0
FAN_OFF = 38.0
FAULT = 48.0
MAX_DIFFERENCE = 5.0  # provisional independent veto
SENSOR_CALIBRATION_OFFSET = 0.0  # Raw reference; verify against an independent thermometer before use.
RESPONSE_STEP = 0.5
UNIT = '°C'

def calibrated_reference(raw):
    if type(raw) not in (int, float) or not math.isfinite(raw) or not -55 <= raw <= 125:
        return None
    return round(raw + SENSOR_CALIBRATION_OFFSET, 4)

def thermal_decision(t, previous='idle'):
    if t is None or not 0 <= t <= 100:
        return 'fault'
    if t >= FAULT or previous == 'fault':
        return 'fault'
    if t >= FAN_ON or (previous == 'fan' and t > FAN_OFF):
        return 'fan'
    if t < HEATER_ON_BELOW or (previous == 'heater' and t < TARGET):
        return 'heater'
    return 'idle'

vision_previous = 'idle'
vision_stamp = 0.0
vision_value = None
vision_epoch = 0
VISION_TTL = 7.0

def demand_details(t, fault=False):
    # Same independent safety checks as V17. Network/camera interruptions
    # are reported separately from local hardware/sensor faults.
    remain = VISION_TTL - (time.monotonic()-vision_stamp)
    if fault: return 'fault', 0, 'local_fault_latched'
    if t is None or not 0 <= t < FAULT: return 'fault', 0, 'reference_invalid_or_hot'
    if vision_value is None or remain <= 0: return 'unknown', 0, 'camera_missing_or_stale'
    if vision_value >= FAULT: return 'fault', 0, 'camera_overtemperature'
    calibrated = calibrated_reference(t)
    # Retain raw validity checks above; corrected reference must also be safe.
    if calibrated is None or not 0 <= calibrated < FAULT:
        return 'fault', 0, 'calibrated_reference_invalid_or_hot'
    if abs(vision_value-calibrated)>MAX_DIFFERENCE:
        return 'fault', 0, 'camera_reference_mismatch'
    # Neither correction nor comparison may postpone the original cutoff.
    if vision_previous == 'heater' and max(t, calibrated) >= TARGET:
        return 'idle', max(0,int(remain*1000)), 'reference_heat_cutoff'
    if vision_previous not in ('heater','fan','idle'): return 'fault', 0, 'camera_invalid_demand'
    return vision_previous, max(0,int(remain*1000)), 'fresh_camera'


def camera_demand(t, fault=False):
    demand, remain, _ = demand_details(t, fault)
    return demand, remain


def authorized(header, token):
    return bool(len(token)>=24 and hmac.compare_digest(header.encode(), ('Bearer '+token).encode()))

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, mime='application/json', mode=None, demand=None, lease_ms=0, reason=None):
        if mime == 'application/json': body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if mode: self.send_header('X-Thermal-Mode',mode)
        if demand is not None:
            self.send_header('X-Thermal-Demand',demand)
            self.send_header('X-Thermal-Lease-Ms',str(lease_ms))
            if reason: self.send_header('X-Thermal-Reason',reason)
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/health': return self.reply(200, {'ok':True,'configured':len(DEVICE_TOKEN)>=24 and len(DASHBOARD_TOKEN)>=24 and DEVICE_TOKEN!=DASHBOARD_TOKEN,'version':24,'sensor_calibration_offset':SENSOR_CALIBRATION_OFFSET})
        if path == '/api/status':
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock: sample = None if latest is None else dict(latest)
            if sample is None or time.time()-sample['timestamp']>20:
                return self.reply(200,{'connected':False,'temperature':None,'fan':None,'heater':None,'hardware_enabled':False,'heater_test':False})
            sample['connected']=True
            return self.reply(200,sample)
        assets={'/':('index.html','text/html; charset=utf-8'),'/styles.css':('styles.css','text/css; charset=utf-8'),'/camera.js':('camera.js','text/javascript; charset=utf-8'),'/dashboard.js':('dashboard.js','text/javascript; charset=utf-8'),'/vision.js':('vision.js','text/javascript; charset=utf-8'),'/analytics.js':('analytics.js','text/javascript; charset=utf-8'),'/analytics.css':('analytics.css','text/css; charset=utf-8')}
        if path in assets:
            name,mime=assets[path]; return self.reply(200,(PUBLIC/name).read_bytes(),mime)
        return self.reply(404,{'error':'Not found'})
    def vision(self):
        global vision_previous, vision_stamp, vision_value
        if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN):
            return self.reply(401, {'error':'Unauthorized'})
        received=time.monotonic()
        with lock: epoch=vision_epoch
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
            gauge=result.get('temperature')
            with lock:
                s=None if latest is None or time.time()-latest['timestamp']>20 else dict(latest)
                now=time.monotonic()
                if epoch != vision_epoch:
                    return self.reply(409, {'error':'Vision session stopped'})
                if type(gauge) not in (int,float) or not math.isfinite(gauge) or not 0<=gauge<=100 or now-received>=VISION_TTL:
                    vision_value=None; vision_stamp=0; vision_previous='idle'
                else:
                    if now-vision_stamp>VISION_TTL or vision_previous=='fault': vision_previous='idle'
                    vision_previous=thermal_decision(gauge,vision_previous)
                    vision_value=gauge; vision_stamp=received
                    result['decision']={'heater':'Heating requested (hardware interlocks apply)','fan':'Cooling requested','idle':'Hold / idle','fault':'FAULT - stop test'}[vision_previous]
                    if s and s['temperature'] is not None:
                        result['difference']=round(abs(gauge-s['temperature']),2)
                        result['reference_raw']=s['temperature']
                        result['reference_calibrated']=calibrated_reference(s['temperature'])
                        result['calibrated_difference']=round(abs(gauge-result['reference_calibrated']),2) if result['reference_calibrated'] is not None else None
                        result['calibration_offset']=SENSOR_CALIBRATION_OFFSET
                        demand,_,reason=demand_details(s['temperature'],s.get('fault_latched',False))
                        result['control_reason']=reason
                        if demand=='fault': result['decision']='Outputs OFF: '+reason.replace('_',' ')
                        elif vision_previous=='heater' and demand=='idle': result['decision']='Heating inhibited: raw or calibrated DS18B20 cutoff at 40 C'
                    result['max_difference']=MAX_DIFFERENCE
                    result['sensor_available']=bool(s and s['temperature'] is not None)
            return self.reply(200,result)
        except ValueError: return self.reply(400,{'error':'Invalid JPEG frame'})
        except Exception as e:
            print('Vision error:',type(e).__name__,str(e),flush=True)
            return self.reply(503,{'error':'Model unavailable; check Railway logs'})
        finally: vision_lock.release()
    def do_POST(self):
        global latest,pending,vision_epoch,vision_value,vision_stamp,vision_previous,manual_mode,manual_until,manual_started
        path=urlsplit(self.path).path
        if path == '/api/vision': return self.vision()
        if path == '/api/vision/stop':
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock:
                vision_epoch+=1; vision_value=None; vision_stamp=0; vision_previous='idle'
                manual_mode=None; manual_until=0; manual_started=False
                pending=('off',time.monotonic()+10)
            return self.reply(200,{'ok':True})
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
            if mode not in ('off','auto','heater','fan'): return self.reply(400,{'error':'Unknown mode'})
            with lock:
                if mode != 'off':
                    if latest is None or time.time()-latest['timestamp']>10 or latest['hardware_enabled'] is not True:
                        return self.reply(409,{'error':'Pico not ready'})
                    demand,remain,reason=demand_details(latest['temperature'],latest.get('fault_latched',False))
                    if demand not in ('heater','fan','idle') or remain<1500:
                        return self.reply(409,{'error':'Blocked: '+reason+'; fresh matching readings required'})
                    if mode=='heater' and (demand!='heater' or not latest['heater_enabled']):
                        return self.reply(409,{'error':'Heater blocked: safe heating demand and hardware permission required'})
                manual_mode=mode if mode in ('heater','fan') else None
                manual_until=time.monotonic()+15 if manual_mode else 0
                manual_started=False
                pending=(mode,time.monotonic()+10)
            return self.reply(200,{'ok':True,'queued':mode})
        try:
            t=p['temperature']; enabled=p['hardware_enabled']
            if t is not None and (type(t) not in (int,float) or not math.isfinite(t) or not -55<=t<=125): raise ValueError()
            if type(enabled) is not bool: raise ValueError()
            fan=p.get('fan') if enabled else None; heater=p.get('heater') if enabled else None
            test=p.get('heater_test') is True and enabled
            heater_enabled=p.get('heater_enabled') is True and enabled
            paused=p.get('paused') is not False
            requested=p.get('requested','unknown')
            if requested not in ('heater','fan','idle','fault','unknown'): raise ValueError()
            fault=p.get('fault_latched') is True
            boot_id=p.get('boot_id')
            if not isinstance(boot_id,str) or not 1<=len(boot_id)<=32 or not all(c in '0123456789abcdef' for c in boot_id): boot_id=None
            uptime=p.get('uptime_ms')
            if type(uptime) is not int or not 0<=uptime<=536870911: uptime=None
            boot_timing={}
            for k in ('heater_first_on_ms','heater_first_off_ms','fan_first_on_ms','fan_first_off_ms'):
                v=p.get(k)
                boot_timing[k]=v if boot_id and uptime is not None and type(v) is int and 0<=v<=uptime else None
            response=p.get('response_seconds')
            if response is not None and (type(response) not in (int,float) or not math.isfinite(response) or response<0): raise ValueError()
            if enabled and (type(fan) is not bool or type(heater) is not bool or (fan and heater) or (heater and not heater_enabled)): raise ValueError()
        except (ValueError,TypeError,KeyError): return self.reply(400,{'error':'Invalid telemetry'})
        with lock:
            latest={'temperature':t,'fan':fan,'heater':heater,'hardware_enabled':enabled,'heater_test':test,'heater_enabled':heater_enabled,'paused':paused,'requested':requested,'fault_latched':fault,'response_seconds':response,'boot_id':boot_id,'uptime_ms':uptime,**boot_timing,'timestamp':time.time()}
            demand,lease_ms,reason=demand_details(t,fault)
            mode='none'
            if manual_mode:
                remaining=int((manual_until-time.monotonic())*1000)
                if (remaining<1500 or not enabled or fault or demand not in ('heater','fan','idle')
                    or lease_ms<1500 or (manual_started and paused)
                    or (manual_mode=='heater' and (demand!='heater' or not heater_enabled))):
                    # Latch the manual stop until an explicit new command; never fall through to auto.
                    manual_mode='stopped'; pending=None
                    mode='off'; demand='unknown'; lease_ms=0; reason='manual_stopped'
                elif manual_mode=='stopped':
                    mode='off'; demand='unknown'; lease_ms=0; reason='manual_stopped'
                else:
                    demand=manual_mode; lease_ms=min(lease_ms,remaining); reason='manual_'+manual_mode
                    if pending:
                        wanted,expiry=pending; pending=None
                        if not manual_started and wanted==manual_mode and time.monotonic()<=expiry:
                            mode='auto'; manual_started=True
                        else:
                            manual_mode='stopped'; mode='off'; demand='unknown'; lease_ms=0; reason='manual_stopped'
                    elif not manual_started:
                        manual_mode='stopped'; mode='off'; demand='unknown'; lease_ms=0; reason='manual_stopped'
            elif pending:
                wanted,expiry=pending; pending=None
                if time.monotonic()<=expiry and (wanted=='off' or (wanted=='auto' and enabled and not fault and demand in ('heater','fan','idle') and lease_ms>=1500)):
                    mode=wanted
        return self.reply(200,{'ok':True},mode=mode,demand=demand,lease_ms=lease_ms,reason=reason)

if __name__=='__main__':
    if len(DEVICE_TOKEN)<24 or len(DASHBOARD_TOKEN)<24 or DEVICE_TOKEN==DASHBOARD_TOKEN: raise SystemExit('Configure distinct tokens (24+ characters)')
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8080'))),Handler).serve_forever()
