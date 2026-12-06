import unittest
from native_cuda import NativeEngine
from test_native_cuda import Fake

class Driver(Fake):
    def __init__(self):
        super().__init__()
        self.synced=[]
    def stream_create(self): return object()
    def stream_sync(self,s): self.synced.append(s)
    def stream_destroy(self,s): pass
    def event_create(self): return object()
    def event_record(self,e,s): pass
    def event_sync(self,e): pass
    def event_destroy(self,e): pass
    def event_elapsed(self,a,b): return 1.25

class StreamsTest(unittest.TestCase):
    def setUp(self): self.e=NativeEngine(Driver(),64)
    def call(self,op,**kw): return self.e.execute(dict(kw,op=op))
    def test_lifecycle(self):
        s=self.call("stream_create")["handle"]
        a=self.call("event_create")["handle"]
        b=self.call("event_create")["handle"]
        with self.assertRaises(ValueError): self.call("event_elapsed",start=a,end=b)
        self.call("event_record",handle=a,stream=s)
        self.call("event_record",handle=b,stream=s)
        self.assertEqual(self.call("event_elapsed",start=a,end=b)["milliseconds"],1.25)
        self.call("event_destroy",handle=a)
        self.call("event_destroy",handle=b)
        self.call("stream_destroy",handle=s)
        with self.assertRaises(KeyError): self.call("stream_sync",handle=s)
    def test_limits(self):
        for _ in range(64): self.call("stream_create")
        with self.assertRaises(ValueError): self.call("stream_create")
        for _ in range(256): self.call("event_create")
        with self.assertRaises(ValueError): self.call("event_create")
    def test_invalid_stream(self):
        a=self.call("event_create")["handle"]
        with self.assertRaises(KeyError): self.call("event_record",handle=a,stream="missing")
    def test_close(self):
        self.call("stream_create")
        self.call("event_create")
        self.e.close()
        self.assertFalse(self.e.streams)
        self.assertFalse(self.e.events)
        with self.assertRaises(RuntimeError): self.call("status")
