import unittest
from transfers import Transfers

class Driver:
    def __init__(self):
        self.mem=bytearray(16)
        self.ready=False
    def event_create(self): return object()
    def event_destroy(self,event): pass
    def event_record(self,event,stream): pass
    def event_ready(self,event): return self.ready
    def event_sync(self,event): self.ready=True
    def host_alloc(self,size): return bytearray(size)
    def host_free(self,host): pass
    def host_write(self,host,data): host[:]=data
    def host_read(self,host,size): return bytes(host[:size])
    def copy_async(self,ptr,host,size,stream,upload):
        self.ready=False
        if upload: self.mem[ptr:ptr+size]=host
        else: host[:]=self.mem[ptr:ptr+size]

class TestTransfers(unittest.TestCase):
    def setUp(self):
        self.d=Driver()
        self.t=Transfers(self.d,{"b":(0,16)},{"s":object()})
    def call(self,op,**kw):
        return self.t.execute(dict(kw,op=op))
    def test_upload_download(self):
        t=self.call("upload_async",handle="b",stream="s",offset=2,data="YWJj")["ticket"]
        self.assertFalse(self.call("transfer_poll",ticket=t)["ready"])
        self.assertEqual(self.call("transfer_wait",ticket=t)["bytes"],3)
        t=self.call("download_async",handle="b",stream="s",offset=2,bytes=3)["ticket"]
        self.assertEqual(self.call("transfer_wait",ticket=t)["data"],"YWJj")
        self.assertEqual(self.t.used,0)
    def test_bounds(self):
        for n in (0,True,17):
            with self.assertRaises(ValueError):
                self.call("download_async",handle="b",stream="s",bytes=n)
    def test_pending_and_cleanup(self):
        self.call("download_async",handle="b",stream="s",bytes=4)
        with self.assertRaises(ValueError):
            self.call("download_async",handle="b",stream="s",bytes=4)
        self.t.close()
        self.assertEqual(self.t.used,0)
    def test_failure_retains_staging(self):
        def fail(*args): raise RuntimeError("DMA failed")
        self.d.copy_async=fail
        with self.assertRaises(RuntimeError):
            self.call("download_async",handle="b",stream="s",bytes=4)
        self.assertEqual(self.t.used,4)
        with self.assertRaises(RuntimeError): self.t.close()
