"""Atomic local tenant budget reservations in integer minor currency units."""
from threading import Lock
class Budget:
    def __init__(self,limit):
        if type(limit) is not int or limit<0:raise ValueError("invalid limit")
        self.limit=limit;self.spent=0;self.pending={};self.lock=Lock()
    def reserve(self,job,amount):
        if type(amount) is not int or amount<=0:raise ValueError("invalid amount")
        with self.lock:
            if job in self.pending:return self.pending[job]==amount
            if self.spent+sum(self.pending.values())+amount>self.limit:return False
            self.pending[job]=amount;return True
    def settle(self,job,actual):
        with self.lock:
            if type(actual) is not int or not 0<=actual<=self.pending[job]:raise ValueError("invalid settlement")
            del self.pending[job];self.spent+=actual
    def cancel(self,job):
        with self.lock:self.pending.pop(job,None)
