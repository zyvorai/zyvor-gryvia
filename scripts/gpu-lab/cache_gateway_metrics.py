"""Bounded-cardinality Prometheus request metrics."""
import math
from threading import Lock
class Metrics:
    def __init__(self):
        self.lock=Lock();self.rows={k:[0,0.] for k in ("2xx","4xx","5xx")}
    def observe(self,status,seconds):
        if type(status) is not int or not 200<=status<600 or not math.isfinite(seconds) or seconds<0:raise ValueError("invalid observation")
        key=str(status//100)+"xx"
        if key not in self.rows:return
        with self.lock:self.rows[key][0]+=1;self.rows[key][1]+=seconds
    def render(self):
        with self.lock:
            lines=["# TYPE gryvia_gateway_requests_total counter","# TYPE gryvia_gateway_duration_seconds_sum counter"]
            for key,(count,total) in self.rows.items():
                lines.extend([f'gryvia_gateway_requests_total{{status="{key}"}} {count}',f'gryvia_gateway_duration_seconds_sum{{status="{key}"}} {total}'])
            return "\n".join(lines)+"\n"
