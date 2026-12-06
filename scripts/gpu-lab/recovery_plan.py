"""Pure recovery policy; does not mutate workloads."""
import math

def plan(job, now):
    if type(now) not in (int,float) or not math.isfinite(now):
        raise ValueError("invalid time")
    if job.get("failed") is not True or job.get("owner_confirmed") is not True:
        return "hold"
    attempts=job.get("attempts")
    limit=job.get("max_attempts")
    if type(attempts) is not int or type(limit) is not int or not 0<=attempts<limit:
        return "hold"
    checkpoint=job.get("checkpoint") or {}
    if checkpoint.get("verified") is not True or checkpoint.get("job_uid")!=job.get("uid") or not job.get("uid"):
        return "hold"
    ts=checkpoint.get("timestamp")
    if type(ts) not in (int,float) or not math.isfinite(ts) or not 0<=now-ts<=3600:
        return "hold"
    if job.get("previous_instance_fenced") is not True:
        return "hold"
    return "restore_review"
