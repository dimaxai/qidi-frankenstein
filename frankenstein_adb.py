#!/usr/bin/env python3
"""Frankenstein ADB 0.12: local USB authentication and bounded diagnostics."""
import argparse
import base64
import hashlib
import shutil
import zlib
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import time
from qidi_frankenstein import BASE, descriptors, atomic_json

VIDPID=(0x18d1,0x4ee2)
ADB_USB_IDS={VIDPID,(0x18d1,0x4ee7)}
VERSION=0x01000000
MAX_DATA=4096
HEADER=struct.Struct('<6I')

def packet(command, arg0, arg1, data):
    c=int.from_bytes(command,'little')
    return HEADER.pack(c,arg0,arg1,len(data),sum(data)&0xffffffff,c^0xffffffff)

def interface(desc):
    selected=[]
    current=None
    for row in desc['descriptors']:
        if 'configuration' in row: current=None
        if 'interface' in row:
            current=None
            if row['alternate']==0 and (row['class'],row['subclass'],row['protocol'])==(255,66,1):
                current={'number':row['interface'],'endpoints':[]}
                selected.append(current)
        elif current is not None and 'endpoint' in row and row['attributes']&3==2:
            current['endpoints'].append((int(row['endpoint'],16),row['max_packet']&0x7ff))
    if len(selected)!=1: raise RuntimeError('Expected exactly one ADB interface')
    i=selected[0]
    ins=[e for e in i['endpoints'] if e[0]&0x80]
    outs=[e for e in i['endpoints'] if not e[0]&0x80]
    if len(ins)!=1 or len(outs)!=1 or not ins[0][1] or not outs[0][1]:
        raise RuntimeError('Expected one bulk IN and OUT')
    return i['number'],ins[0][0],outs[0][0],outs[0][1]

def read_exact(handle,endpoint,n,timeout=5000):
    end=time.monotonic()+timeout/1000
    result=bytearray()
    while len(result)<n:
        remaining=int((end-time.monotonic())*1000)
        if remaining<=0: raise TimeoutError('Incomplete ADB response')
        result.extend(handle.bulkRead(endpoint,n-len(result),timeout=remaining))
    return bytes(result)

class Transport:
    def __init__(self,handle,ep_in,ep_out,max_packet,log):
        self.h=handle
        self.ep_in=ep_in
        self.ep_out=ep_out
        self.max_packet=max_packet
        self.log=log
        self.remote_max=MAX_DATA
        self.next_local=1+secrets.randbelow(0x7ffff000)
        self.closed={}
    def send(self,name,a0=0,a1=0,data=b''):
        if len(data)>self.remote_max: raise RuntimeError('Outgoing payload too large')
        self.log(f'TX {name.decode()} arg0={a0} arg1={a1} length={len(data)}')
        header=packet(name,a0,a1,data)
        if self.h.bulkWrite(self.ep_out,header,timeout=3000)!=len(header):
            raise RuntimeError('Short ADB header write')
        if data:
            if self.h.bulkWrite(self.ep_out,data,timeout=3000)!=len(data):
                raise RuntimeError('Short ADB payload write')
            if len(data)%self.max_packet==0:
                self.h.bulkWrite(self.ep_out,b'',timeout=3000)
    def receive(self,timeout=5000,verbose=True):
        raw=read_exact(self.h,self.ep_in,24,timeout)
        cmd,a0,a1,n,checksum,magic=HEADER.unpack(raw)
        if magic!=(cmd^0xffffffff) or n>MAX_DATA:
            raise RuntimeError('Invalid ADB response header')
        name=cmd.to_bytes(4,'little')
        if verbose: self.log(f'RX {name!r} arg0={a0:#x} arg1={a1:#x} length={n}')
        data=read_exact(self.h,self.ep_in,n) if n else b''
        if checksum!=(sum(data)&0xffffffff):
            raise RuntimeError('ADB checksum mismatch')
        return name,a0,a1,data
    def receive_handshake(self,timeout=5000):
        # Reopening a USB handle does not necessarily empty the gadget queue.
        # No stream is active before CNXN; stale CLSE cannot authorize a host.
        end=time.monotonic()+timeout/1000
        for _ in range(32):
            remaining=int((end-time.monotonic())*1000)
            if remaining<=0: break
            name,a0,a1,data=self.receive(timeout=remaining)
            if name==b'CLSE' and not data:
                self.log(f'IGNORED STALE CLSE during handshake: {a0:#x}/{a1:#x}')
                continue
            return name,a0,a1,data
        raise TimeoutError('No handshake response after stale packets')
    def await_user_authorization(self,timeout=60000):
        # An extra queued AUTH token is not an authorization decision.
        # Do not resend public keys or open any service until the device
        # actually responds with CNXN. Explicit user approval still applies.
        end=time.monotonic()+timeout/1000
        for _ in range(16):
            left=int((end-time.monotonic())*1000)
            if left<=0: break
            name,a0,a1,data=self.receive_handshake(timeout=left)
            if name==b'AUTH' and (a0,a1,len(data))==(1,0,20):
                self.log('ADDITIONAL AUTH TOKEN; waiting for approval on glasses')
                continue
            return name,a0,a1,data
        raise TimeoutError('No authorization confirmation; reconnect USB and retry')
    def connect(self,mode):
        self.send(b'CNXN',VERSION,MAX_DATA,b'host::\0')
        name,a0,a1,data=self.receive_handshake()
        if name==b'AUTH':
            if (a0,a1,len(data))!=(1,0,20): raise RuntimeError('Unexpected AUTH challenge')
            self.log('AUTH TOKEN RECEIVED')
            if mode=='probe': return 'AUTH_REQUIRED'
            key=Path.home()/'.android'/'adbkey'
            if not key.is_file(): raise RuntimeError('Missing ~/.android/adbkey; run adb start-server and stop it first')
            if not shutil.which('openssl'): raise RuntimeError('Install openssl-tool')
            signature=subprocess.run(['openssl','pkeyutl','-sign','-inkey',str(key),'-pkeyopt','rsa_padding_mode:pkcs1','-pkeyopt','digest:sha1'],input=data,capture_output=True,check=True,timeout=10).stdout
            if len(signature)!=256: raise RuntimeError('Expected RSA-2048 signature')
            self.send(b'AUTH',2,0,signature)
            name,a0,a1,data=self.receive_handshake()
            if name==b'AUTH':
                if (a0,a1,len(data))!=(1,0,20): raise RuntimeError('Unexpected second AUTH challenge')
                # Derive the ADB-format public key from the existing private key.
                # This avoids sending a stale or unrelated adbkey.pub.
                pub=subprocess.run(['adb','pubkey',str(key)],capture_output=True,check=True,timeout=10).stdout.strip()
                encoded=pub.split()[0]
                raw=base64.b64decode(encoded,validate=True)
                if len(raw)!=524 or struct.unpack_from('<I',raw)[0]!=64:
                    raise RuntimeError('Unexpected ADB RSA public key format')
                fingerprint=':'.join(f'{v:02X}' for v in hashlib.md5(raw).digest())
                self.log('CONFIRM Allow USB debugging ON GLASSES. Fingerprint: '+fingerprint)
                self.send(b'AUTH',3,0,pub+b'\0')
                name,a0,a1,data=self.await_user_authorization()
        if name==b'STLS': return 'TLS_REQUIRED'
        if name!=b'CNXN': raise RuntimeError('Authorization not completed: '+repr(name))
        if a0<VERSION or not a1: raise RuntimeError('Invalid CNXN negotiation')
        self.remote_max=min(a1,MAX_DATA)
        self.log('ADB CONNECTED; max payload '+str(self.remote_max))
        return 'CONNECTED'
    def receive_for_stream(self,local,timeout=5000,verbose=True):
        end=time.monotonic()+timeout/1000
        while True:
            left=int((end-time.monotonic())*1000)
            if left<=0: raise TimeoutError('Stream response deadline exceeded')
            name,a0,a1,data=self.receive(timeout=left,verbose=verbose)
            if name==b'CLSE' and not data and a1!=local:
                self.log(f'IGNORED LATE CLSE for closed stream {a1}')
                continue
            if a1!=local: raise RuntimeError('Unexpected packet for another stream')
            return name,a0,a1,data
    def read_service(self,destination,limit,checkpoint=None):
        # A single local stream; no arbitrary commands accepted by the CLI.
        local=self.next_local
        self.next_local+=1
        self.send(b'OPEN',local,0,destination+b'\0')
        name,remote,target,data=self.receive_for_stream(local)
        if name!=b'OKAY' or target!=local or not remote or data:
            raise RuntimeError('Service rejected: '+repr(name))
        result=bytearray()
        end=time.monotonic()+60
        try:
            while time.monotonic()<end:
                name,a0,a1,data=self.receive_for_stream(local,timeout=10000,verbose=True)
                if (a0,a1)!=(remote,local): raise RuntimeError('Unexpected stream ID')
                if name==b'WRTE':
                    if len(result)+len(data)>limit: raise RuntimeError('Service output limit exceeded')
                    result.extend(data)
                    self.log(f'RECEIVED TOTAL: {len(result)} bytes')
                    if checkpoint is not None: checkpoint(bytes(result))
                    self.send(b'OKAY',local,remote)
                elif name==b'CLSE':
                    self.closed[local]=remote
                    self.log(f'SERVICE COMPLETE: {len(result)} bytes')
                    return bytes(result)
                else: raise RuntimeError('Unexpected stream packet: '+repr(name))
            raise TimeoutError('Service deadline exceeded')
        except Exception:
            # Abort without attempting to reuse an uncertain transport.
            raise

def validate_png(data):
    if not data.startswith(b'\x89PNG\r\n\x1a\n'): raise RuntimeError('Not a PNG screenshot')
    p=8; first=True
    while p+12<=len(data):
        n=struct.unpack_from('>I',data,p)[0]
        if n>len(data)-p-12: raise RuntimeError('Truncated PNG')
        kind=data[p+4:p+8]; body=data[p+8:p+8+n]
        if zlib.crc32(kind+body)&0xffffffff!=struct.unpack_from('>I',data,p+8+n)[0]:
            raise RuntimeError('PNG CRC mismatch')
        if first:
            if kind!=b'IHDR' or n!=13: raise RuntimeError('Missing PNG header')
            w,h=struct.unpack_from('>II',body)
            if not 0<w<=8192 or not 0<h<=8192: raise RuntimeError('Unexpected screenshot dimensions')
            first=False
        p+=12+n
        if kind==b'IEND' and n==0 and p==len(data): return w,h
    raise RuntimeError('Incomplete PNG')

def capture_path(name):
    if not re.fullmatch(r'frankenstein-screen-\d{8}-\d{6}-[0-9a-f]{4}\.png',name):
        raise RuntimeError('Invalid screenshot filename')
    return '/sdcard/Download/'+name

def save_screen(t,run,log):
    name='frankenstein-screen-'+run.name.removeprefix('adb-')+'.png'
    dest=capture_path(name)
    # Unique name; do not overwrite an existing screenshot.
    cmd=f'test ! -e {dest} && screencap -p {dest} && test -s {dest} && sha256sum {dest} && wc -c < {dest}'
    log('CAPTURE ON GLASSES: '+dest)
    atomic_json(run/'capture-attempt.json',{'name':name})
    output=t.read_service(('shell:'+cmd).encode(),4096,lambda data:capture_checkpoint(data,name,run,log)).decode('utf-8','replace')
    record_capture(output,name,run,log)

def record_capture(output,name,run,log):
    dest=capture_path(name)
    log('CAPTURE RESPONSE: '+repr(output))
    m=re.fullmatch(r'\s*([0-9a-fA-F]{64})\s+\S+\s+(\d+)\s*',output)
    if not m or not 0<int(m[2])<=16*1024*1024:
        raise RuntimeError('Screenshot creation not confirmed')
    atomic_json(run/'capture.json',{'name':name,'sha256':m[1].lower(),'size':int(m[2]),'stream_complete':True})
    log(f'CAPTURE SAVED ON GLASSES: {dest} ({m[2]} bytes)')

def capture_checkpoint(data,name,run,log):
    # Persist received bytes before acknowledging WRTE. A disconnect may
    # prevent the final CLSE, but complete metadata can still be recovered.
    (run/'capture-response.bin').write_bytes(data)
    text=data.decode('utf-8','replace')
    dest=capture_path(name)
    m=re.fullmatch(r'\s*([0-9a-fA-F]{64})[ \t]+\*?'+re.escape(dest)+r'\r?\n[ \t]*(\d+)[ \t]*\r?\n',text)
    if m and 0<int(m[2])<=16*1024*1024:
        atomic_json(run/'capture.json',{'name':name,'sha256':m[1].lower(),'size':int(m[2]),'stream_complete':False})
        log(f'CAPTURE METADATA RECOVERED: {m[2]} bytes (PNG still unverified)')
    elif text.strip()=='SCREEN_NOT_FOUND_OR_EMPTY':
        log('SCREEN NOT FOUND OR EMPTY (received marker)')
    else:
        log('CAPTURE RESPONSE SO FAR: '+repr(text))

def check_screen(t,run,log):
    m=json.loads((run/'capture-source.json').read_text())
    name=m['name']
    dest=capture_path(name)
    cmd=f'if test -s {dest}; then sha256sum {dest} && wc -c < {dest}; else echo SCREEN_NOT_FOUND_OR_EMPTY; fi'
    log('CHECK EXISTING CAPTURE: '+dest)
    output=t.read_service(('shell:'+cmd).encode(),4096,lambda data:capture_checkpoint(data,name,run,log)).decode('utf-8','replace')
    if output.strip()=='SCREEN_NOT_FOUND_OR_EMPTY':
        log('SCREEN NOT FOUND OR EMPTY')
        return 'NOT_FOUND'
    record_capture(output,name,run,log)
    return 'OK'

def pull_screen(t,run,log):
    m=json.loads((run/'capture-source.json').read_text())
    dest=capture_path(m['name'])
    size=m['size']
    if not isinstance(size,int) or not 0<size<=16*1024*1024 or not re.fullmatch(r'[0-9a-f]{64}',m['sha256']):
        raise RuntimeError('Invalid capture metadata')
    log(f'PULL EXISTING SCREENSHOT: {dest} ({size} bytes)')
    def checkpoint(data):
        if len(data)==size:
            if hashlib.sha256(data).hexdigest()!=m['sha256']:
                raise RuntimeError('Screenshot SHA-256 mismatch')
            w,h=validate_png(data)
            (run/'screen.png').write_bytes(data)
            log(f'SCREENSHOT VERIFIED BEFORE ACK: {w}x{h} {run/"screen.png"}')
    data=t.read_service(('exec:cat '+dest).encode(),size,checkpoint)
    if len(data)!=size or hashlib.sha256(data).hexdigest()!=m['sha256']:
        raise RuntimeError('Screenshot size or SHA-256 mismatch')
    w,h=validate_png(data)
    local=run/'screen.png'
    local.write_bytes(data)
    log(f'SCREENSHOT SAVED: {w}x{h} {local}')

def chatgpt_crash(t,run,log):
    # Read only crash buffer and package-specific exit history, without
    # clearing logs, launching apps, changing settings or collecting accounts.
    cmd=("echo SDK; getprop ro.build.version.sdk; "
         "echo ABI; getprop ro.product.cpu.abilist; "
         "echo GOOGLE_PACKAGES; pm path com.google.android.gms; pm path com.android.vending; "
         "echo EXIT_HISTORY; dumpsys activity exit-info com.openai.chatgpt | head -n 45; "
         "echo CRASH_BUFFER; logcat -b crash -d -t 200 -v threadtime | tail -c 32768; "
         "echo FRANKENSTEIN_REPORT_END")
    dest=run/'chatgpt-crash.txt'
    def checkpoint(data):
        dest.write_bytes(data)
    data=t.read_service(('shell:'+cmd).encode(),65536,checkpoint)
    checkpoint(data)
    if b'FRANKENSTEIN_REPORT_END' not in data:
        raise RuntimeError('Report incomplete; saved received bytes')
    log('CHATGPT REPORT SAVED: '+str(dest))
    log('Review local report before sharing; crash logs can contain private information.')

def worker(args):
    run=Path(args.run)
    ctx=handle=None
    claimed=False
    number=None
    result='FAILED'
    with (run/'probe.log').open('w',encoding='utf-8',buffering=1) as f:
        def log(msg):
            print(dt.datetime.now().strftime('%H:%M:%S'),msg,file=f,flush=True)
        try:
            import usb1
            ids,desc=descriptors(args.fd)
            atomic_json(run/'usb.json',desc)
            log('USB '+desc['vid_pid'])
            if ids not in ADB_USB_IDS: raise RuntimeError('Expected Android 18d1:4ee2 or 18d1:4ee7 with USB debugging on')
            number,ep_in,ep_out,max_packet=interface(desc)
            log(f'ADB INTERFACE {number} IN={ep_in:#04x} OUT={ep_out:#04x} PACKET={max_packet}')
            ctx=usb1.USBContext(with_device_discovery=False)
            ctx.open()
            handle=ctx.wrapSysDevice(args.fd)
            log('CLAIMING ADB INTERFACE')
            handle.claimInterface(number)
            claimed=True
            log('ADB INTERFACE CLAIMED')
            t=Transport(handle,ep_in,ep_out,max_packet,log)
            state=t.connect(args.mode)
            if state!='CONNECTED' or args.mode=='probe':
                result=state
            else:
                if args.mode=='id':
                    data=t.read_service(b'shell:id',4096)
                    value=data.decode('utf-8','replace').strip()
                    if not value.startswith('uid='): raise RuntimeError('Unexpected id result')
                    log('ANDROID: '+value)
                if args.mode=='screen':
                    data=t.read_service(b'exec:screencap -p',16*1024*1024)
                    w,h=validate_png(data)
                    dest=run/'screen.png'
                    dest.write_bytes(data)
                    log(f'SCREENSHOT SAVED: {w}x{h} {dest}')
                if args.mode=='idle':
                    log('CONTROL TEST: sleep 3 seconds, then print marker')
                    data=t.read_service(b'shell:sleep 3; echo FRANKENSTEIN_IDLE_OK',4096)
                    if data.strip()!=b'FRANKENSTEIN_IDLE_OK': raise RuntimeError('Unexpected idle response')
                    log('IDLE TEST PASSED')
                if args.mode=='chatgpt-crash': chatgpt_crash(t,run,log)
                if args.mode=='vibrator-only':
                    dest=run/'vibrator-only.txt'
                    def checkpoint(data):
                        dest.write_bytes(data)
                    data=t.read_service(b'shell:service check vibrator',4096,checkpoint)
                    checkpoint(data)
                    log('VIBRATOR SERVICE: '+data.decode('utf-8','replace').strip())
                    if not data.strip(): raise RuntimeError('Empty service response')
                if args.mode=='vibrator-check':
                    cmd=("echo VIBRATOR; service check vibrator; "
                         "echo CHATGPT_VERSION; dumpsys package com.openai.chatgpt | grep -E 'versionName=|versionCode=|primaryCpuAbi=|secondaryCpuAbi=' | head -n 8; "
                         "echo WEBVIEW; dumpsys webviewupdate | grep -E 'Current WebView package|Minimum WebView version code' | head -n 5; "
                         "echo FRANKENSTEIN_REPORT_END")
                    dest=run/'vibrator-check.txt'
                    data=t.read_service(('shell:'+cmd).encode(),16384,lambda data: dest.write_bytes(data))
                    dest.write_bytes(data)
                    log(data.decode('utf-8','replace').strip())
                    if b'FRANKENSTEIN_REPORT_END' not in data: raise RuntimeError('Incomplete diagnostic')

                if args.mode=='screen-save': save_screen(t,run,log)
                if args.mode=='screen-pull': pull_screen(t,run,log)
                result=check_screen(t,run,log) if args.mode=='screen-check' else 'OK'
        except (Exception,KeyboardInterrupt) as e:
            log('ERROR '+type(e).__name__+': '+str(e))
        finally:
            if claimed:
                try: handle.releaseInterface(number); log('INTERFACE RELEASED')
                except Exception as e: log('CLEANUP RELEASE '+repr(e))
            for label,obj in [('HANDLE',handle),('CONTEXT',ctx)]:
                if obj is not None:
                    try: obj.close()
                    except Exception as e: log('CLEANUP '+label+' '+repr(e))
            log('RESULT: '+result)
            atomic_json(run/'result.json',{'result':result})
    return 0 if result in ('AUTH_REQUIRED','CONNECTED','TLS_REQUIRED','OK') else 1

def launch(args):
    BASE.mkdir(mode=0o700,exist_ok=True)
    with (BASE/'client.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another Frankenstein client is running'); return 2
        devices=json.loads(subprocess.check_output(['termux-usb','-l'],text=True))
        print('USB devices:',devices,flush=True)
        if len(devices)!=1 or not re.fullmatch(r'/dev/bus/usb/\d+/\d+',devices[0]):
            print('Connect only QIDI glasses'); return 2
        run=BASE/('adb-'+dt.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(2))
        run.mkdir(mode=0o700)
        print('Report:',run,flush=True)
        if args.mode=='screen-check':
            # Recover the latest attempted filename, including v0.4 logs.
            name=None
            for old in sorted(BASE.glob('adb-*/probe.log'),key=lambda p:p.stat().st_mtime,reverse=True):
                m=re.search(r'CAPTURE ON GLASSES: /sdcard/Download/(frankenstein-screen-\d{8}-\d{6}-[0-9a-f]{4}\.png)',old.read_text(errors='replace'))
                if m:
                    name=m[1]; break
            if name is None:
                print('No previous capture attempt found'); return 2
            atomic_json(run/'capture-source.json',{'name':name})
        if args.mode=='screen-pull':
            captures=sorted(BASE.glob('adb-*/capture.json'),key=lambda p:p.stat().st_mtime,reverse=True)
            if not captures:
                print('No confirmed capture; run --mode screen-save first'); return 2
            atomic_json(run/'capture-source.json',json.loads(captures[0].read_text()))
        cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--run',str(run),'--mode',args.mode]
        if any(re.search(r'\s',p) for p in cmd): raise RuntimeError('Paths must not contain spaces')
        proc=subprocess.Popen(['termux-usb','-r','-e',' '.join(cmd),devices[0]])
        printed=0
        end=time.monotonic()+180
        def drain():
            nonlocal printed
            if (run/'probe.log').exists():
                data=(run/'probe.log').read_text(encoding='utf-8',errors='replace')
                print(data[printed:],end='',flush=True); printed=len(data)
        while time.monotonic()<end:
            drain()
            if (run/'result.json').exists():
                drain()
                result=json.loads((run/'result.json').read_text())['result']
                print('Files:',run,flush=True)
                return 0 if result in ('AUTH_REQUIRED','CONNECTED','TLS_REQUIRED','OK') else 1
            time.sleep(.25)
        print('Probe timeout. Check USB permission and ensure worker stopped before retrying.')
        return 2

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('probe','id','screen','screen-save','screen-pull','idle','screen-check','chatgpt-crash','vibrator-check','vibrator-only'),default='probe')
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--run',help=argparse.SUPPRESS)
    p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.worker:
        if a.fd is None or not a.run: p.error('Missing worker arguments')
        return worker(a)
    return launch(a)

if __name__=='__main__': sys.exit(main())
