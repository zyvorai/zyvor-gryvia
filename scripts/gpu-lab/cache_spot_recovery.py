"""Interruption response planning."""
def action(seconds_remaining,checkpoint_seconds,verified,restart_safe):
    if min(seconds_remaining,checkpoint_seconds)<0:raise ValueError("invalid duration")
    if restart_safe is not True:return "operator_review"
    if seconds_remaining>checkpoint_seconds:return "checkpoint_then_requeue"
    return "restore_then_requeue" if verified is True else "restart_then_requeue"
