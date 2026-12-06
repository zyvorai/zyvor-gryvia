"""CPU-only regression tests. A fake kubectl never contacts a cluster."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
FAKE = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
while args and args[0].startswith('-'):
    flag = args.pop(0)
    if flag in ('--context', '-n'):
        args.pop(0)
with open(os.environ['FAKE_CALLS'], 'a') as f:
    f.write(json.dumps(args) + '\\n')
verb = args[0]
if verb == 'create' and args[1] == '-f':
    obj = json.load(sys.stdin)
    with open(os.environ['FAKE_MANIFESTS'], 'a') as f:
        f.write(json.dumps(obj) + '\\n')
    if os.environ.get('FAKE_FAIL') == 'create':
        sys.exit(1)
elif verb == 'wait' and os.environ.get('FAKE_FAIL') == 'wait':
    sys.exit(1)
elif verb == 'delete' and os.environ.get('FAKE_FAIL') == 'delete':
    sys.exit(1)
elif verb == 'create' and args[1] == 'configmap' and os.environ.get('FAKE_FAIL') == 'configmap':
    sys.exit(1)
elif verb == 'get' and args[1] == 'pod' and any('jsonpath' in x for x in args):
    print('Failed' if os.environ.get('FAKE_FAIL') == 'pod' else 'Succeeded')
elif verb == 'get' and args[1] == 'resourceclaim':
    print(json.dumps({'status': {'allocation': {'devices': {'results': [] if os.environ.get('FAKE_FAIL') == 'allocation' else [{'device':'fake'}]}}}}))
else:
    print('{}')
"""

class LabTests(unittest.TestCase):
    def run_lab(self, script='run.sh', **overrides):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / 'kubectl'
            fake.write_text(FAKE)
            fake.chmod(0o755)
            env = {k:v for k,v in os.environ.items() if not k.startswith(('GPU_', 'FAKE_'))}
            env.update(PATH=str(root)+os.pathsep+os.environ['PATH'], GPU_LAB_CONTEXT='fake',
                       GPU_LAB_NAMESPACE='fake', GPU_DRA_CLASS='gpu.example.com',
                       GPU_LAB_OUTPUT=str(root/'out'), FAKE_CALLS=str(root/'calls'),
                       FAKE_MANIFESTS=str(root/'manifests'))
            env.update(overrides)
            result = subprocess.run(['bash', str(ROOT/script)], env=env, capture_output=True, text=True, timeout=20)
            def read(name):
                path = root/name
                return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
            return result, read('calls'), read('manifests')

    def test_cuda(self):
        r,c,m = self.run_lab()
        self.assertEqual(r.returncode,0,r.stderr)
        spec=m[0]['spec']['template']['spec']
        self.assertEqual(spec['containers'][0]['resources']['limits'], {'nvidia.com/gpu':1})
        self.assertFalse(spec['automountServiceAccountToken'])
        self.assertEqual([x[1] for x in c if x[0]=='delete'], ['job','configmap'])

    def test_modes(self):
        for mode, count, command in [('nccl','2','torchrun'),('power','1','python')]:
            with self.subTest(mode=mode):
                r,_,m=self.run_lab(GPU_LAB_MODE=mode,GPU_COUNT=count)
                self.assertEqual(r.returncode,0,r.stderr)
                self.assertEqual(m[0]['spec']['template']['spec']['containers'][0]['command'][0],command)

    def test_invalid(self):
        for env in [{'GPU_COUNT':'0'},{'GPU_RESOURCE':'invalid'},{'GPU_LAB_MODE':'nccl'}]:
            r,c,_=self.run_lab(**env)
            self.assertNotEqual(r.returncode,0)
            self.assertEqual(c,[])

    def test_cleanup_failures(self):
        for failure, expected in [('wait',['job','configmap']),('delete',['job','configmap']),
                                  ('create',['configmap']),('configmap',[])]:
            with self.subTest(failure=failure):
                r,c,_=self.run_lab(FAKE_FAIL=failure)
                self.assertNotEqual(r.returncode,0)
                self.assertEqual([x[1] for x in c if x[0]=='delete'],expected)

    def test_dra(self):
        r,c,m=self.run_lab('dra.sh')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual([x['kind'] for x in m],['ResourceClaim','Pod'])
        self.assertEqual(m[1]['spec']['containers'][0]['resources']['claims'],[{'name':'gpu'}])
        self.assertEqual([x[1] for x in c if x[0]=='delete'],['pod','resourceclaim','configmap'])

    def test_dra_failure(self):
        for failure in ('allocation','pod'):
            r,c,_=self.run_lab('dra.sh',FAKE_FAIL=failure)
            self.assertNotEqual(r.returncode,0)
            self.assertEqual([x[1] for x in c if x[0]=='delete'],['pod','resourceclaim','configmap'])

if __name__ == '__main__':
    unittest.main()
