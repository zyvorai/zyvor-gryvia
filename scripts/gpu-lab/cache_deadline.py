"""Deadline-aware admission and ordering."""
import math
def rank(jobs,now):
    if not math.isfinite(now):raise ValueError("invalid clock")
    rows=[]
    for j in jobs:
        d=j["deadline"];duration=j["duration"]
        if not math.isfinite(d) or not math.isfinite(duration) or duration<0:raise ValueError("invalid job")
        if now+duration<=d:rows.append((d-now-duration,-j["priority"],j["id"]))
    return [r[2] for r in sorted(rows)]
