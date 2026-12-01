import os, json, hmac, time, math, threading, socket
from collections import Counter
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
PUBLIC = Path(__file__).parent / 'public'
DEVICE_TOKEN = os.getenv('DEVICE_TOKEN', '')
DASHBOARD_TOKEN = os.getenv('DASHBOARD_TOKEN', '')
lock = threading.Lock()
latest = None
pending = None
armed_boot = None
control_epoch = 0
last_telemetry_mono = None
SERVER_VERSION = 35
STARTED = time.monotonic()
STATUS_TTL = 8.0
PENDING_TTL = 10.0
MIN_GRANT_MS = 1500  # V29 independently requires 4200 ms after local safety check.
COUNTERS = Counter()
last_control_reason = 'startup'
last_inference_ms = None
last_model_error = None
# A deliberate start arms only the current Pico boot. OFF is persistent.
# Recover a paused fan within a continuously fresh session; never auto-restart heat.
SESSION_TELEMETRY_MAX_GAP = 8.0
vision_lock = threading.Lock()
TARGET = 40.0
HEATER_ON_BELOW = 40.0
FAN_ON = 40.0
FAN_OFF = 40.0
FAULT = 48.0
MAX_DIFFERENCE = 5.0  # diagnostic reference only; not a control threshold
RESPONSE_STEP = 0.5
UNIT = '°C'

def thermal_decision(t, previous='idle'):
    if t is None or not 0 <= t <= 100:
        return 'fault'
    if t >= FAULT or previous == 'fault':
        return 'fault'
    if t > FAN_ON:
        return 'fan'
    if t < HEATER_ON_BELOW:
        return 'heater'
    return 'idle'

vision_previous = 'idle'
vision_stamp = 0.0
vision_value = None
vision_epoch = 0
VISION_TTL = 7.0

def demand_details(t, fault=False, heater_enabled=True):
    # Same independent safety checks as V17. Network/camera interruptions
    # are reported separately from local hardware/sensor faults.
    remain = VISION_TTL - (time.monotonic()-vision_stamp)
    if fault: return 'fault', 0, 'local_fault_latched'
    if t is None or not 0 <= t < FAULT: return 'fault', 0, 'reference_invalid_or_hot'
    if vision_value is None or remain <= 0: return 'unknown', 0, 'camera_missing_or_stale'
    if vision_value >= FAULT: return 'fault', 0, 'camera_overtemperature'
    if vision_previous == 'heater' and not heater_enabled: return 'idle', max(0,int(remain*1000)), 'heater_permission_disabled'
    if vision_previous == 'heater' and t >= TARGET: return 'idle', max(0,int(remain*1000)), 'reference_heat_cutoff'
    if vision_previous not in ('heater','fan','idle'): return 'fault', 0, 'camera_invalid_demand'
    return vision_previous, max(0,int(remain*1000)), 'fresh_camera'


def disarm_locked(reason, invalidate_vision=False):
    """Caller holds lock. Revocation cannot re-arm heat or clear local faults."""
    global armed_boot, pending, control_epoch, last_control_reason
    global vision_epoch, vision_value, vision_stamp, vision_previous
    if armed_boot is not None or pending is not None or invalidate_vision:
        control_epoch += 1
        COUNTERS['revocations'] += 1
    armed_boot = None
    pending = None
    last_control_reason = reason
    if invalidate_vision:
        vision_epoch += 1
        vision_value = None
        vision_stamp = 0.0
        vision_previous = 'idle'


def expire_locked(now):
    global pending, control_epoch, last_control_reason
    if armed_boot is not None or pending is not None:
        if last_telemetry_mono is None or now-last_telemetry_mono > SESSION_TELEMETRY_MAX_GAP:
            disarm_locked('telemetry_stale')
        elif vision_value is None or now-vision_stamp >= VISION_TTL:
            disarm_locked('camera_missing_or_stale')
    if pending is not None and now > pending[1]:
        pending = None
        control_epoch += 1
        last_control_reason = 'start_request_expired'
        COUNTERS['start_expired'] += 1


def diagnostics_locked(now):
    expire_locked(now)
    tele_age = None if last_telemetry_mono is None else max(0, now-last_telemetry_mono)
    camera_age = None if vision_value is None else max(0, now-vision_stamp)
    connected = tele_age is not None and tele_age <= STATUS_TTL
    fresh = camera_age is not None and camera_age < VISION_TTL
    return {'version':SERVER_VERSION,'uptime_s':round(now-STARTED,2),
            'pico_connected':connected,'telemetry_age_s':None if tele_age is None else round(tele_age,3),
            'camera_fresh':fresh,'camera_age_s':None if camera_age is None else round(camera_age,3),
            'camera_temperature':vision_value if fresh else None,
            'camera_lease_ms':max(0,int((VISION_TTL-camera_age)*1000)) if fresh else 0,
            'session_armed':armed_boot is not None,'start_pending':pending is not None,
            'start_pending_ms':max(0,int((pending[1]-now)*1000)) if pending else 0,
            'last_control_reason':last_control_reason,'control_epoch':control_epoch,
            'model_busy':vision_lock.locked(),'last_inference_ms':last_inference_ms,
            'last_model_error':last_model_error,'counts':dict(COUNTERS),
            'boot_id':latest.get('boot_id') if connected and latest else None}


def camera_demand(t, fault=False):
    demand, remain, _ = demand_details(t, fault)
    return demand, remain


def authorized(header, token):
    return bool(len(token)>=24 and hmac.compare_digest(header.encode(), ('Bearer '+token).encode()))

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, fmt, *args):
        # Avoid logging tokens, request URLs, or untrusted exception text.
        return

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
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout): pass
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/health':
            return self.reply(200, {'ok':True,'configured':len(DEVICE_TOKEN)>=24 and len(DASHBOARD_TOKEN)>=24 and DEVICE_TOKEN!=DASHBOARD_TOKEN,'version':SERVER_VERSION,'session_control':True,'fan_on_comparison':'>','fan_off_comparison':'<=','target':TARGET,'fan_on':FAN_ON,'fan_off':FAN_OFF,'difference_monitor_only':True,'fault':FAULT,'vision_ttl_ms':int(VISION_TTL*1000),'telemetry_ttl_ms':int(STATUS_TTL*1000),'diagnostics':True,'uptime_s':round(time.monotonic()-STARTED,2)})
        if path in ('/api/status','/api/diagnostics'):
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock:
                diag=diagnostics_locked(time.monotonic())
                if path=='/api/diagnostics':
                    sample=diag
                elif not diag['pico_connected'] or latest is None:
                    sample={'connected':False,'temperature':None,'fan':None,'heater':None,'hardware_enabled':False,'heater_test':False,'session_armed':False}
                else:
                    sample=dict(latest,connected=True,session_armed=diag['session_armed'])
                if path=='/api/status':
                    sample.update({k:diag[k] for k in ('camera_fresh','camera_age_s','camera_lease_ms','telemetry_age_s','start_pending','start_pending_ms','last_control_reason','control_epoch')})
            return self.reply(200,sample)
        assets={'/':('index.html','text/html; charset=utf-8'),'/styles.css':('styles.css','text/css; charset=utf-8'),'/camera.js':('camera.js','text/javascript; charset=utf-8'),'/dashboard.js':('dashboard.js','text/javascript; charset=utf-8'),'/vision.js':('vision.js','text/javascript; charset=utf-8'),'/analytics.js':('analytics.js','text/javascript; charset=utf-8'),'/analytics.css':('analytics.css','text/css; charset=utf-8')}
        if path in assets:
            name,mime=assets[path]
            try: body=(PUBLIC/name).read_bytes()
            except OSError: return self.reply(503,{'error':'Deployment asset unavailable'})
            return self.reply(200,body,mime)
        return self.reply(404,{'error':'Not found'})
    def vision(self):
        global vision_previous, vision_stamp, vision_value, last_inference_ms, last_model_error
        if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN):
            return self.reply(401, {'error':'Unauthorized'})
        received=time.monotonic()
        with lock: epoch=vision_epoch
        def reject(code, message, reason):
            global last_model_error
            with lock:
                if epoch==vision_epoch:
                    disarm_locked(reason, invalidate_vision=True)
                    last_model_error=reason
                    COUNTERS['vision_errors']+=1
            return self.reply(code,{'error':message})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=524288 or self.headers.get('Content-Type','').split(';')[0].strip().lower() != 'image/jpeg': raise ValueError()
            self.connection.settimeout(5)
            frame=self.rfile.read(n)
            if len(frame)!=n: raise ValueError()
        except (ValueError, OSError): return reject(400,'Invalid JPEG request','invalid_jpeg_request')
        if not vision_lock.acquire(blocking=False):
            with lock: COUNTERS['vision_busy']+=1
            return self.reply(429,{'error':'Model busy; retry'})
        try:
            with lock:
                superseded=epoch!=vision_epoch
            if superseded: return self.reply(409,{'error':'Vision session stopped'})
            from gauge_model import predict_jpeg
            begin=time.monotonic()
            result=predict_jpeg(frame)
            inference_ms=round((time.monotonic()-begin)*1000,2)
            gauge=result.get('temperature')
            with lock:
                now=time.monotonic()
                superseded=epoch!=vision_epoch
                if not superseded:
                    expire_locked(now)
                    last_inference_ms=inference_ms
                    COUNTERS['vision_completed']+=1
                    s=None if latest is None or last_telemetry_mono is None or now-last_telemetry_mono>STATUS_TTL else dict(latest)
                    valid=type(gauge) in (int,float) and math.isfinite(gauge) and 0<=gauge<=100 and now-received<VISION_TTL
                    if not valid:
                        reason='camera_frame_expired' if now-received>=VISION_TTL else 'invalid_camera_reading'
                        disarm_locked(reason,invalidate_vision=True)
                        last_model_error=reason
                        result={'temperature':None,'decision':'Outputs OFF: '+reason.replace('_',' '),'models':[]}
                    else:
                        # Never extend freshness from the end of inference.
                        vision_previous=thermal_decision(gauge)
                        vision_value=gauge; vision_stamp=received
                        last_model_error=None
                        if vision_previous=='fault':
                            disarm_locked('camera_overtemperature')
                        result['decision']={'heater':'Heating requested (hardware interlocks apply)','fan':'Cooling requested','idle':'Hold / idle','fault':'FAULT - stop test'}[vision_previous]
                        if s and s['temperature'] is not None:
                            result['difference']=round(abs(gauge-s['temperature']),2)
                            demand,_,reason=demand_details(s['temperature'],s.get('fault_latched',False),s.get('heater_enabled',False))
                            result['control_reason']=reason
                            if demand=='fault': result['decision']='Outputs OFF: '+reason.replace('_',' ')
                            elif vision_previous=='heater' and demand=='idle': result['decision']='Heating inhibited: '+reason.replace('_',' ')
                        result['max_difference']=MAX_DIFFERENCE
                        result['difference_monitor_only']=True
                        result['sensor_available']=bool(s and s['temperature'] is not None)
                    result['control_epoch']=control_epoch
                    result['inference_ms']=inference_ms
                    result['camera_age_ms']=round((now-received)*1000)
                    result['lease_ms']=max(0,int((VISION_TTL-(now-received))*1000)) if valid else 0
            if superseded: return self.reply(409,{'error':'Vision session stopped'})
            return self.reply(200,result)
        except ValueError: return reject(400,'Invalid JPEG frame','invalid_jpeg_frame')
        except Exception as e:
            print('Vision error:',type(e).__name__,flush=True)
            return reject(503,'Model unavailable; check Railway logs','model_unavailable')
        finally: vision_lock.release()
    def do_POST(self):
        global latest,pending,vision_epoch,vision_value,vision_stamp,vision_previous,armed_boot,last_telemetry_mono,control_epoch,last_control_reason
        path=urlsplit(self.path).path
        if path == '/api/vision': return self.vision()
        if path == '/api/vision/stop':
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock:
                disarm_locked('vision_stopped',invalidate_vision=True)
            return self.reply(200,{'ok':True})
        if path not in ('/api/telemetry','/api/command'): return self.reply(404,{'error':'Not found'})
        if not authorized(self.headers.get('Authorization',''),DEVICE_TOKEN if path=='/api/telemetry' else DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=2048: raise ValueError()
            self.connection.settimeout(5)
            p=json.loads(self.rfile.read(n))
            if not isinstance(p,dict): raise ValueError()
        except (ValueError,TypeError,OSError):
            if path=='/api/telemetry':
                with lock:
                    disarm_locked('invalid_telemetry_json',invalidate_vision=True)
                    COUNTERS['telemetry_invalid']+=1
            return self.reply(400,{'error':'Invalid JSON'})
        if path=='/api/command':
            mode=p.get('mode')
            if mode not in ('off','auto'): return self.reply(400,{'error':'Use ON (automatic control) or OFF; no manual heating override'})
            error=None
            with lock:
                now=time.monotonic(); expire_locked(now)
                if mode=='off':
                    # Also invalidate any inference/automatic start already in flight.
                    disarm_locked('operator_off',invalidate_vision=True)
                    COUNTERS['off_requests']+=1
                elif 'control_epoch' in p and (type(p['control_epoch']) is not int or p['control_epoch']!=control_epoch):
                    error='Control session changed; explicit restart required'
                elif latest is None or last_telemetry_mono is None or now-last_telemetry_mono>STATUS_TTL or latest['hardware_enabled'] is not True or not latest.get('boot_id'):
                    error='Pico not ready'
                else:
                    demand,remain,reason=demand_details(latest['temperature'],latest.get('fault_latched',False),latest.get('heater_enabled',False))
                    if demand not in ('heater','fan','idle') or remain<=0:
                        error='ON blocked: '+reason+'; fresh camera and valid safety reference required'
                    else:
                        pending=('auto',now+PENDING_TTL,latest['boot_id'])
                        last_control_reason='start_pending'; COUNTERS['start_requests']+=1
                epoch=control_epoch
            if error: return self.reply(409,{'error':error})
            return self.reply(200,{'ok':True,'queued':mode,'control_epoch':epoch})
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
        except (ValueError,TypeError,KeyError):
            with lock:
                disarm_locked('invalid_telemetry',invalidate_vision=True)
                COUNTERS['telemetry_invalid']+=1
            return self.reply(400,{'error':'Invalid telemetry'})
        with lock:
            now_mono=time.monotonic()
            expire_locked(now_mono)
            old_boot=latest.get('boot_id') if latest else None
            continuous=last_telemetry_mono is not None and 0<=now_mono-last_telemetry_mono<=SESSION_TELEMETRY_MAX_GAP and old_boot==boot_id
            if old_boot and old_boot!=boot_id:
                disarm_locked('pico_reboot',invalidate_vision=True)
                COUNTERS['pico_reboots']+=1
            latest={'temperature':t,'fan':fan,'heater':heater,'hardware_enabled':enabled,'heater_test':test,'heater_enabled':heater_enabled,'paused':paused,'requested':requested,'fault_latched':fault,'response_seconds':response,'boot_id':boot_id,'uptime_ms':uptime,**boot_timing,'timestamp':time.time()}
            last_telemetry_mono=now_mono
            COUNTERS['telemetry_received']+=1
            demand,lease_ms,reason=demand_details(t,fault,heater_enabled)
            valid_session=enabled and not fault and bool(boot_id) and demand in ('heater','fan','idle') and lease_ms>0
            if not valid_session:
                disarm_locked(reason if enabled else 'hardware_disabled')
            elif not continuous or (armed_boot is not None and armed_boot!=boot_id):
                disarm_locked('telemetry_gap_or_boot_change')
            mode='off' if armed_boot is None else 'none'
            if pending:
                wanted,expiry,expected_boot=pending
                if wanted!='auto' or now_mono>expiry or expected_boot!=boot_id or not valid_session or not continuous:
                    disarm_locked('start_request_cancelled')
                elif lease_ms>=MIN_GRANT_MS:
                    pending=None; armed_boot=boot_id; mode='auto'
                    last_control_reason='start_granted'; COUNTERS['start_granted']+=1
                else:
                    # Retain only the explicit, short-lived request; no stale grant is issued.
                    last_control_reason='waiting_for_fresh_grant'; COUNTERS['short_start_grant']+=1
            if armed_boot is not None and mode!='auto' and paused:
                if demand=='fan' and lease_ms>=MIN_GRANT_MS:
                    mode='auto'; last_control_reason='fan_recovered'; COUNTERS['fan_recoveries']+=1
                elif demand=='fan':
                    mode='none'; last_control_reason='waiting_for_fresh_fan_grant'
                else:
                    disarm_locked('heat_restart_requires_operator'); mode='off'
            if armed_boot is None:
                mode='off'
            elif mode=='none' and not paused:
                last_control_reason=reason
            # Never deliver an energizing demand with an OFF command.
            if mode=='off':
                lease_ms=0
                if demand not in ('fault','unknown'):
                    demand='unknown'
                    reason=last_control_reason
            COUNTERS['mode_'+mode]+=1
        return self.reply(200,{'ok':True},mode=mode,demand=demand,lease_ms=lease_ms,reason=reason)

if __name__=='__main__':
    if len(DEVICE_TOKEN)<24 or len(DASHBOARD_TOKEN)<24 or DEVICE_TOKEN==DASHBOARD_TOKEN: raise SystemExit('Configure distinct tokens (24+ characters)')
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8080'))),Handler).serve_forever()
