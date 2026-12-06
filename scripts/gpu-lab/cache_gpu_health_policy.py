"""Conservative scheduling gate for fresh GPU health telemetry."""
import math
def evaluate(sample,now,max_age=30,max_temp=85):
    reasons=[]
    try:
        age=now-sample["timestamp"];temp=sample["temperature"]
        if not math.isfinite(age) or not 0<=age<=max_age:reasons.append("stale")
        if not math.isfinite(temp) or temp>=max_temp:reasons.append("temperature")
        for key in ("uncorrectable_ecc_delta","xid_delta"):
            v=sample[key]
            if type(v) is not int or v!=0:reasons.append(key)
    except (KeyError,TypeError,ValueError):reasons.append("invalid telemetry")
    return {"eligible":not reasons,"reasons":reasons}
