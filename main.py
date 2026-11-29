# Pico 2 W / MicroPython: authenticated read-only HTTPS telemetry.
from machine import Pin
import network, time, socket, ssl, json, onewire, ds18x20, ntptime
from secrets_local import WIFI_SSID, WIFI_PASSWORD, SERVER_HOST, DEVICE_TOKEN, CA_FILE
# Keep relay modules physically disconnected during the pilot.
heater = Pin(10, Pin.IN)
fan = Pin(2, Pin.IN)
led = Pin('LED', Pin.OUT, value=0)
sensor = ds18x20.DS18X20(onewire.OneWire(Pin(15)))
wlan = network.WLAN(network.STA_IF)
network.WLAN(network.AP_IF).active(False)
wlan.active(True)
def connect():
    if wlan.isconnected(): return
    wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    for _ in range(40):
        if wlan.isconnected():
            print('Wi-Fi connected:', wlan.ifconfig()[0]); return
        time.sleep(1)
    raise OSError('Wi-Fi failed: {}'.format(wlan.status()))
def read_temp():
    try:
        roms=sensor.scan()
        if not roms: return None
        sensor.convert_temp(); time.sleep_ms(750)
        t=sensor.read_temp(roms[0]); return t if -55<=t<=125 else None
    except Exception as e:
        print('Sensor:', e); return None

def upload(t, context):
    body=json.dumps({'temperature':t,'hardware_enabled':False}).encode()
    raw=socket.socket(); tls=None
    try:
        raw.settimeout(12)
        raw.connect(socket.getaddrinfo(SERVER_HOST,443,0,socket.SOCK_STREAM)[0][-1])
        tls=context.wrap_socket(raw,server_hostname=SERVER_HOST)
        request=('POST /api/telemetry HTTP/1.0\r\nHost: {}\r\nAuthorization: Bearer {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n'.format(SERVER_HOST,DEVICE_TOKEN,len(body))).encode()+body
        while request:
            n=tls.write(request)
            if not n: raise OSError('Socket write failed')
            request=request[n:]
        response=tls.readline()
        if b' 200 ' not in response: raise OSError('Server response: '+str(response))
        print('Uploaded:',t)
    finally:
        if tls is not None: tls.close()
        else: raw.close()

context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
context.verify_mode=ssl.CERT_REQUIRED
with open(CA_FILE,'rb') as f: context.load_verify_locations(cadata=f.read())
clock_ok=False
while True:
    try:
        connect()
        if not clock_ok:
            ntptime.settime(); clock_ok=True; print('Clock synchronized')
        upload(read_temp(),context)
    except Exception as e:
        print('Connection/upload error:',repr(e))
    time.sleep(3)
