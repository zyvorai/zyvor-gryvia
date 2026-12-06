"""Identify expired reservations; active workloads require reconciliation."""
def expired(rows,now):
    return sorted(r["id"] for r in rows if r["expires_at"]<=now and r.get("active") is False)
