"""Advisory SLA escalation with cooldown."""
def action(report,now,last_action,cooldown,capacity):
    if cooldown<0:raise ValueError("invalid cooldown")
    if report.get("violation") is not True:return "keep"
    if last_action is not None and now-last_action<cooldown:return "cooldown"
    return "scale_review" if capacity else "capacity_escalation"
