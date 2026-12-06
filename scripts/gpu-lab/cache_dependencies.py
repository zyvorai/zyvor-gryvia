"""Dependency readiness with cycle detection."""
def ready(graph,completed):
    done=set(completed);remaining={k:set(v) for k,v in graph.items()}
    if any(v-set(graph)-done for v in remaining.values()):raise ValueError("unknown dependency")
    resolved=set(done)
    while True:
        step={k for k,v in remaining.items() if k not in resolved and v<=resolved}
        if not step:break
        resolved.update(step)
    if set(graph)-resolved:raise ValueError("dependency cycle")
    return sorted(k for k,v in remaining.items() if k not in done and v<=done)
