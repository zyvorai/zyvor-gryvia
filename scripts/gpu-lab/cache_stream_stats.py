"""Bounded aggregate timing for streamed chunks (not necessarily tokens)."""
import time
class Timing:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.start=clock();self.first=None;self.last=None;self.count=0;self.gap_sum=0.;self.gap_max=0.
    def chunk(self):
        now=self.clock()
        if self.first is None:self.first=now
        if self.last is not None:
            gap=max(0.,now-self.last);self.gap_sum+=gap;self.gap_max=max(self.gap_max,gap)
        self.last=now;self.count+=1
    def snapshot(self):
        return {"chunks":self.count,"first_chunk_seconds":None if self.first is None else self.first-self.start,"mean_gap_seconds":self.gap_sum/max(1,self.count-1),"max_gap_seconds":self.gap_max}
