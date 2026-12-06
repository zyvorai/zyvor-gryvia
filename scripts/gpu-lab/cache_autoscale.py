"""Advisory replica sizing with hysteresis and cooldown."""
import math
def recommend(*,queued,active,current,slots,minimum=1,maximum=64,target=.75,elapsed=60,cooldown=60):
    if any(type(v) is not int or v<0 for v in (queued,active,current,slots,minimum,maximum)) or not 1<=slots or not minimum<=current<=maximum or not 0<target<=1 or not math.isfinite(elapsed) or not math.isfinite(cooldown) or min(elapsed,cooldown)<0:raise ValueError("invalid inputs")
    desired=max(minimum,min(maximum,math.ceil((queued+active)/(slots*target))))
    if elapsed<cooldown:return current
    if desired<current and (queued or active>max(0,current-1)*slots*target*.8):return current
    return desired
