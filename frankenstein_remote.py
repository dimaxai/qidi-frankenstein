#!/usr/bin/env python3
"""Frankenstein Remote 0.1: local USB AOA HID controller for QIDI in Termux."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import time
from qidi_frankenstein import BASE, VIDPID, descriptors

# Standard HID reports: keyboard 8 bytes, relative mouse 4 bytes.
KEYBOARD = bytes.fromhex(
    '05 01 09 06 A1 01 05 07 19 E0 29 E7 15 00 25 01 75 01 95 08 81 02 '
    '95 01 75 08 81 01 95 06 75 08 15 00 25 65 05 07 19 00 29 65 81 00 C0')
MOUSE = bytes.fromhex(
    '05 01 09 02 A1 01 09 01 A1 00 05 09 19 01 29 03 15 00 25 01 '
    '95 03 75 01 81 02 95 01 75 05 81 01 05 01 09 30 09 31 09 38 '
    '15 81 25 7F 75 08 95 03 81 06 C0 C0')
KEYS = {'tab': 0x2b, 'enter': 0x28, 'esc': 0x29, 'space': 0x2c,
        'up': 0x52, 'down': 0x51, 'left': 0x50, 'right': 0x4f,
        'backspace': 0x2a, 'pageup': 0x4b, 'pagedown': 0x4e}
HELP = ('tab | shift-tab | enter | esc | space | up/down/left/right [1-20]\n'
        'move X Y (relative, -127..127) | click [1-7] | rightclick | scroll N\n'
        'help | quit\nOnly explicit commands are sent; no screen capture.')

def send(stream, data):
    stream.write((json.dumps(data) + '\n').encode('utf-8'))
    stream.flush()

def recv(stream):
    line = stream.readline(4097)
    if not line: raise EOFError('Peer closed')
    if len(line)>4096 or not line.endswith(b'\n'): raise ValueError('Invalid message')
    return json.loads(line)

class HID:
    def __init__(self, handle):
        self.h = handle
        self.registered = []
        self.keyboard = 0x5100 + secrets.randbelow(128)*2
        self.mouse = self.keyboard+1

    def out(self, request, value, index=0, data=b''):
        n = self.h.controlWrite(0x40, request, value, index, data, timeout=2000)
        if n != len(data): raise RuntimeError('Short HID control transfer')

    def protocol(self):
        data = self.h.controlRead(0xc0, 51, 0, 0, 2, timeout=2000)
        if len(data)!=2: raise RuntimeError('Unexpected AOA protocol response')
        return struct.unpack('<H', bytes(data))[0]

    def register(self, ident, desc):
        self.out(54, ident, len(desc))
        self.registered.append(ident)
        # Conservative descriptor chunks fit even an 8-byte control endpoint.
        for i in range(0, len(desc), 8):
            self.out(56, ident, i, desc[i:i+8])

    def event(self, ident, data):
        self.out(57, ident, 0, data)

    def key(self, code, mod=0):
        try:
            self.event(self.keyboard, bytes((mod,0,code,0,0,0,0,0)))
            time.sleep(.08)
        finally:
            self.event(self.keyboard, bytes(8))
        time.sleep(.09)

    def mouse_event(self, buttons=0, x=0, y=0, wheel=0):
        self.event(self.mouse, struct.pack('<Bbbb',buttons,x,y,wheel))

    def click(self, buttons):
        try:
            self.mouse_event(buttons)
            time.sleep(.08)
        finally:
            self.mouse_event()
        time.sleep(.12)

    def execute(self, cmd):
        parts = cmd.lower().split()
        if not parts: raise ValueError('Empty command')
        name=parts[0]
        def repeat(limit):
            if len(parts)>2: raise ValueError('Too many arguments')
            n=int(parts[1]) if len(parts)==2 else 1
            if not 1<=n<=limit: raise ValueError('Repeat out of range')
            return n
        if name in KEYS or name=='shift-tab':
            n=repeat(20)
            for _ in range(n):
                self.key(KEYS['tab'] if name=='shift-tab' else KEYS[name],2 if name=='shift-tab' else 0)
        elif name=='move' and len(parts)==3:
            x,y=map(int,parts[1:])
            if not (-127<=x<=127 and -127<=y<=127): raise ValueError('Move range -127..127')
            self.mouse_event(x=x,y=y)
        elif name=='scroll' and len(parts)==2:
            n=int(parts[1])
            if not -20<=n<=20: raise ValueError('Scroll range -20..20')
            self.mouse_event(wheel=n)
        elif name in ('click','rightclick'):
            for _ in range(repeat(7)): self.click(1 if name=='click' else 2)
        else:
            raise ValueError('Unknown command; type help')

    def close(self):
        errors=[]
        for ident in reversed(self.registered):
            try:
                self.event(ident, bytes(8 if ident==self.keyboard else 4))
            except Exception as e: errors.append(repr(e))
            try: self.out(55,ident)
            except Exception as e: errors.append(repr(e))
        self.registered.clear()
        return errors

def worker(args):
    import usb1
    ctx=handle=hid=None
    result={'ok':False,'message':'Worker did not finish'}
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(args.socket)
        sock.settimeout(300)
        with sock.makefile('rwb') as stream:
            try:
                ids, desc=descriptors(args.fd)
                if ids!=VIDPID:
                    raise RuntimeError('Unexpected USB device: '+desc['vid_pid'])
                ctx=usb1.USBContext(with_device_discovery=False)
                ctx.open()
                handle=ctx.wrapSysDevice(args.fd)
                hid=HID(handle)
                version=hid.protocol()
                if args.mode=='check':
                    result={'ok':True,'message':f'USB {desc["vid_pid"]} | AOA protocol: {version} | HID candidate: {version>=2}'}
                elif version<2:
                    raise RuntimeError(f'AOA {version}: HID requires version 2')
                else:
                    hid.register(hid.keyboard,KEYBOARD)
                    hid.register(hid.mouse,MOUSE)
                    time.sleep(1)
                    send(stream,{'ok':True,'message':f'AOA {version}: HID REGISTERED (keyboard + mouse). Test visually.','ready':True})
                    while True:
                        msg=recv(stream)
                        cmd=msg.get('command','')
                        if not isinstance(cmd,str) or len(cmd)>100: raise ValueError('Invalid command')
                        if cmd=='quit':
                            result={'ok':True,'message':'REMOTE CLOSED'}
                            break
                        try:
                            hid.execute(cmd)
                        except ValueError as e:
                            send(stream,{'ok':False,'message':str(e)})
                            continue
                        send(stream,{'ok':True,'message':'SENT (check glasses)'})
            except (Exception,KeyboardInterrupt) as e:
                result={'ok':False,'message':f'{type(e).__name__}: {e}'}
            finally:
                warnings=hid.close() if hid is not None else []
                for obj in (handle,ctx):
                    if obj is not None:
                        try: obj.close()
                        except Exception as e: warnings.append(repr(e))
                if warnings: result['cleanup']=warnings
                try: send(stream,result)
                except (OSError,EOFError): pass
    return 0 if result['ok'] else 1

def display(msg):
    print(msg.get('message',''),flush=True)
    for warning in msg.get('cleanup',[]): print('CLEANUP:',warning,flush=True)

def launch(args):
    BASE.mkdir(mode=0o700,exist_ok=True)
    with (BASE/'client.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another Frankenstein process is running'); return 2
        devices=json.loads(subprocess.check_output(['termux-usb','-l'],text=True))
        print('USB devices:',devices,flush=True)
        if len(devices)!=1 or not re.fullmatch(r'/dev/bus/usb/\d+/\d+',devices[0]):
            print('Connect only QIDI glasses'); return 2
        with tempfile.TemporaryDirectory(prefix='.fr-',dir=Path.home()) as d:
            address=str(Path(d)/'s')
            cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--mode',args.mode,'--socket',address]
            if any(re.search(r'\s',x) for x in cmd): raise RuntimeError('Spaces in path unsupported')
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as server:
                server.bind(address); server.listen(1); server.settimeout(60)
                proc=subprocess.Popen(['termux-usb','-r','-e',' '.join(cmd),devices[0]])
                try:
                    conn,_=server.accept()
                    with conn:
                        conn.settimeout(40)
                        with conn.makefile('rwb') as stream:
                            msg=recv(stream); display(msg)
                            if not msg.get('ready'): return 0 if msg.get('ok') else 1
                            print(HELP,flush=True)
                            while True:
                                try: command=input('remote> ').strip()
                                except (EOFError,KeyboardInterrupt): command='quit'
                                if not command: continue
                                if command=='help':
                                    print(HELP); continue
                                send(stream,{'command':command})
                                msg=recv(stream); display(msg)
                                if command=='quit': return 0 if msg.get('ok') else 1
                                if not msg.get('ok') and ':' in msg.get('message',''):
                                    return 1
                except (OSError,EOFError,KeyboardInterrupt) as e:
                    print('REMOTE STOP:',repr(e),flush=True)
                    return 1
                finally:
                    # Worker gets EOF when the socket closes and unregisters HID.
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        print('USB launcher still active; do not start another session until it exits.')
    return 1

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('check','remote'),default='check')
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--socket',help=argparse.SUPPRESS)
    p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    args=p.parse_args()
    if args.worker:
        if args.fd is None or not args.socket: p.error('Missing worker arguments')
        return worker(args)
    return launch(args)

if __name__=='__main__': sys.exit(main())
