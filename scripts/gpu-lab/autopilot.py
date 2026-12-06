"""Advisory remediation decisions. Never executes node or GPU operations."""
import math

def decide(samples, now, *, max_age=120, thermal_limit=85, min_samples=3,
           active_jobs=0, checkpoint_ready=False, disruption_allowed=False):
    def valid(x):
        return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>=0
    if not all(valid(x) for x in (now,max_age,thermal_limit)) or max_age==0 or not 0<thermal_limit<=120:
        raise ValueError("invalid policy")
    if type(min_samples) is not int or min_samples<2 or type(active_jobs) is not int or active_jobs<0:
        raise ValueError("invalid counts")
    def result(action,reason):
        return {"action":action,"reason":reason,"executed":False}
    if len(samples)<min_samples:
        return result("observe","insufficient evidence")
    recent=samples[-min_samples:]
    times=[s.get("timestamp") for s in recent]
    if not all(valid(t) for t in times) or any(b<=a for a,b in zip(times,times[1:])):
        return result("observe","invalid sample order")
    if times[-1]>now or now-times[0]>max_age:
        return result("observe","stale or future evidence")
    if not all(valid(s.get("temperature_c")) and valid(s.get("uncorrected_ecc")) for s in recent):
        return result("observe","incomplete telemetry")
    thermal=all(s["temperature_c"]>=thermal_limit for s in recent)
    ecc=recent[-1]["uncorrected_ecc"]>0
    if not thermal and not ecc:
        return result("observe","no persistent thermal or current ECC signal")
    if disruption_allowed is not True:
        return result("recommend_cordon","disruption approval required")
    if active_jobs and checkpoint_ready is not True:
        return result("recommend_checkpoint","active jobs lack checkpoint readiness")
    return result("recommend_drain","health signal and disruption prerequisites satisfied")
