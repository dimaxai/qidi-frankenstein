#!/usr/bin/env python3
"""Frankenstein ADB probe 0.1: USB discovery and standard CNXN handshake only."""
import argparse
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

def probe(handle,ep_in,ep_out,max_packet,log):
    data=b'host::\0'
    header=packet(b'CNXN',VERSION,MAX_DATA,data)
    log('TX CNXN header (24 bytes)')
    if handle.bulkWrite(ep_out,header,timeout=3000)!=len(header):
        raise RuntimeError('Short header write')
    log('TX CNXN payload ('+str(len(data))+' bytes)')
    if handle.bulkWrite(ep_out,data,timeout=3000)!=len(data):
        raise RuntimeError('Short payload write')
    if len(data)%max_packet==0:
        handle.bulkWrite(ep_out,b'',timeout=3000)
    log('WAITING FOR ADB RESPONSE')
    raw=read_exact(handle,ep_in,24)
    cmd,a0,a1,n,checksum,magic=HEADER.unpack(raw)
    if magic!=cmd^0xffffffff or n>MAX_DATA:
        raise RuntimeError('Invalid ADB response header')
    name=cmd.to_bytes(4,'little')
    log(f'RX {name!r} arg0={a0:#x} arg1={a1:#x} length={n}')
    data=read_exact(handle,ep_in,n) if n else b''
    # Host requested legacy checksum mode. Modern devices may send zero
    # before version negotiation; do not claim verified if checksum omitted.
    if checksum and checksum!=(sum(data)&0xffffffff):
        raise RuntimeError('ADB checksum mismatch')
    if name==b'AUTH' and a0==1 and a1==0 and n==20:
        log('AUTH TOKEN RECEIVED: ADB responds, authorization required.')
        return 'AUTH_REQUIRED'
    if name==b'CNXN':
        log('CNXN RECEIVED: ADB handshake accepted. No services opened.')
        return 'CONNECTED'
    if name==b'STLS':
        log('STLS RECEIVED: TLS requested; not implemented by this probe.')
        return 'TLS_REQUIRED'
    log('Unexpected response; no further requests sent.')
    return 'UNEXPECTED_RESPONSE'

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
            if ids!=VIDPID: raise RuntimeError('Expected QIDI 18d1:4ee2 with USB debugging on')
            number,ep_in,ep_out,max_packet=interface(desc)
            log(f'ADB INTERFACE {number} IN={ep_in:#04x} OUT={ep_out:#04x} PACKET={max_packet}')
            ctx=usb1.USBContext(with_device_discovery=False)
            ctx.open()
            handle=ctx.wrapSysDevice(args.fd)
            log('CLAIMING ADB INTERFACE')
            handle.claimInterface(number)
            claimed=True
            log('ADB INTERFACE CLAIMED')
            result=probe(handle,ep_in,ep_out,max_packet,log)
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
    return 0 if result in ('AUTH_REQUIRED','CONNECTED','TLS_REQUIRED') else 1

def launch():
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
        cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--run',str(run)]
        if any(re.search(r'\s',p) for p in cmd): raise RuntimeError('Paths must not contain spaces')
        proc=subprocess.Popen(['termux-usb','-r','-e',' '.join(cmd),devices[0]])
        printed=0
        end=time.monotonic()+90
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
                return 0 if result in ('AUTH_REQUIRED','CONNECTED','TLS_REQUIRED') else 1
            time.sleep(.25)
        print('Probe timeout. Check USB permission and ensure worker stopped before retrying.')
        return 2

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--run',help=argparse.SUPPRESS)
    p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.worker:
        if a.fd is None or not a.run: p.error('Missing worker arguments')
        return worker(a)
    return launch()

if __name__=='__main__': sys.exit(main())
