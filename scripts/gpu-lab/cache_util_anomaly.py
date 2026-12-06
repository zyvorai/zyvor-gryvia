"""Robust utilization anomaly detection using median absolute deviation."""
import math,statistics
def detect(history,current,threshold=6):
    if len(history)<5 or not math.isfinite(threshold) or threshold<=0 or any(not math.isfinite(v) or not 0<=v<=100 for v in [*history,current]):raise ValueError("invalid samples")
    center=statistics.median(history);mad=statistics.median(abs(v-center) for v in history)
    score=abs(current-center)/max(1,1.4826*mad)
    return {"score":score,"anomaly":score>=threshold}
