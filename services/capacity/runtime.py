"""Runtime preflight and safe Kubernetes Job rendering.

Only trusted operators may choose images, namespaces and observed inventory.
No GPU driver changes, shell execution, VM attachment or CUDA forwarding.
"""
import re

DNS=re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
RESOURCE=re.compile(r'^(?:nvidia\.com/(?:gpu|mig-[a-z0-9.-]+)|amd\.com/gpu|gpu\.intel\.com/i915)$')
NODE=re.compile(r'^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$')
IMAGE=re.compile(r'^[a-zA-Z0-9._:/-]+@sha256:[0-9a-f]{64}$')


def render_job(namespace, job, image, node, resource, count, command, timeout=3600):
    if not all(isinstance(x,str) and DNS.fullmatch(x) for x in (namespace,job)):
        raise ValueError('invalid namespace or job')
    if not isinstance(node,str) or not NODE.fullmatch(node):
        raise ValueError('invalid node')
    if not isinstance(image,str) or not IMAGE.fullmatch(image):
        raise ValueError('operator-approved digest-pinned image required')
    if not isinstance(resource,str) or not RESOURCE.fullmatch(resource):
        raise ValueError('unsupported device resource')
    if type(count) is not int or not 1<=count<=128 or type(timeout) is not int or not 1<=timeout<=86400:
        raise ValueError('invalid capacity or timeout')
    if not isinstance(command,list) or not command or len(command)>64 or any(not isinstance(x,str) or not x or len(x)>4096 for x in command):
        raise ValueError('invalid command')
    return {'apiVersion':'batch/v1','kind':'Job','metadata':{'name':job,'namespace':namespace},
            'spec':{'backoffLimit':0,'activeDeadlineSeconds':timeout,'ttlSecondsAfterFinished':3600,
                    'template':{'metadata':{'labels':{'app.kubernetes.io/managed-by':'gryvia'}},
                    'spec':{'restartPolicy':'Never','automountServiceAccountToken':False,
                    'nodeSelector':{'kubernetes.io/hostname':node},
                    'securityContext':{'runAsNonRoot':True,'seccompProfile':{'type':'RuntimeDefault'}},
                    'containers':[{'name':'workload','image':image,'command':command,
                      'securityContext':{'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}},
                      'resources':{'requests':{resource:count},'limits':{resource:count}}}]}}}}


def memory_admission(physical_mib, reserved_mib, observed_mib, requested_mib, headroom_mib):
    """Conservative decision: never overcommit physical memory.

    Reserved and observed may describe overlapping usage, so use their maximum.
    Caller must serialize admission and reconcile the device's actual state.
    """
    values=(physical_mib,reserved_mib,observed_mib,requested_mib,headroom_mib)
    if any(type(x) is not int or x<0 for x in values) or not physical_mib or not requested_mib:
        raise ValueError('invalid memory')
    free=max(0,physical_mib-max(reserved_mib,observed_mib)-headroom_mib)
    return {'admit':requested_mib<=free,'free_mib':free,
            'deficit_mib':max(0,requested_mib-free)}
