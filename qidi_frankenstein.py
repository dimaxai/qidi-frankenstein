#!/usr/bin/env python3
"""QIDI Frankenstein v1.1: QIDI MER-A1 read-only MTP research client for Termux. Python 3.9+."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import time
import traceback

HOME = Path.home()
BASE = HOME / 'qidi-research'
STATE = BASE / 'session.json'
VIDPID = (0x18d1, 0x4ee1)
ROOT = 0xffffffff
OK, ALREADY, NOT_OPEN, INVALID = 0x2001, 0x201e, 0x2003, 0x2009
OPS = {0x1001:'GetDeviceInfo', 0x1002:'OpenSession', 0x1003:'CloseSession', 0x1004:'GetStorageIDs', 0x1005:'GetStorageInfo', 0x1007:'GetObjectHandles', 0x1008:'GetObjectInfo', 0x1009:'GetObject'}
TARGET = 'Android/data/com.qidi.glass.global.assistant/files/'
TARGETS = [TARGET+'KWS/config.json', TARGET+'AIUI/ivw/vtn/aiui.cfg', TARGET+'AIUI/ivw/vtn/msc.cfg', TARGET+'AIUI/ivw/vtn/vtn.ini']
MAX_FILE = 64 * 1024
MAX_PACKET = 2 * 1024 * 1024

class ProtocolError(Exception): pass
class MTPError(Exception):
    def __init__(self, op, tx, code, payload):
        self.op, self.tx, self.code, self.payload = op, tx, code, payload
        super().__init__(f'{OPS.get(op, hex(op))}: status={code:#06x} tx={tx} params={payload.hex()}')

def atomic_json(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)

def state_read():
    try: return json.loads(STATE.read_text())
    except (OSError, ValueError): return {}

def ptp_string(data, offset):
    if offset >= len(data): raise ProtocolError('String length missing')
    n = data[offset]; end = offset+1+2*n
    if end > len(data): raise ProtocolError('Truncated string')
    return data[offset+1:end].decode('utf-16le', errors='replace').rstrip('\0'), end

def uint_array(data):
    if len(data)<4: raise ProtocolError('Missing array count')
    n = struct.unpack_from('<I',data)[0]
    if len(data)!=4+4*n: raise ProtocolError('Invalid array length')
    return list(struct.unpack_from('<'+'I'*n,data,4))

def device_info(data):
    if len(data)<8: raise ProtocolError('DeviceInfo too short')
    ver, ext, extver = struct.unpack_from('<HIH',data)
    extensions, p = ptp_string(data,8)
    p += 2 # functional mode
    out = {'standard_version':ver,'vendor_extension':ext,'extension_version':extver,'extensions':extensions}
    for key in ('operations','events','device_properties','capture_formats','playback_formats'):
        if p+4>len(data): raise ProtocolError('Truncated DeviceInfo array')
        n=struct.unpack_from('<I',data,p)[0]; p+=4
        if p+2*n>len(data): raise ProtocolError('Truncated DeviceInfo items')
        out[key]=[f'0x{x:04x}' for x in struct.unpack_from('<'+'H'*n,data,p)]; p+=2*n
    for key in ('manufacturer','model','version','serial'):
        out[key],p=ptp_string(data,p)
    # Do not export the device serial to shared reports.
    out.pop('serial',None)
    return out

def object_info(data):
    if len(data)<53: raise ProtocolError('ObjectInfo too short')
    store,fmt,_,size=struct.unpack_from('<IHHI',data)
    parent=struct.unpack_from('<I',data,38)[0]
    name,_=ptp_string(data,52)
    return {'name':name,'format':fmt,'size':size,'storage':store,'parent':parent,'dir':fmt==0x3001}

class Client:
    def __init__(self,h,log,delay=.7, persist=lambda x:None, legacy_tx=31):
        self.h=h; self.log=log; self.delay=delay; self.persist=persist; self.legacy_tx=legacy_tx
        self.buf=bytearray(); self.sid=None; self.tx=1; self.synced=True
    def receive(self):
        # Buffer split containers and any coalesced replies; ignore bounded ZLPs.
        for _ in range(512):
            if len(self.buf)>=12:
                n,typ,code,tx=struct.unpack_from('<IHHI',self.buf)
                if not 12<=n<=MAX_PACKET: raise ProtocolError(f'Bad packet length {n}')
                if len(self.buf)>=n:
                    payload=bytes(self.buf[12:n]); del self.buf[:n]
                    self.log(f'RX type={typ} code={code:#06x} tx={tx} len={n}')
                    return typ,code,tx,payload
            self.buf.extend(self.h.bulkRead(0x81,16384,timeout=5000))
        raise ProtocolError('Incomplete response')
    def request(self,op,tx,params=(),expect=False):
        time.sleep(self.delay)
        packet=struct.pack('<IHHI',12+4*len(params),1,op,tx)+struct.pack('<'+'I'*len(params),*params)
        self.synced=False
        self.log(f'TX {OPS.get(op,hex(op))} tx={tx} {packet.hex(" ")}')
        if self.h.bulkWrite(0x01,packet,timeout=5000)!=len(packet): raise ProtocolError('Short write')
        typ,code,got,payload=self.receive(); data=None
        if typ==2:
            if not expect or code!=op or got!=tx: raise ProtocolError('Unexpected data container')
            data=payload; typ,code,got,payload=self.receive()
        if typ!=3 or got!=tx: raise ProtocolError('Response transaction mismatch')
        self.synced=True
        if code!=OK: raise MTPError(op,tx,code,payload)
        if expect and data is None: raise ProtocolError('Missing data phase')
        return data
    def call(self,op,params=(),expect=True):
        t=self.tx; self.tx+=1
        self.persist({'session':self.sid,'next_tx':self.tx})
        return self.request(op,t,params,expect)
    def open(self, recover, previous):
        candidate=0x51000000 | secrets.randbits(24)
        try: self.request(0x1002,0,(candidate,))
        except MTPError as e:
            if e.code!=ALREADY: raise
            if len(e.payload)<4: raise ProtocolError('Already open without session ID')
            old=struct.unpack_from('<I',e.payload)[0]
            self.log(f'ACTIVE SESSION ID: {old} ({old:#x})')
            if not recover: return False
            known=old==1 or (old==previous.get('session') and (old>>24)==0x51)
            if not known:
                self.log('UNKNOWN SESSION: left untouched; close its app first')
                return False
            next_tx=previous.get('next_tx',self.legacy_tx) if old==previous.get('session') else self.legacy_tx
            if not isinstance(next_tx,int) or not 1<=next_tx<0xffffffff: next_tx=self.legacy_tx
            try: self.request(0x1003,next_tx)
            except MTPError as e:
                if e.code!=NOT_OPEN: raise
            self.persist({}); self.log('STALE SESSION CLOSED / ALREADY CLOSED')
            self.request(0x1002,0,(candidate,))
        self.sid=candidate; self.tx=1; self.persist({'session':candidate,'next_tx':1})
        self.log(f'SESSION OPEN: {candidate:#x}'); return True
    def close(self):
        if self.sid is None: return
        if not self.synced:
            self.log('SESSION CLOSE NOT SENT: USB/protocol synchronization lost'); return
        try:
            self.call(0x1003,(),False)
        except MTPError as e:
            if e.code!=NOT_OPEN: raise
        self.persist({}); self.sid=None; self.log('SESSION CLOSED')

class Explorer:
    def __init__(self,client,store,run,log,limit):
        self.c=client; self.store=store; self.run=run; self.log=log; self.limit=limit
        self.cache={}; self.visited=set(); self.count=0; self.partial=False
    def children(self,parent):
        if parent in self.cache: return self.cache[parent]
        try: handles=uint_array(self.c.call(0x1007,(self.store,0,parent)))
        except MTPError as e:
            if e.code!=INVALID: raise
            self.partial=True; self.log(f'SKIP invalid directory {parent:#x}'); return []
        result=[]
        for handle in handles:
            if self.count>=self.limit:
                self.partial=True; self.log('OBJECT LIMIT'); break
            self.count+=1
            try: m=object_info(self.c.call(0x1008,(handle,)))
            except MTPError as e:
                if e.code!=INVALID: raise
                self.partial=True; self.log(f'SKIP invalid object {handle:#x}'); continue
            m['handle']=handle; result.append(m)
        self.cache[parent]=result
        return result
    def resolve(self,path):
        parent=ROOT
        for i,part in enumerate(path.split('/')):
            entries=self.children(parent)
            matches=[m for m in entries if m['name']==part]
            if not matches:
                matches=[m for m in entries if m['name'].casefold()==part.casefold()]
            if len(matches)!=1:
                self.log(f'LOOKUP {part!r} in {parent:#x}: {len(matches)} matches; available={ [m["name"] for m in entries]!r}')
                raise LookupError(path)
            m=matches[0]; parent=m['handle']
            if i<len(path.split('/'))-1 and not m['dir']: raise LookupError(path)
        return m
    def download(self,path):
        m=self.resolve(path)
        if m['dir'] or m['size']>MAX_FILE: raise LookupError('Not a small file: '+path)
        data=self.c.call(0x1009,(m['handle'],))
        if len(data)!=m['size']: raise LookupError(f'Size mismatch {path}: {len(data)} != {m["size"]}')
        dest=self.run/'configs'/Path(path).name; dest.parent.mkdir(exist_ok=True)
        tmp=dest.with_suffix(dest.suffix+'.part'); tmp.write_bytes(data); os.replace(tmp,dest)
        self.log(f'SAVED {dest.name} {len(data)} bytes sha256={hashlib.sha256(data).hexdigest()}')
    def walk(self,parent=ROOT,prefix='',depth=0,emit=print):
        if depth>=12: self.partial=True; emit('DEPTH LIMIT '+prefix); return
        for m in self.children(parent):
            h=m['handle']; path=prefix+'/'+m['name']
            if h in self.visited: self.partial=True; emit('SKIP duplicate '+repr(path)); continue
            self.visited.add(h)
            emit(f'{"DIR " if m["dir"] else "FILE"} {h:#010x} {m["size"]:>10} {path!r}')
            if m['dir']: self.walk(h,path,depth+1,emit)

def descriptors(fd):
    os.lseek(fd,0,os.SEEK_SET); data=os.read(fd,65536)
    if len(data)<18 or data[1]!=1: raise ProtocolError('USB descriptor missing')
    vid,pid=struct.unpack_from('<HH',data,8)
    rows=[]; p=0
    while p+2<=len(data):
        n,typ=data[p:p+2]
        if n<2 or p+n>len(data): break
        b=data[p:p+n]
        if typ==4 and n>=9: rows.append({'interface':b[2],'alternate':b[3],'class':b[5],'subclass':b[6],'protocol':b[7]})
        if typ==5 and n>=7: rows.append({'endpoint':f'0x{b[2]:02x}','attributes':b[3],'max_packet':int.from_bytes(b[4:6],'little')})
        p+=n
    return (vid,pid), {'vid_pid':f'{vid:04x}:{pid:04x}','usb_bcd':f'0x{int.from_bytes(data[2:4],"little"):04x}','descriptors':rows}

def worker(args):
    import usb1
    run=Path(args.run); run.mkdir(parents=True,exist_ok=True)
    with (run/'trace.log').open('a',encoding='utf-8',buffering=1) as f, (run/'summary.txt').open('a',encoding='utf-8',buffering=1) as summary:
        def log(s):
            print(dt.datetime.now().strftime('%H:%M:%S'),s,file=f,flush=True)
            if not s.startswith(('TX ','RX ')): print(s,file=summary,flush=True)
        ctx=h=c=None; claimed=False; result='FAILED'; error=None
        try:
            vidpid,desc=descriptors(args.fd)
            atomic_json(run/'usb.json',desc); log('USB '+desc['vid_pid'])
            if vidpid!=VIDPID: raise ProtocolError('Not the expected QIDI MTP device')
            interfaces=[r for r in desc['descriptors'] if 'interface' in r]
            if not any(r['interface']==0 and (r['class'],r['subclass'],r['protocol'])==(6,1,1) for r in interfaces): raise ProtocolError('Expected MTP interface missing')
            ctx=usb1.USBContext(with_device_discovery=False); ctx.open()
            h=ctx.wrapSysDevice(args.fd); h.claimInterface(0); claimed=True
            c=Client(h,log,args.delay,lambda d:atomic_json(STATE,d),args.legacy_tx)
            info=device_info(c.request(0x1001,0,expect=True))
            atomic_json(run/'device.json',info); log('DEVICE '+str({k:info[k] for k in ('manufacturer','model','version')}))
            if info['manufacturer'].upper()!='QIDI' or info['model']!='MER-A1': raise ProtocolError('Model mismatch')
            if not c.open(args.mode!='status',state_read()): result='ACTIVE_SESSION'
            elif args.mode=='status': result='OK'
            else:
                stores=uint_array(c.call(0x1004)); log('STORAGES '+str([hex(s) for s in stores]))
                saved=0; partial=False
                for store in stores:
                    d=c.call(0x1005,(store,)); cap,free=struct.unpack_from('<QQ',d,6)
                    log(f'STORAGE {store:#x}: {cap} bytes total, {free} free')
                    exp=Explorer(c,store,run,log,args.limit)
                    if args.mode in ('all','configs'):
                        for path in TARGETS:
                            try: exp.download(path); saved+=1
                            except LookupError as e: log('TARGET SKIPPED: '+str(e)); partial=True
                            except MTPError as e:
                                if e.code!=INVALID: raise
                                log('TARGET INVALID: '+str(e)); partial=True
                    if args.mode in ('all','tree'):
                        with (run/'tree.txt').open('a',encoding='utf-8',buffering=1) as tree:
                            tree.write(f'STORAGE {store:#x}\n')
                            exp.walk(emit=lambda s:print(s,file=tree,flush=True))
                    partial |= exp.partial
                log(f'CONFIGS SAVED: {saved}'); result='PARTIAL' if partial else 'OK'
        except (Exception,KeyboardInterrupt) as e:
            error=e; log('PRIMARY ERROR: '+repr(e)); f.write(traceback.format_exc()); result='FAILED'
        finally:
            if c is not None and c.sid is not None:
                try:
                    c.close()
                    if c.sid is not None: result='SESSION_UNCERTAIN'
                except Exception as e: log('CLOSE ERROR: '+repr(e)); result='SESSION_UNCERTAIN'
            for label,cleanup in [('RELEASE',lambda:h.releaseInterface(0) if claimed else None),('HANDLE',lambda:h.close() if h is not None else None),('CONTEXT',lambda:ctx.close() if ctx is not None else None)]:
                try: cleanup()
                except Exception as e: log('CLEANUP '+label+': '+repr(e)); f.write(traceback.format_exc())
            log('RESULT: '+result); atomic_json(run/'result.json',{'result':result,'primary_error':repr(error) if error else None})
        return result

def launcher(args):
    BASE.mkdir(exist_ok=True); os.chmod(BASE,0o700)
    # Prevent competing runs of this client; other Android apps must be closed manually.
    with (BASE/'client.lock').open('w') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: print('Another QIDI client is running'); return 2
        devices=json.loads(subprocess.check_output(['termux-usb','-l'],text=True))
        print('USB devices:',devices,flush=True)
        if len(devices)!=1 or not re.fullmatch(r'/dev/bus/usb/\d+/\d+',devices[0]):
            print('Connect only QIDI glasses and run again.'); return 2
        run=BASE/(dt.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(2)); run.mkdir(mode=0o700)
        print('Report:',run,flush=True)
        # Termux passes the granted USB file descriptor as final argv item.
        cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--run',str(run),'--mode',args.mode,'--delay',str(args.delay),'--limit',str(args.limit),'--legacy-tx',str(args.legacy_tx)]
        if any(re.search(r'\s',part) for part in cmd): raise RuntimeError('Copy script to $HOME first (no spaces in paths)')
        proc=subprocess.Popen(['termux-usb','-r','-e',' '.join(cmd),devices[0]])
        start=time.monotonic(); printed=0; exited=None
        while True:
            if (run/'summary.txt').exists():
                content=(run/'summary.txt').read_text(encoding='utf-8',errors='replace')
                if len(content)>printed:
                    print(content[printed:],end='',flush=True); printed=len(content)
            if (run/'result.json').exists():
                break
            if proc.poll() is not None:
                if exited is None: exited=time.monotonic()
                if not (run/'trace.log').exists() and time.monotonic()-exited>15:
                    print('Worker could not start; termux-usb exit:',proc.returncode); return 2
            if time.monotonic()-start>1800:
                print('Worker exceeded 30 minutes; do not start a second run until it stops. Inspect:',run); return 2
            time.sleep(.5)
        # Print last lines written between polling the summary and result files.
        if (run/'summary.txt').exists():
            content=(run/'summary.txt').read_text(encoding='utf-8',errors='replace')
            print(content[printed:],end='',flush=True)
        result=json.loads((run/'result.json').read_text())['result']
        print('Files:',run,flush=True); return 0 if result in ('OK','PARTIAL') else 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('all','configs','tree','status'),default='configs')
    p.add_argument('--delay',type=float,default=.7)
    p.add_argument('--limit',type=int,default=200)
    p.add_argument('--legacy-tx',type=int,default=31,help='next transaction for legacy session 1; inferred from last log')
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS); p.add_argument('--run',help=argparse.SUPPRESS); p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    args=p.parse_args()
    if not .7<=args.delay<=10 or not 1<=args.limit<=1000 or not 1<=args.legacy_tx<0xffffffff: p.error('invalid delay, limit or transaction ID')
    if args.worker:
        if args.fd is None or not args.run: p.error('worker needs fd and run')
        return 0 if worker(args) in ('OK','PARTIAL') else 1
    return launcher(args)

if __name__=='__main__': sys.exit(main())
