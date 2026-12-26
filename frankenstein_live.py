#!/usr/bin/env python3
"""Frankenstein Live 0.1: local browser mirror and input for QIDI MER-A1."""
import argparse
import datetime as dt
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from frankenstein_adb import Transport, interface, validate_png, VIDPID
from qidi_frankenstein import BASE, descriptors, atomic_json

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Frankenstein Live</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0b100e;color:#e1e9e4;font:15px system-ui,sans-serif}
main{max-width:580px;margin:auto;padding:16px}header{display:flex;align-items:center;justify-content:space-between;gap:8px}
h1{font-size:17px;letter-spacing:.08em;color:#62e8a1;margin:0}small{color:#9baaa2}
#status{font-size:13px;margin:12px 0;min-height:36px;overflow-wrap:anywhere}
#display{position:relative;background:#000;aspect-ratio:1;border:1px solid #35473c;border-radius:12px;overflow:hidden;display:grid;place-items:center}
#screen{width:100%;height:100%;object-fit:contain;touch-action:none;user-select:none;-webkit-user-drag:none;display:none}
#placeholder{color:#849187;font-size:13px;position:absolute;pointer-events:none}
.row{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:10px}
button{background:#1c2a22;border:1px solid #3b5143;border-radius:9px;color:#e7f3ea;font:inherit;padding:14px 6px;touch-action:manipulation}
button:active{background:#385d47}button:disabled{opacity:.4}button.primary{color:#75f2ac}
p{color:#9baaa2;font-size:13px;line-height:1.5}
</style></head><body><main>
<header><h1>FRANKENSTEIN LIVE</h1><small>USB / ADB</small></header>
<div id="status">Connecting...</div>
<div id="display"><span id="placeholder">Waiting for first frame</span><img id="screen" draggable="false" alt="QIDI display"></div>
<div class="row"><button data-key="back">Back</button><button data-key="home">Home</button><button data-key="enter">Enter</button></div>
<div class="row"><button data-key="left">Left</button><button data-key="up">Up</button><button data-key="right">Right</button></div>
<div class="row"><button data-key="down">Down</button><button id="refresh">Refresh</button><button class="primary" id="toggle">Pause</button></div>
<div class="row"><button data-key="tab">Tab</button><button data-key="center">Select</button><button id="stop">Stop USB</button></div>
<p>Tap or swipe on the image to control the glasses. Frames are requested sequentially, not streamed as video. Keep Termux running. If USB disconnects, restart the script.</p>
</main><script>
'use strict';
const token=location.hash.slice(1), img=document.getElementById('screen'), status=document.getElementById('status');
const toggle=document.getElementById('toggle'), placeholder=document.getElementById('placeholder');
let live=true,busy=false,stopped=false,timer=null,objectUrl=null,start=null,frames=0;
function say(s){status.textContent=s}
async function call(path,body){
 const r=await fetch(path,{method:'POST',headers:{'X-Frankenstein-Token':token,'Content-Type':'application/json'},body:JSON.stringify(body||{}),cache:'no-store'});
 if(!r.ok){let t=await r.text();throw Error(t||('HTTP '+r.status))}
 return r;
}
function schedule(){clearTimeout(timer);if(live&&!stopped)timer=setTimeout(frame,800)}
function halt(e){live=false;stopped=true;clearTimeout(timer);toggle.textContent='Stopped';say('Connection stopped: '+e.message+' — restart in Termux.')}
async function showFrame(){
 const a=performance.now(),r=await call('/frame'),blob=await r.blob(),url=URL.createObjectURL(blob);
 try{
  await new Promise((resolve,reject)=>{img.onload=resolve;img.onerror=()=>reject(Error('Invalid frame'));img.src=url});
 }catch(e){URL.revokeObjectURL(url);throw e}
 if(objectUrl)URL.revokeObjectURL(objectUrl);objectUrl=url;
 placeholder.style.display='none';img.style.display='block';frames++;
 say(img.naturalWidth+' × '+img.naturalHeight+' | frame '+frames+' | '+Math.round(performance.now()-a)+' ms');
}
async function frame(){if(busy||stopped)return;busy=true;try{await showFrame()}catch(e){halt(e)}finally{busy=false;schedule()}}
async function input(data){
 if(stopped||busy||!objectUrl)return;
 clearTimeout(timer);busy=true;
 try{await call('/input',data);await new Promise(r=>setTimeout(r,200));await showFrame()}catch(e){halt(e)}finally{busy=false;schedule()}
}
function point(e){const r=img.getBoundingClientRect();return {x:Math.max(0,Math.min(img.naturalWidth-1,Math.round((e.clientX-r.left)*img.naturalWidth/r.width))),y:Math.max(0,Math.min(img.naturalHeight-1,Math.round((e.clientY-r.top)*img.naturalHeight/r.height)))}}
img.addEventListener('pointerdown',e=>{if(!objectUrl||busy||stopped)return;start=point(e);img.setPointerCapture(e.pointerId)});
img.addEventListener('pointercancel',()=>start=null);
img.addEventListener('pointerup',e=>{if(!start)return;const a=start,b=point(e);start=null;
 if(Math.hypot(a.x-b.x,a.y-b.y)>18)input({kind:'swipe',x:a.x,y:a.y,x2:b.x,y2:b.y});
 else input({kind:'tap',x:b.x,y:b.y})});
document.querySelectorAll('[data-key]').forEach(b=>b.onclick=()=>input({kind:'key',key:b.dataset.key}));
document.getElementById('refresh').onclick=frame;
toggle.onclick=()=>{if(stopped)return;live=!live;toggle.textContent=live?'Pause':'Live';if(live)frame();else clearTimeout(timer)};
document.getElementById('stop').onclick=async()=>{if(stopped||busy){say('Pause and wait for current frame, then Stop USB.');return}
 clearTimeout(timer);live=false;try{await call('/stop');stopped=true;toggle.textContent='Stopped';say('USB session closed.')}catch(e){halt(e)}};
if(token.length!==48)halt(Error('Open the complete local URL printed by Termux'));else frame();
</script></body></html>"""

KEYS={'back':4,'home':3,'enter':66,'left':21,'up':19,'right':22,'down':20,'tab':61,'center':23}

def input_command(body,width,height):
    if not isinstance(body,dict): raise ValueError('Expected input object')
    kind=body.get('kind')
    def coordinate(key,limit):
        n=body.get(key)
        if type(n) is not int or not 0<=n<limit: raise ValueError('Invalid coordinate')
        return n
    if kind=='key':
        key=body.get('key')
        if not isinstance(key,str) or key not in KEYS: raise ValueError('Invalid key')
        return 'input keyevent '+str(KEYS[key])
    if kind in ('tap','swipe'):
        x,y=coordinate('x',width),coordinate('y',height)
        if kind=='tap': return f'input tap {x} {y}'
        x2,y2=coordinate('x2',width),coordinate('y2',height)
        return f'input swipe {x} {y} {x2} {y2} 300'
    raise ValueError('Invalid input kind')

class Server(HTTPServer):
    allow_reuse_address=True
    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(5)
        return sock,addr

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def reply(self,code,data=b'',mime='text/plain; charset=utf-8'):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        try: self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError): pass
    def allowed_host(self):
        return self.headers.get('Host')==self.server.host
    def do_GET(self):
        if not self.allowed_host(): return self.reply(403,b'Invalid host')
        if self.path=='/': return self.reply(200,PAGE.encode(),'text/html; charset=utf-8')
        return self.reply(404,b'Not found')
    def do_POST(self):
        s=self.server
        if not self.allowed_host() or self.headers.get('Origin') not in (None,'http://'+s.host):
            return self.reply(403,b'Invalid origin')
        if not hmac.compare_digest(self.headers.get('X-Frankenstein-Token','').encode(),s.token.encode()):
            return self.reply(403,b'Invalid session token')
        try:
            n=int(self.headers.get('Content-Length','-1'))
            if not 0<n<=1024: raise ValueError('Invalid request size')
            body=json.loads(self.rfile.read(n))
        except (ValueError,UnicodeError):
            return self.reply(400,b'Invalid request')
        s.last=time.monotonic()
        if self.path=='/stop':
            s.stop=True
            return self.reply(200,b'Stopping')
        if self.path not in ('/frame','/input'): return self.reply(404,b'Not found')
        if self.path=='/input':
            if not s.width: return self.reply(409,b'Capture a frame first')
            try: command=input_command(body,s.width,s.height)
            except ValueError as e: return self.reply(400,str(e).encode())
        try:
            if self.path=='/frame':
                data=s.transport.read_service(b'exec:screencap -p',16*1024*1024)
                s.width,s.height=validate_png(data)
                s.frames+=1
                if s.frames==1: s.log(f'FIRST FRAME: {s.width}x{s.height}, {len(data)} bytes')
                return self.reply(200,data,'image/png')
            output=s.transport.read_service(('shell:'+command+' && echo FRANKENSTEIN_INPUT_OK').encode(),4096)
            if output.strip()!=b'FRANKENSTEIN_INPUT_OK':
                raise RuntimeError('Android input command not confirmed')
            s.log('INPUT OK: '+command)
            return self.reply(200,b'OK')
        except Exception as e:
            s.log('LIVE ERROR: '+repr(e))
            s.failed=True;s.stop=True
            return self.reply(503,(type(e).__name__+': '+str(e))[:500].encode())

def worker(args):
    import usb1
    run=Path(args.run)
    config=json.loads((run/'config.json').read_text())
    ctx=handle=server=None
    claimed=False
    number=None
    success=False
    with (run/'live.log').open('w',encoding='utf-8',buffering=1) as f:
        def log(msg):
            print(dt.datetime.now().strftime('%H:%M:%S'),msg,file=f,flush=True)
        def transport_log(msg):
            # Avoid a full per-packet log for every screenshot.
            if not msg.startswith(('TX ','RX ','RECEIVED TOTAL:','SERVICE COMPLETE:')): log(msg)
        try:
            ids,desc=descriptors(args.fd)
            if ids!=VIDPID: raise RuntimeError('Expected QIDI 18d1:4ee2; enable USB debugging')
            number,ep_in,ep_out,max_packet=interface(desc)
            ctx=usb1.USBContext(with_device_discovery=False);ctx.open()
            handle=ctx.wrapSysDevice(args.fd)
            handle.claimInterface(number);claimed=True
            log('ADB INTERFACE CLAIMED')
            t=Transport(handle,ep_in,ep_out,max_packet,transport_log)
            if t.connect('live')!='CONNECTED': raise RuntimeError('ADB authorization not completed')
            if (run/'stop').exists(): raise RuntimeError('Session cancelled')
            server=Server(('127.0.0.1',config['port']),Handler)
            server.host='127.0.0.1:'+str(config['port'])
            server.token=config['token']
            server.transport=t
            server.log=log
            server.width=server.height=server.frames=0
            server.stop=server.failed=False
            server.last=time.monotonic()
            server.timeout=.5
            atomic_json(run/'ready.json',{'port':config['port']})
            log('LIVE READY')
            while not server.stop and not (run/'stop').exists():
                if time.monotonic()-server.last>300:
                    log('Idle timeout');break
                server.handle_request()
            success=not server.failed
        except (Exception,KeyboardInterrupt) as e:
            log('ERROR: '+repr(e))
        finally:
            if server is not None: server.server_close()
            if claimed:
                try: handle.releaseInterface(number);log('ADB INTERFACE RELEASED')
                except Exception as e: log('CLEANUP RELEASE: '+repr(e))
            for label,obj in [('HANDLE',handle),('CONTEXT',ctx)]:
                if obj is not None:
                    try: obj.close()
                    except Exception as e: log('CLEANUP '+label+': '+repr(e))
            atomic_json(run/'result.json',{'ok':success})
            log('LIVE CLOSED')
    return 0 if success else 1

def launch(args):
    BASE.mkdir(mode=0o700,exist_ok=True)
    with (BASE/'client.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another Frankenstein client is running');return 2
        devices=json.loads(subprocess.check_output(['termux-usb','-l'],text=True))
        if len(devices)!=1 or not re.fullmatch(r'/dev/bus/usb/\d+/\d+',devices[0]):
            print('Connect only QIDI glasses with USB debugging enabled');return 2
        run=BASE/('live-'+dt.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(2))
        run.mkdir(mode=0o700)
        token=secrets.token_hex(24)
        atomic_json(run/'config.json',{'port':args.port,'token':token})
        cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--run',str(run)]
        if any(re.search(r'\s',p) for p in cmd): raise RuntimeError('Paths must not contain spaces')
        print('USB:',devices[0],'\nReport:',run,flush=True)
        proc=subprocess.Popen(['termux-usb','-r','-e',' '.join(cmd),devices[0]])
        printed=0;announced=False;end=time.monotonic()+100
        url=f'http://127.0.0.1:{args.port}/#{token}'
        try:
            while True:
                logfile=run/'live.log'
                if logfile.exists():
                    data=logfile.read_text(errors='replace')
                    print(data[printed:],end='',flush=True);printed=len(data)
                if (run/'result.json').exists():
                    return 0 if json.loads((run/'result.json').read_text())['ok'] else 1
                if not announced and (run/'ready.json').exists():
                    announced=True
                    print('\nOPEN THIS LOCAL URL (private session):\n'+url+'\nStop with browser button or Ctrl+C.\n',flush=True)
                    if args.open:
                        try: subprocess.Popen(['termux-open-url',url])
                        except OSError: print('Open the URL manually.',flush=True)
                if not announced and time.monotonic()>end:
                    print('Startup timed out; check USB permission.');return 2
                time.sleep(.25)
        except KeyboardInterrupt:
            print('\nStopping Live...',flush=True)
            return 0
        finally:
            (run/'stop').touch()
            # Keep the client lock until the worker finishes its active USB request.
            deadline=time.monotonic()+75
            while not (run/'result.json').exists() and time.monotonic()<deadline:
                time.sleep(.25)
            if not (run/'result.json').exists():
                print('Worker not confirmed stopped; unplug glasses before restarting.')
            # Token is only useful for this live session.
            (run/'config.json').unlink(missing_ok=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port',type=int,default=8765)
    p.add_argument('--open',action='store_true',help='Open phone browser after USB authorization')
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--run',help=argparse.SUPPRESS)
    p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.worker:
        if a.fd is None or not a.run: p.error('Missing worker arguments')
        return worker(a)
    if not 1024<=a.port<=65535: p.error('Invalid port')
    return launch(a)

if __name__=='__main__': sys.exit(main())
