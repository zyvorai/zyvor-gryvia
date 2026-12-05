"""Conservative placement of workloads on Kubernetes GPU resources."""
from dataclasses import dataclass
import re

RESOURCE = re.compile(r'^(?:nvidia\.com/(?:gpu|mig-[a-z0-9.-]+)|amd\.com/gpu|gpu\.intel\.com/i915)$')


def positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('expected positive integer')
    return value


@dataclass(frozen=True)
class Pool:
    cluster: str
    node: str
    resource: str
    available: int
    memory_mib: int
    isolation: str
    rate: int
    watts: int
    observed: int
    ready: bool = True


@dataclass(frozen=True)
class Request:
    count: int
    memory_mib: int
    max_rate: int
    isolated: bool = True
    cluster: str = ''


def plan(pools, request, now, max_age=30):
    """Return a ranked candidate, never a lease or a hardware guarantee."""
    positive(request.count)
    positive(request.memory_mib)
    positive(max_age)
    if type(now) is not int or type(request.max_rate) is not int or request.max_rate < 0:
        raise ValueError('invalid time or price')
    seen = set()
    candidates = []
    for p in pools:
        key = (p.cluster, p.node, p.resource)
        if key in seen:
            raise ValueError('duplicate pool observation')
        seen.add(key)
        if not p.cluster or not p.node or not RESOURCE.fullmatch(p.resource):
            continue
        if any(type(x) is not int or x < 0 for x in (p.available,p.memory_mib,p.rate,p.watts,p.observed)):
            continue
        if not p.ready or not 0 <= now-p.observed <= max_age:
            continue
        if request.cluster and request.cluster != p.cluster:
            continue
        if p.isolation not in ('dedicated','mig','shared'):
            continue
        if p.isolation == 'mig' and not p.resource.startswith('nvidia.com/mig-'):
            continue
        if p.resource.startswith('nvidia.com/mig-') and p.isolation != 'mig':
            continue
        if request.isolated and p.isolation not in ('dedicated','mig'):
            continue
        if p.available < request.count or p.memory_mib < request.memory_mib:
            continue
        cost = p.rate * request.count
        if cost > request.max_rate:
            continue
        candidates.append((cost,p.watts*request.count,p.available-request.count,key,p))
    if not candidates:
        return None
    return min(candidates, key=lambda x:x[:4])[-1]


def job_resources(pool, request):
    """Container resource requirements; actual allocation is Kubernetes' responsibility."""
    if not RESOURCE.fullmatch(pool.resource) or request.count > pool.available:
        raise ValueError('invalid resource or capacity')
    positive(request.count)
    if request.isolated and pool.isolation not in ('dedicated','mig'):
        raise ValueError('isolation unavailable')
    return {'requests': {pool.resource: request.count}, 'limits': {pool.resource: request.count}}
