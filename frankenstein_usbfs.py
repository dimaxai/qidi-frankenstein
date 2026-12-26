"""Synchronous Linux usbfs backend for an Android USB permission-granted fd.
Experimental alternative to python-libusb1. No device reset or config changes.
"""
import ctypes as C
import errno
import os
import platform

class USBErrorNoDevice(OSError):
    pass

class Bulk(C.Structure):
    _fields_=[('ep',C.c_uint),('len',C.c_uint),('timeout',C.c_uint),('data',C.c_void_p)]

def ioc(direction,number,size):
    return (direction<<30)|(size<<16)|(ord('U')<<8)|number

BULK=ioc(3,2,C.sizeof(Bulk))
CLAIM=ioc(2,15,C.sizeof(C.c_uint))
RELEASE=ioc(2,16,C.sizeof(C.c_uint))
libc=C.CDLL(None,use_errno=True)
ioctl=libc.ioctl
ioctl.argtypes=[C.c_int,C.c_ulong,C.c_void_p]
ioctl.restype=C.c_int

class USBFS:
    def __init__(self,fd):
        if platform.machine().lower() not in ('aarch64','arm64','armv7l','armv8l','x86_64','i686','i386'):
            raise RuntimeError('Unsupported usbfs ioctl ABI')
        self.fd=os.dup(fd)
    def _call(self,request,value):
        if self.fd is None: raise RuntimeError('Closed USB fd')
        C.set_errno(0)
        n=ioctl(self.fd,request,C.byref(value))
        if n<0:
            e=C.get_errno()
            cls=USBErrorNoDevice if e in (errno.ENODEV,errno.ESHUTDOWN) else OSError
            raise cls(e,os.strerror(e))
        return n
    def claimInterface(self,number):
        self._call(CLAIM,C.c_uint(number))
    def releaseInterface(self,number):
        self._call(RELEASE,C.c_uint(number))
    def bulkRead(self,endpoint,length,timeout=5000):
        if not 0<=length<=65536: raise ValueError('Invalid read length')
        buf=C.create_string_buffer(max(1,length))
        b=Bulk(endpoint,length,max(1,timeout),C.addressof(buf))
        n=self._call(BULK,b)
        if n>length: raise RuntimeError('Invalid USB read count')
        return buf.raw[:n]
    def bulkWrite(self,endpoint,data,timeout=5000):
        data=bytes(data)
        if len(data)>65536: raise ValueError('Invalid write length')
        buf=C.create_string_buffer(data,max(1,len(data)))
        b=Bulk(endpoint,len(data),max(1,timeout),C.addressof(buf))
        n=self._call(BULK,b)
        if n>len(data): raise RuntimeError('Invalid USB write count')
        return n
    def close(self):
        if self.fd is not None:
            fd=self.fd
            self.fd=None
            os.close(fd)
