#!/usr/bin/env python3
"""QIDI Frankenstein v1.7: QIDI MER-A1 MTP research client for Termux. Python 3.9+."""
import argparse
import ast
from urllib.parse import urlsplit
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
import zipfile

HOME = Path.home()
BASE = HOME / 'qidi-research'
STATE = BASE / 'session.json'
VIDPID = (0x18d1, 0x4ee1)
ROOT = 0xffffffff
OK, ALREADY, NOT_OPEN, INVALID = 0x2001, 0x201e, 0x2003, 0x2009
OPS = {0x1001:'GetDeviceInfo', 0x1002:'OpenSession', 0x1003:'CloseSession', 0x1004:'GetStorageIDs', 0x1005:'GetStorageInfo', 0x1007:'GetObjectHandles', 0x1008:'GetObjectInfo', 0x1009:'GetObject', 0x100c:'SendObjectInfo', 0x100d:'SendObject', 0x1015:'GetDevicePropValue', 0x101b:'GetPartialObject', 0x9805:'GetObjectPropList'}
TARGET = 'Android/data/com.qidi.glass.global.assistant/files/'
TARGETS = [TARGET+'KWS/config.json', TARGET+'AIUI/ivw/vtn/aiui.cfg', TARGET+'AIUI/ivw/vtn/msc.cfg', TARGET+'AIUI/ivw/vtn/vtn.ini']
MAX_FILE = 64 * 1024
MAX_PACKET = 16 * 1024 * 1024 + 12
VERSION = '1.7'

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

def filename_list(data):
    # GetObjectPropList, requesting only ObjectFileName (DC07, STR).
    if len(data)<4: raise ProtocolError('Missing property list count')
    count=struct.unpack_from('<I',data)[0]
    if count>10000: raise ProtocolError('Property list too large')
    rows={}; p=4
    for _ in range(count):
        if p+8>len(data): raise ProtocolError('Truncated property list entry')
        handle,prop,typ=struct.unpack_from('<IHH',data,p); p+=8
        if prop!=0xdc07 or typ!=0xffff or handle in (0,ROOT) or handle in rows:
            raise ProtocolError('Unexpected filename property')
        name,p=ptp_string(data,p)
        if not name: raise ProtocolError('Empty object filename')
        rows[handle]=name
    if p!=len(data): raise ProtocolError('Trailing property list bytes')
    return rows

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
        for _ in range(2048):
            if len(self.buf)>=12:
                n,typ,code,tx=struct.unpack_from('<IHHI',self.buf)
                if not 12<=n<=MAX_PACKET: raise ProtocolError(f'Bad packet length {n}')
                if len(self.buf)>=n:
                    payload=bytes(self.buf[12:n]); del self.buf[:n]
                    self.log(f'RX type={typ} code={code:#06x} tx={tx} len={n}')
                    return typ,code,tx,payload
            self.buf.extend(self.h.bulkRead(0x81,16384,timeout=5000))
        raise ProtocolError('Incomplete response')
    def request(self,op,tx,params=(),expect=False,outbound=None,response=False):
        time.sleep(self.delay)
        packet=struct.pack('<IHHI',12+4*len(params),1,op,tx)+struct.pack('<'+'I'*len(params),*params)
        self.synced=False
        self.log(f'TX {OPS.get(op,hex(op))} tx={tx} {packet.hex(" ")}')
        if self.h.bulkWrite(0x01,packet,timeout=5000)!=len(packet): raise ProtocolError('Short write')
        if outbound is not None:
            block=struct.pack('<IHHI',12+len(outbound),2,op,tx)+outbound
            self.log(f'TX DATA op={op:#06x} len={len(block)}')
            if len(block)<=1024*1024+12:
                if self.h.bulkWrite(0x01,block,timeout=15000)!=len(block): raise ProtocolError('Short data write')
            else:
                # Aligned bulk transfers within one MTP data container.
                for offset in range(0,len(block),65536):
                    chunk=block[offset:offset+65536]
                    if self.h.bulkWrite(0x01,chunk,timeout=15000)!=len(chunk): raise ProtocolError('Short data write')
                    if offset==0 or (offset+len(chunk))%1048576==0 or offset+len(chunk)==len(block):
                        self.log(f'UPLOAD DATA: {offset+len(chunk)}/{len(block)} bytes')
            # QIDI bulk OUT max packet size is 512 bytes in the known descriptor.
            if len(block)%512==0:
                if self.h.bulkWrite(0x01,b'',timeout=5000)!=0: raise ProtocolError('Unexpected ZLP result')
        typ,code,got,payload=self.receive(); data=None
        if typ==2:
            if not expect or code!=op or got!=tx: raise ProtocolError('Unexpected data container')
            data=payload; typ,code,got,payload=self.receive()
        if typ!=3 or got!=tx: raise ProtocolError('Response transaction mismatch')
        self.synced=True
        if code!=OK: raise MTPError(op,tx,code,payload)
        if expect and data is None: raise ProtocolError('Missing data phase')
        return payload if response else data
    def call(self,op,params=(),expect=True,outbound=None,response=False):
        t=self.tx; self.tx+=1
        self.persist({'session':self.sid,'next_tx':self.tx})
        return self.request(op,t,params,expect,outbound,response)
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
        self.cache={}; self.visited=set(); self.count=0; self.partial=False; self.manifest=[]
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
    def fetch_explorer_report(self,info,args):
        m=find_export(self,info,args,r'frankenstein-explorer-\d{10,17}\.json')
        if not 0<m['size']<=512*1024: raise LookupError('Unexpected Explorer report size')
        data=self.c.call(0x1009,(m['handle'],))
        if len(data)!=m['size']: raise ProtocolError('Explorer report size mismatch')
        report=json.loads(data)
        if not isinstance(report,dict) or report.get('app') not in ('Frankenstein Explorer 0.1','Frankenstein Explorer 0.2'):
            raise ProtocolError('Unexpected Explorer report format')
        atomic_json(self.run/'explorer.json',report)
        self.log('EXPLORER REPORT SAVED: '+str(self.run/'explorer.json'))
    def fetch_apk_export(self,info,args):
        m=find_export(self,info,args,r'frankenstein-apks-\d{10,17}\.zip')
        size=m['size']
        if not 0<size<=130*1024*1024: raise ProtocolError('Unexpected APK archive size')
        dest=self.run/'qidi-apks.zip'; tmp=dest.with_suffix('.zip.part')
        digest=hashlib.sha256(); offset=0
        self.log(f'APK EXPORT FOUND: {m["name"]} ({size} bytes)')
        with tmp.open('xb') as out:
            if size<=1024*1024:
                data=self.c.call(0x1009,(m['handle'],))
                if len(data)!=size: raise ProtocolError('Archive size mismatch')
                out.write(data); digest.update(data); offset=size
            else:
                if '0x101b' not in info['operations']: raise ProtocolError('Partial reads not advertised')
                while offset<size:
                    amount=min(args.chunk_kib*1024,size-offset)
                    data=self.c.call(0x101b,(m['handle'],offset,amount))
                    if len(data)!=amount: raise ProtocolError(f'Partial read mismatch at {offset}')
                    out.write(data); digest.update(data); offset+=len(data)
                    if offset%(1024*1024)==0 or offset==size:
                        self.log(f'APK EXPORT: {offset}/{size} bytes')
        with zipfile.ZipFile(tmp) as z:
            names=z.namelist()
            if len(names)!=len(set(names)) or len(names)>100 or sum(x.file_size for x in z.infolist())>130*1024*1024:
                raise ProtocolError('Unexpected archive contents')
            allowed={'com.qidi.glass.'+x for x in ('ota','settings','screen.cast','connect.service','client.system','launcher')}
            if 'manifest.json' not in names or any(n!='manifest.json' and (not re.fullmatch(r'com\.qidi\.glass\.[a-z.]+/(base|split-\d+)\.apk',n) or n.split('/')[0] not in allowed) for n in names):
                raise ProtocolError('Unexpected archive paths')
            if z.getinfo('manifest.json').file_size>512*1024: raise ProtocolError('Manifest too large')
            index=json.loads(z.read('manifest.json'))
            entries=index['files']
            if {r['entry'] for r in entries}!=set(names)-{'manifest.json'}: raise ProtocolError('Manifest mismatch')
            for r in entries:
                h=hashlib.sha256()
                with z.open(r['entry']) as stream:
                    for chunk in iter(lambda:stream.read(65536),b''): h.update(chunk)
                if z.getinfo(r['entry']).file_size!=r['size'] or h.hexdigest()!=r['sha256']:
                    raise ProtocolError('APK hash mismatch: '+r['entry'])
        os.replace(tmp,dest)
        atomic_json(self.run/'apk-export.json',{'archive_sha256':digest.hexdigest(),'index':index})
        self.log(f'APK EXPORT VERIFIED: {len(entries)} APKs, {size} bytes, {dest}')
        if index.get('skipped') or not entries: self.partial=True
    def walk(self,parent=ROOT,prefix='',depth=0,emit=print,visit=None):
        if depth>=12: self.partial=True; emit('DEPTH LIMIT '+prefix); return
        for m in self.children(parent):
            h=m['handle']; path=prefix+'/'+m['name']
            if h in self.visited: self.partial=True; emit('SKIP duplicate '+repr(path)); continue
            self.visited.add(h)
            self.manifest.append({'path':path,'size':m['size'],'dir':m['dir'],'storage':self.store})
            if visit is not None and not m['dir']: visit(m,path)
            emit(f'{"DIR " if m["dir"] else "FILE"} {h:#010x} {m["size"]:>10} {path!r}')
            if m['dir']: self.walk(h,path,depth+1,emit,visit)

def safe_relative(path):
    parts=path.lstrip('/').split('/')
    if any(not p or p in ('.','..') or '\\' in p or any(ord(c)<32 for c in p) for p in parts):
        raise LookupError('Unsafe object path')
    return Path(*parts)

def backup_visitor(exp,args,budget):
    def visit(m,path):
        size=m['size']
        try:
            if size>args.max_file_mib*1024*1024 or size>budget['left']:
                raise LookupError('size/budget limit')
            rel=safe_relative(path)
            dest=exp.run/'backup'/f'{exp.store:08x}'/rel
            data=exp.c.call(0x1009,(m['handle'],))
            if len(data)!=size: raise LookupError('size mismatch')
            dest.parent.mkdir(parents=True,exist_ok=True)
            if dest.exists(): raise LookupError('duplicate local path')
            tmp=dest.with_name(dest.name+'.part')
            tmp.write_bytes(data); os.replace(tmp,dest)
            budget['left']-=size; budget['saved']+=1
            exp.manifest[-1]['sha256']=hashlib.sha256(data).hexdigest()
            exp.log(f'BACKUP SAVED {path!r} {size} bytes')
        except LookupError as e:
            exp.partial=True; exp.log(f'BACKUP SKIP {path!r}: {e}')
        except MTPError as e:
            if e.code!=INVALID: raise
            exp.partial=True; exp.log(f'BACKUP INVALID {path!r}')
    return visit

def bulk_names(exp,parent):
    # AOSP uses handle=0, depth=1 for immediate root children.
    # Never use depth=0xffffffff or an all-object handle here.
    return filename_list(exp.c.call(0x9805,(0 if parent==ROOT else parent,0,0xdc07,0,1)))

def find_export(exp,info,args,pattern):
    use_bulk='0x9805' in info['operations'] and not args.no_bulk_lookup
    cache={}
    def names(parent):
        nonlocal use_bulk
        if parent in cache: return cache[parent]
        if use_bulk:
            try:
                rows=bulk_names(exp,parent)
                cache[parent]=rows
                return rows
            except (MTPError,ProtocolError) as e:
                if not exp.c.synced: raise
                exp.log('BULK READ LOOKUP UNAVAILABLE: '+str(e))
                use_bulk=False
        rows={}
        for h in uint_array(exp.c.call(0x1007,(exp.store,0,parent))):
            try: rows[h]=object_info(exp.c.call(0x1008,(h,)))['name']
            except MTPError as e:
                if e.code!=INVALID: raise
        cache[parent]=rows
        return rows
    def checked(h,parent,name):
        m=object_info(exp.c.call(0x1008,(h,)))
        parents=(0,ROOT) if parent==ROOT else (parent,)
        if m['storage']!=exp.store or m['parent'] not in parents or m['name']!=name:
            return None
        m['handle']=h
        return m
    def folder(path):
        parent=ROOT
        for part in path.split('/'):
            matches=[]
            for h,n in names(parent).items():
                if n.casefold()==part.casefold():
                    m=checked(h,parent,n)
                    if m and m['dir']: matches.append(m)
            if len(matches)!=1: return None
            parent=matches[0]['handle']
        return parent
    # Prefer the published Downloads export; only look in app files if absent.
    for path in ('Download','Android/data/com.frankenstein.explorer/files'):
        exp.log('EXPORT LOOKUP: '+path)
        parent=folder(path)
        if parent is None: continue
        candidates=[(h,n) for h,n in names(parent).items() if re.fullmatch(pattern,n)]
        for h,n in sorted(candidates,key=lambda row:int(row[1].split('-')[-1].split('.')[0]),reverse=True):
            m=checked(h,parent,n)
            if m and not m['dir']: return m
    raise LookupError('No matching export visible via MTP. Check SAVED in Explorer.')

def upload_lookup(exp,info,args,name):
    use_bulk='0x9805' in info['operations'] and not args.no_bulk_lookup
    if use_bulk:
        exp.log('UPLOAD LOOKUP: root filenames in one request')
        try:
            rows=bulk_names(exp,ROOT)
            matches=[h for h,n in rows.items() if n.casefold()=='download']
            valid=[]
            for h in matches:
                m=object_info(exp.c.call(0x1008,(h,)))
                if m['dir'] and m['storage']==exp.store and m['parent'] in (0,ROOT) and m['name'].casefold()=='download':
                    m['handle']=h; valid.append(m)
            if len(valid)!=1: raise LookupError('Download missing or ambiguous in bulk list')
            parent=valid[0]
            exp.log(f'UPLOAD LOOKUP: Download handle={parent["handle"]:#x}; checking destination names')
            names=bulk_names(exp,parent['handle'])
            if any(n.casefold()==name.casefold() for n in names.values()):
                raise FileExistsError('Destination already exists; no upload attempted')
            return parent
        except (MTPError,ProtocolError,LookupError) as e:
            # Never retry a transport error or a desynchronized transaction.
            if not exp.c.synced: raise
            exp.log('BULK LOOKUP UNAVAILABLE: '+str(e)+'; using individual queries')
    exp.log('UPLOAD LOOKUP: root handles; stop at exact Download directory')
    handles=uint_array(exp.c.call(0x1007,(exp.store,0,ROOT)))
    parent=None; alternatives=[]
    for h in handles:
        try: m=object_info(exp.c.call(0x1008,(h,)))
        except MTPError as e:
            if e.code==INVALID: continue
            raise
        if not m['dir'] or m['storage']!=exp.store or m['parent'] not in (0,ROOT): continue
        m['handle']=h
        if m['name']=='Download':
            parent=m; break
        if m['name'].casefold()=='download': alternatives.append(m)
    if parent is None:
        if len(alternatives)!=1: raise LookupError('Download directory missing or ambiguous')
        parent=alternatives[0]
    exp.log(f'UPLOAD LOOKUP: Download handle={parent["handle"]:#x}; checking destination names')
    # Unbounded by the tree --limit: do not skip collision checks.
    for h in uint_array(exp.c.call(0x1007,(exp.store,0,parent['handle']))):
        m=object_info(exp.c.call(0x1008,(h,)))
        if m['name'].casefold()==name.casefold(): raise FileExistsError('Destination already exists; no upload attempted')
    return parent

def put_file(exp,args,info):
    if not args.confirm_write or not args.source: raise ValueError('put requires --source and --confirm-write')
    if not {'0x100c','0x100d'}.issubset(info['operations']): raise ProtocolError('Upload not advertised')
    source=Path(args.source).expanduser()
    if not source.is_file() or source.suffix.lower() not in ('.txt','.apk'):
        raise ValueError('Only a local .txt or .apk test file is allowed')
    limit=min(args.max_file_mib*1024*1024,16*1024*1024) if source.suffix.lower()=='.apk' else 1024*1024
    if not 0<source.stat().st_size<=limit: raise ValueError(f'Upload limit: {limit} bytes')
    with source.open('rb') as stream: data=stream.read(limit+1)
    if not 0<len(data)<=limit: raise ValueError('File size changed')
    stem=re.sub(r'[^A-Za-z0-9_-]+','-',source.stem).strip('-')[:48] or 'qidi-test'
    name=stem+'-'+secrets.token_hex(12)+source.suffix.lower()
    # Fresh random name plus an explicit collision check; never overwrite.
    exp.log('UPLOAD SOURCE: '+source.name+' ('+str(len(data))+' bytes)')
    parent=upload_lookup(exp,info,args,name)
    meta=bytearray(52)
    struct.pack_into('<IHHI',meta,0,exp.store,0x3000,0,len(data))
    struct.pack_into('<I',meta,38,parent['handle'])
    encoded=(name+'\0').encode('utf-16le')
    meta.extend(bytes([len(encoded)//2])+encoded+b'\0\0\0')
    reply=exp.c.call(0x100c,(exp.store,parent['handle']),False,bytes(meta),True)
    if len(reply)!=12: raise ProtocolError('SendObjectInfo response lacks handle; upload may be incomplete')
    store,par,handle=struct.unpack('<III',reply)
    if store!=exp.store or par!=parent['handle'] or not handle: raise ProtocolError('Unexpected upload destination')
    exp.log(f'UPLOAD RESERVED Download/{name} handle={handle:#x}')
    exp.c.call(0x100d,(),False,data)
    result=exp.c.call(0x1009,(handle,))
    if result!=data: raise ProtocolError('Upload read-back mismatch; file may remain on device')
    exp.log(f'UPLOAD VERIFIED Download/{name} sha256={hashlib.sha256(result).hexdigest()}')
    atomic_json(exp.run/'upload.json',{'path':'Download/'+name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()})

def latest_run():
    runs=sorted(p for p in BASE.iterdir() if p.is_dir() and (p/'result.json').is_file()) if BASE.exists() else []
    if not runs: raise ValueError('No completed reports')
    return runs[-1]

def report_path(value):
    return Path(value).expanduser() if value else latest_run()

def inspect_report(run):
    result={}
    for p in sorted((run/'configs').glob('*')):
        if not p.is_file() or p.stat().st_size>MAX_FILE: continue
        data=p.read_bytes()
        row={'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
        text=data.decode('utf-8',errors='replace')
        # Whitelist only non-secret fields. Never include full config or auth fields.
        if p.name=='config.json':
            try:
                j=json.loads(text)
                for section,keys in {'vad_opts':('device','sampling_rate','threshold'),'kws_opts':('device','embedding_dim'),'speaker_opts':('enabled','embedding_dim')}.items():
                    row[section]={k:j.get(section,{}).get(k) for k in keys}
            except (ValueError,TypeError,AttributeError): row['parse']='invalid JSON'
        elif p.name=='aiui.cfg':
            row['hosts']=sorted(set(urlsplit(u).hostname for u in re.findall(r'(?:https|wss)://[A-Za-z0-9.:-]+',text) if urlsplit(u).hostname))
            for k in ('interact_mode','intent_engine_type','vad_enable','save_datalog','debug_log'):
                m=re.search(r'"'+k+r'"\s*:\s*"([^"]+)"',text)
                if m: row[k]=m.group(1)
        elif p.name=='vtn.ini':
            for k in ('cae_enable','ivw_enable','thread_num','ivw_num'):
                m=re.search(r'(?m)^\s*'+k+r'\s*=\s*(\d+)',text)
                if m: row[k]=int(m.group(1))
        result[p.name]=row
    atomic_json(run/'inspection.json',result)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    print('Inspection:',run/'inspection.json')
    return 0 if result else 1

def read_manifest(run):
    p=run/'manifest.json'
    if p.is_file():
        return {(r['storage'],r['path']):r for r in json.loads(p.read_text())}
    result={}; store=None
    for line in (run/'tree.txt').read_text().splitlines():
        if line.startswith('STORAGE '): store=int(line.split()[1],16)
        elif line.startswith(('DIR ','FILE ')):
            kind,handle,size,path=line.split(maxsplit=3)
            name=ast.literal_eval(path)
            result[(store,name)]={'path':name,'storage':store,'size':int(size),'dir':kind=='DIR'}
    return result

def compare_reports(before,after):
    a,b=read_manifest(before),read_manifest(after)
    out={'before':str(before),'after':str(after),'only_before':[a[k] for k in sorted(a.keys()-b.keys())],
         'only_after':[b[k] for k in sorted(b.keys()-a.keys())],'changed':[]}
    for k in sorted(a.keys()&b.keys()):
        x,y=a[k],b[k]
        if (x['size'],x['dir'])!=(y['size'],y['dir']) or (x.get('sha256') and y.get('sha256') and x['sha256']!=y['sha256']):
            out['changed'].append({'before':x,'after':y})
    atomic_json(after/'comparison.json',out)
    print(json.dumps(out,ensure_ascii=False,indent=2))
    print('Note: differences in visibility are not proof of deletion; equal sizes do not prove equal contents.')
    return 0

def descriptors(fd):
    os.lseek(fd,0,os.SEEK_SET); data=os.read(fd,65536)
    if len(data)<18 or data[1]!=1: raise ProtocolError('USB descriptor missing')
    vid,pid=struct.unpack_from('<HH',data,8)
    rows=[]; p=0
    while p+2<=len(data):
        n,typ=data[p:p+2]
        if n<2 or p+n>len(data): break
        b=data[p:p+n]
        if typ==2 and n>=9: rows.append({'configuration':b[5],'attributes':b[7],'max_power_ma':b[8]*2 if int.from_bytes(data[2:4],'little')<0x0300 else b[8]*8})
        if typ==4 and n>=9: rows.append({'interface':b[2],'alternate':b[3],'class':b[5],'subclass':b[6],'protocol':b[7]})
        if typ==5 and n>=7: rows.append({'endpoint':f'0x{b[2]:02x}','attributes':b[3],'max_packet':int.from_bytes(b[4:6],'little')})
        p+=n
    return (vid,pid), {'vid_pid':f'{vid:04x}:{pid:04x}','usb_bcd':f'0x{int.from_bytes(data[2:4],"little"):04x}','device_bcd':f'0x{int.from_bytes(data[12:14],"little"):04x}','descriptors':rows}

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
            if not c.open(args.mode not in ('status','hardware'),state_read()): result='ACTIVE_SESSION'
            elif args.mode=='status': result='OK'
            elif args.mode=='hardware':
                hw={'usb':desc,'mtp':info,'note':'USB and MTP descriptors only; SoC, RAM, sensors and camera are not established.'}
                if '0x1015' in info['operations'] and '0x5001' in info['device_properties']:
                    try:
                        val=c.call(0x1015,(0x5001,))
                        if len(val)==1: hw['battery_percent']=val[0]
                    except MTPError as e: log('BATTERY PROPERTY UNAVAILABLE: '+str(e))
                atomic_json(run/'hardware.json',hw); log('HARDWARE REPORT: '+str(run/'hardware.json')); result='OK'
            else:
                stores=uint_array(c.call(0x1004)); log('STORAGES '+str([hex(s) for s in stores]))
                saved=0; partial=False; manifest=[]; budget={'left':args.budget_mib*1024*1024,'saved':0}
                for store in (stores[:1] if args.mode=='put' else stores):
                    if args.mode in ('put','report','apks'):
                        log(f'STORAGE {store:#x}: skipping capacity query for targeted transfer')
                    else:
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
                    if args.mode in ('all','tree','backup'):
                        with (run/'tree.txt').open('a',encoding='utf-8',buffering=1) as tree:
                            tree.write(f'STORAGE {store:#x}\n')
                            try:
                                exp.walk(emit=lambda s:print(s,file=tree,flush=True),visit=backup_visitor(exp,args,budget) if args.mode=='backup' else None)
                            finally:
                                manifest.extend(exp.manifest); atomic_json(run/'manifest.json',manifest)
                    if args.mode=='put': put_file(exp,args,info)
                    if args.mode=='report': exp.fetch_explorer_report(info,args)
                    if args.mode=='apks': exp.fetch_apk_export(info,args)
                    partial |= exp.partial
                if args.mode=='backup': log(f'BACKUP FILES: {budget["saved"]}; unused budget: {budget["left"]} bytes')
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
        cmd=[sys.executable,'-u',str(Path(__file__).resolve()),'--worker','--run',str(run),'--mode',args.mode,'--delay',str(args.delay),'--limit',str(args.limit),'--legacy-tx',str(args.legacy_tx),'--max-file-mib',str(args.max_file_mib),'--budget-mib',str(args.budget_mib)]
        if args.source: cmd+=['--source',str(Path(args.source).expanduser().resolve())]
        if args.confirm_write: cmd+=['--confirm-write']
        if args.no_bulk_lookup: cmd+=['--no-bulk-lookup']
        cmd+=['--chunk-kib',str(args.chunk_kib)]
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
    p.add_argument('--mode',choices=('all','configs','tree','status','backup','hardware','inspect','compare','put','report','apks'),default='configs')
    p.add_argument('--version',action='version',version=VERSION)
    p.add_argument('--report',help='local run directory for inspect')
    p.add_argument('--before',help='older local run directory for compare')
    p.add_argument('--after',help='newer local run directory; default latest')
    p.add_argument('--max-file-mib',type=int,default=8)
    p.add_argument('--budget-mib',type=int,default=128)
    p.add_argument('--source',help='local .txt or .apk file for experimental put')
    p.add_argument('--confirm-write',action='store_true',help='explicitly authorize a new test file in Download')
    p.add_argument('--no-bulk-lookup',action='store_true',help='targeted transfers: use individual object queries only')
    p.add_argument('--chunk-kib',type=int,choices=(128,256,512,1024),default=1024,help='apks: partial read size in KiB')
    p.add_argument('--delay',type=float,default=.7)
    p.add_argument('--limit',type=int,default=200)
    p.add_argument('--legacy-tx',type=int,default=31,help='next transaction for legacy session 1; inferred from last log')
    p.add_argument('--worker',action='store_true',help=argparse.SUPPRESS); p.add_argument('--run',help=argparse.SUPPRESS); p.add_argument('fd',type=int,nargs='?',help=argparse.SUPPRESS)
    args=p.parse_args()
    if not .7<=args.delay<=10 or not 1<=args.limit<=1000 or not 1<=args.legacy_tx<0xffffffff: p.error('invalid delay, limit or transaction ID')
    if not 1<=args.max_file_mib<=16 or not 1<=args.budget_mib<=512: p.error('invalid backup size limits')
    if args.mode=='inspect': return inspect_report(report_path(args.report))
    if args.mode=='compare':
        if not args.before: p.error('compare requires --before')
        return compare_reports(report_path(args.before),report_path(args.after))
    if args.mode=='put' and (not args.source or not args.confirm_write): p.error('put requires --source and --confirm-write')
    if args.worker:
        if args.fd is None or not args.run: p.error('worker needs fd and run')
        return 0 if worker(args) in ('OK','PARTIAL') else 1
    return launcher(args)

if __name__=='__main__': sys.exit(main())
