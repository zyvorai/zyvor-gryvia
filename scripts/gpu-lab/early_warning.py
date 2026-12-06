"""Explainable early-warning heuristics, not calibrated failure probabilities."""
import math
import statistics

def assess(samples, now, *, max_age=300, max_gap=60, thermal_limit=85):
    def valid(x):
        return type(x) in (int,float) and math.isfinite(x) and x>=0
    if not all(valid(x) for x in (now,max_age,max_gap,thermal_limit)) or min(max_age,max_gap,thermal_limit)<=0:
        raise ValueError("invalid thresholds")
    def unknown(reason):
        return {"state":"unknown","reason":reason,"failure_probability":None}
    if len(samples)<5:
        return unknown("insufficient samples")
    rows=samples[-60:]
    fields=("timestamp","temperature_c","corrected_ecc","uncorrected_ecc")
    if not all(valid(s.get(k)) for s in rows for k in fields):
        return unknown("invalid telemetry")
    times=[s["timestamp"] for s in rows]
    if times[-1]>now or now-times[-1]>max_age or any(not 0<b-a<=max_gap for a,b in zip(times,times[1:])):
        return unknown("stale or discontinuous telemetry")
    slopes=[(b["temperature_c"]-a["temperature_c"])/(b["timestamp"]-a["timestamp"])*60
            for i,a in enumerate(rows) for b in rows[i+1:]]
    slope=statistics.median(slopes)
    signals=[]
    reset=False
    for key in ("corrected_ecc","uncorrected_ecc"):
        delta=[b[key]-a[key] for a,b in zip(rows,rows[1:])]
        if any(d<0 for d in delta):
            reset=True
        if any(d>0 for d in delta):
            signals.append(key+"_increasing")
    if rows[-1]["temperature_c"]>=thermal_limit:
        signals.append("thermal_limit")
    elif slope>0 and rows[-1]["temperature_c"]+slope*5>=thermal_limit:
        signals.append("thermal_projection")
    state="review" if signals else ("unknown" if reset else "no_signal")
    return {"state":state,"signals":signals,"counter_reset":reset,
            "thermal_c_per_minute":slope,"failure_probability":None}
