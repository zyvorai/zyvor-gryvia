"""Conservative node remediation recommendations."""
def decide(node):
    if node.get("telemetry_fresh") is not True:return "hold"
    if node.get("healthy") is True:return "review_unquarantine" if node.get("quarantined") else "keep"
    if node.get("quarantined") is not True:return "quarantine"
    if node.get("drained") is True and node.get("approved") is True and node.get("active_contexts")==0:return "repair_eligible"
    return "drain_review"
