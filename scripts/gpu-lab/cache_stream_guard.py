"""Hold admission capacity for the entire streaming iterator lifetime."""
from contextlib import contextmanager,closing
from cache_gateway_guard import Rejected
import time
def wrap(upstream,capacity,metrics,allowed):
    @contextmanager
    def open_stream(tenant,body):
        start=time.monotonic();status=500
        try:
            if not allowed(tenant,body["model"]):status=403;raise Rejected("model forbidden")
            with capacity.acquire(tenant) as ok:
                if not ok:status=429;raise Rejected("capacity exhausted",429)
                with closing(upstream(tenant,body)) as stream:
                    yield stream
                    status=200
        finally:metrics.observe(status,time.monotonic()-start)
    return open_stream
