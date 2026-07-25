#!/usr/bin/env python3
"""Local web UI for the Mi Air Purifier 2.

    ./.venv/bin/python webui.py
    open http://127.0.0.1:8765

Standard library only, no web framework. Binds to 127.0.0.1 by default because
it exposes unauthenticated control of a physical device; pass --host 0.0.0.0
only if you knowingly want it reachable from the rest of the LAN.

Reads MIIO_IP and MIIO_TOKEN from .env.
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import miiolan as m

MODES = ("auto", "silent", "favorite", "idle")

STATUS_PROPS = [
    "power", "mode", "aqi", "average_aqi", "humidity", "temp_dec",
    "favorite_level", "filter1_life", "f1_hour_used", "motor1_speed",
    "purify_volume", "led", "led_b", "buzzer", "child_lock",
]

_lock = threading.Lock()
_device = None
_cfg = {}


def call(method, params=None):
    """Serialised, retrying miIO call.

    The device handles one request at a time and drops the occasional UDP
    packet, so requests are serialised behind a lock rather than raced.
    """
    with _lock:
        return m.retry(_device, method, params)


def get_status():
    values = dict(zip(STATUS_PROPS, call("get_prop", STATUS_PROPS)))
    temp = values.get("temp_dec")
    return {
        "power": values.get("power"),
        "mode": values.get("mode"),
        "aqi": values.get("aqi"),
        "average_aqi": values.get("average_aqi"),
        "humidity": values.get("humidity"),
        "temperature": (temp / 10.0) if isinstance(temp, int) else None,
        "favorite_level": values.get("favorite_level"),
        "filter_life": values.get("filter1_life"),
        "filter_hours": values.get("f1_hour_used"),
        "motor_speed": values.get("motor1_speed"),
        "purify_volume": values.get("purify_volume"),
        "led": values.get("led"),
        "led_b": values.get("led_b"),
        "buzzer": values.get("buzzer"),
        "child_lock": values.get("child_lock"),
        "ip": _cfg.get("MIIO_IP"),
    }


def apply_action(action, value):
    if action == "power":
        return call("set_power", ["on" if value else "off"])
    if action == "mode":
        if value not in MODES:
            raise ValueError(f"bad mode {value!r}")
        return call("set_mode", [value])
    if action == "fan":
        # favorite_level only takes effect in favorite mode, so switch first.
        level = max(0, min(16, int(value)))
        if call("get_prop", ["mode"])[0] != "favorite":
            call("set_mode", ["favorite"])
        return call("set_level_favorite", [level])
    if action == "led":
        return call("set_led", ["on" if value else "off"])
    if action == "led_b":
        return call("set_led_b", [max(0, min(2, int(value)))])
    if action == "buzzer":
        return call("set_buzzer", ["on" if value else "off"])
    if action == "child_lock":
        return call("set_child_lock", ["on" if value else "off"])
    raise ValueError(f"unknown action {action!r}")


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Air Purifier</title><style>
*{box-sizing:border-box}
body{margin:0;padding:24px;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
background:#f6f7f9;color:#17191c}
@media(prefers-color-scheme:dark){body{background:#111315;color:#e8eaed}}
.wrap{max-width:640px;margin:0 auto}
h1{font-size:19px;margin:0 0 2px}
.sub{opacity:.55;font-size:13px;margin-bottom:20px}
.card{background:#fff;border-radius:14px;padding:18px;margin-bottom:14px;
box-shadow:0 1px 3px rgba(0,0,0,.08)}
@media(prefers-color-scheme:dark){.card{background:#1c1f22;box-shadow:none;border:1px solid #2b2f33}}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(96px,1fr));gap:12px}
.stat{text-align:center}
.stat .v{font-size:24px;font-weight:600}
.stat .l{font-size:11px;opacity:.55;text-transform:uppercase;letter-spacing:.04em}
.row{display:flex;align-items:center;justify-content:space-between;padding:9px 0;gap:12px}
.row+.row{border-top:1px solid rgba(128,128,128,.16)}
button{font:inherit;border:0;border-radius:9px;padding:9px 15px;cursor:pointer;
background:#e6e8eb;color:inherit}
@media(prefers-color-scheme:dark){button{background:#2b3036}}
button:hover{filter:brightness(.95)}
button.on{background:#2f7d32;color:#fff}
button.off{background:#b3261e;color:#fff}
.modes{display:flex;gap:8px;flex-wrap:wrap}
.modes button.sel{background:#1565c0;color:#fff}
input[type=range]{width:100%}
.big{width:100%;padding:14px;font-size:16px;font-weight:600}
#err{background:#b3261e;color:#fff;padding:10px 14px;border-radius:9px;
margin-bottom:14px;display:none}
.muted{opacity:.55;font-size:12px}
</style></head><body><div class="wrap">
<h1>Mi Air Purifier 2</h1>
<div class="sub" id="sub">connecting</div>
<div id="err"></div>

<div class="card"><div class="grid">
  <div class="stat"><div class="v" id="aqi">-</div><div class="l">PM2.5</div></div>
  <div class="stat"><div class="v" id="temp">-</div><div class="l">Temp</div></div>
  <div class="stat"><div class="v" id="hum">-</div><div class="l">Humidity</div></div>
  <div class="stat"><div class="v" id="motor">-</div><div class="l">Fan RPM</div></div>
  <div class="stat"><div class="v" id="filter">-</div><div class="l">Filter</div></div>
</div></div>

<div class="card"><button class="big" id="power">-</button></div>

<div class="card">
  <div class="row"><span>Mode</span></div>
  <div class="modes" id="modes"></div>
</div>

<div class="card">
  <div class="row"><span>Fan speed <span class="muted">(switches to Favorite)</span></span>
    <b id="favval">-</b></div>
  <input type="range" id="fan" min="0" max="16" step="1">
</div>

<div class="card">
  <div class="row"><span>LED</span><button id="led">-</button></div>
  <div class="row"><span>LED brightness</span>
    <span><button data-b="0">Bright</button> <button data-b="1">Dim</button>
    <button data-b="2">Off</button></span></div>
  <div class="row"><span>Buzzer</span><button id="buzzer">-</button></div>
  <div class="row"><span>Child lock</span><button id="child_lock">-</button></div>
</div>
<div class="muted" id="foot"></div>
</div><script>
let busy=false,S={};
const $=i=>document.getElementById(i);
function err(msg){const e=$('err');if(msg){e.textContent=msg;e.style.display='block'}else e.style.display='none'}
async function load(){
  if(busy)return;
  try{
    const r=await fetch('/api/status'),j=await r.json();
    if(j.error){err(j.error);return}
    err('');S=j;render(j);
  }catch(e){err('cannot reach the server: '+e.message)}
}
function onoff(el,v){el.textContent=v?'On':'Off';el.className=v?'on':'off'}
function render(s){
  $('sub').textContent=s.ip+' - local only, no cloud';
  $('aqi').textContent=s.aqi??'-';
  $('temp').textContent=s.temperature!=null?s.temperature.toFixed(1)+'\\u00b0':'-';
  $('hum').textContent=s.humidity!=null?s.humidity+'%':'-';
  $('motor').textContent=s.motor_speed??'-';
  $('filter').textContent=s.filter_life!=null?s.filter_life+'%':'-';
  const on=s.power==='on';
  $('power').textContent=on?'Turn off':'Turn on';
  $('power').className='big '+(on?'on':'off');
  const mv=$('modes');mv.innerHTML='';
  ['auto','silent','favorite','idle'].forEach(mode=>{
    const b=document.createElement('button');b.textContent=mode;
    if(s.mode===mode)b.className='sel';
    b.onclick=()=>send('mode',mode);mv.appendChild(b);
  });
  if(document.activeElement!==$('fan'))$('fan').value=s.favorite_level??0;
  $('favval').textContent=s.favorite_level??'-';
  onoff($('led'),s.led==='on');
  onoff($('buzzer'),s.buzzer==='on');
  onoff($('child_lock'),s.child_lock==='on');
  $('foot').textContent='filter used '+s.filter_hours+' h, purified '
    +(s.purify_volume/1000).toFixed(0)+' m3, average PM2.5 '+s.average_aqi
    +', LED '+({0:'bright',1:'dim',2:'off'}[s.led_b]??'?');
}
async function send(action,value){
  busy=true;err('');
  try{
    const r=await fetch('/api/set',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action,value})});
    const j=await r.json();
    if(j.error)err(j.error);else{S=j.status;render(j.status)}
  }catch(e){err('command failed: '+e.message)}
  busy=false;
}
$('power').onclick=()=>send('power',S.power!=='on');
$('led').onclick=()=>send('led',S.led!=='on');
$('buzzer').onclick=()=>send('buzzer',S.buzzer!=='on');
$('child_lock').onclick=()=>send('child_lock',S.child_lock!=='on');
document.querySelectorAll('[data-b]').forEach(b=>b.onclick=()=>send('led_b',b.dataset.b));
$('fan').oninput=e=>$('favval').textContent=e.target.value;
$('fan').onchange=e=>send('fan',e.target.value);
load();setInterval(load,5000);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _respond(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/":
            return self._respond(200, PAGE, "text/html; charset=utf-8")
        if self.path == "/api/status":
            try:
                return self._respond(200, json.dumps(get_status()))
            except Exception as exc:  # noqa: BLE001
                return self._respond(200, json.dumps(
                    {"error": f"{type(exc).__name__}: {exc}"}))
        return self._respond(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/api/set":
            return self._respond(404, json.dumps({"error": "not found"}))
        try:
            length = int(self.headers.get("Content-Length", 0))
            request = json.loads(self.rfile.read(length) or b"{}")
            apply_action(request.get("action"), request.get("value"))
            time.sleep(0.6)  # let the device settle before reading back
            return self._respond(200, json.dumps(
                {"ok": True, "status": get_status()}))
        except Exception as exc:  # noqa: BLE001
            return self._respond(200, json.dumps(
                {"error": f"{type(exc).__name__}: {exc}"}))

    def log_message(self, *args):
        pass  # keep the console readable


def main():
    global _device, _cfg
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    _cfg = m.load_env()
    _device = m.connect(_cfg)

    print(f"purifier at {_cfg['MIIO_IP']}")
    try:
        status = get_status()
        print(f"connected: power={status['power']} mode={status['mode']} "
              f"pm2.5={status['aqi']}")
    except Exception as exc:  # noqa: BLE001
        print(f"warning: could not reach the purifier ({exc})")
        print("the UI still starts and keeps retrying")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"\n  http://{args.host}:{args.port}\n")
    if args.host != "127.0.0.1":
        print("  note: reachable from the LAN with no authentication\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
