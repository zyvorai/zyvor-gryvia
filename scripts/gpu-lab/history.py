"""Local SQLite GPU evidence history, with idempotent observation ingestion."""
import datetime
import json
import math
import sqlite3

def ingest(db, passport):
    if passport.get("schema") != "gryvia.gpu-passport/v1":
        raise ValueError("unsupported schema")
    stamp = datetime.datetime.fromisoformat(passport["observed_at"])
    if stamp.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    stamp = stamp.astimezone(datetime.timezone.utc).isoformat()
    rows = []
    seen = set()
    for device in passport["devices"]:
        uuid = device["uuid"]
        if not uuid.startswith("GPU-") or uuid in seen:
            raise ValueError("invalid or duplicate GPU")
        seen.add(uuid)
        rows.append((uuid, stamp, json.dumps(device, sort_keys=True, allow_nan=False)))
    if not rows:
        raise ValueError("empty observation")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS gpu_history (uuid TEXT, observed TEXT, evidence TEXT NOT NULL, PRIMARY KEY(uuid, observed))")
        for row in rows:
            old = db.execute("SELECT evidence FROM gpu_history WHERE uuid=? AND observed=?", row[:2]).fetchone()
            if old and old[0] != row[2]:
                raise ValueError("conflicting observation")
            db.execute("INSERT OR IGNORE INTO gpu_history VALUES (?, ?, ?)", row)

def trends(db, uuid, limit=20):
    if not isinstance(limit, int) or not 2 <= limit <= 1000:
        raise ValueError("invalid sample limit")
    records = [json.loads(r[0]) for r in db.execute(
        "SELECT evidence FROM gpu_history WHERE uuid=? ORDER BY observed DESC LIMIT ?", (uuid, limit))]
    def values(field):
        return [r[field] for r in records if isinstance(r.get(field), (int, float))
                and not isinstance(r[field], bool) and math.isfinite(r[field]) and r[field] >= 0]
    temperatures = values("temperature.gpu")
    ecc = values("ecc.errors.uncorrected.volatile.total")
    return {"uuid": uuid, "samples": len(records),
            "peak_temperature": max(temperatures, default=None),
            "temperature_delta": temperatures[0]-temperatures[-1] if len(temperatures)>1 else None,
            "ecc_counter_increased": ecc[0]>ecc[-1] if len(ecc)>1 else None,
            "ecc_counter_reset_possible": any(a<b for a,b in zip(ecc,ecc[1:])),
            "predictive_model": False}
