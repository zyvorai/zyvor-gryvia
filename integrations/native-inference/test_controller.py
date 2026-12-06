import unittest
from controller import run

class Stop:
    def __init__(self,n):self.n=n;self.waits=[]
    def is_set(self):return len(self.waits)>=self.n
    def wait(self,delay):self.waits.append(delay)

class ControllerTests(unittest.TestCase):
    def test_backoff_and_recovery(self):
        stop=Stop(4)
        calls=[]
        def apply(config):
            calls.append(config)
            if len(calls)<3:raise RuntimeError("failure")
        run(lambda:{"name":"demo"},apply,stop,5,12)
        self.assertEqual(stop.waits,[10,12,5,5])
        self.assertEqual(len(calls),4)
    def test_invalid_interval(self):
        with self.assertRaises(ValueError):
            run(lambda:{},lambda _:None,Stop(1),0)
