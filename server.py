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
TARGET = 40.0
HEATER_ON_BELOW = 40.0
FAN_ON = 40.0
FAN_OFF = 38.0
FAULT = 48.0
MAX_DIFFERENCE = 5.0  # provisional independent veto
SENSOR_CALIBRATION_OFFSET = 7.0  # Use only after independent calibration is verified.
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
        if path == '/health': return self.reply(200, {'ok':True,'configured':len(DEVICE_TOKEN)>=24 and len(DASHBOARD_TOKEN)>=24 and DEVICE_TOKEN!=DASHBOARD_TOKEN,'version':22,'sensor_calibration_offset':SENSOR_CALIBRATION_OFFSET})
        if path == '/api/status':
            if not authorized(self.headers.get('Authorization',''),DASHBOARD_TOKEN): return self.reply(401,{'error':'Unauthorized'})
            with lock: sample = None if latest is None else dict(latest)
            if sample is None or time.time()-sample['timestamp']>20:
                return self.reply(200,{'connected':False,'temperature':None,'fan':None,'heater':None,'hardware_enabled':False,'heater_test':False})
            sample['connected']=True
