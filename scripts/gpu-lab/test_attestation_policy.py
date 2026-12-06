import unittest
import hmac
import json
from attestation_policy import admit

class AttestationTests(unittest.TestCase):
    def setUp(self):
        self.key=b"x"*32
        self.used=set()
        self.claims=dict(schema="gryvia.verifier-claims/v1",nonce="n",gpu_uuid="GPU-a",audience="cluster-a",issued_at=10,expires_at=50,verified=True,debug_enabled=False,confidential_mode=True,measurement="approved")
    def consume(self,n):
        if n in self.used:return False
        self.used.add(n)
        return True
    def check(self,now=20,signature=None):
        payload=json.dumps(self.claims).encode()
        return admit(payload,signature if signature is not None else hmac.digest(self.key,payload,"sha256"),self.key,nonce="n",gpu_uuid="GPU-a",audience="cluster-a",now=now,allowed_measurements={"approved"},consume_nonce=self.consume)
    def test_replay(self):
        self.assertTrue(self.check())
        self.assertFalse(self.check())
    def test_invalid(self):
        self.assertFalse(self.check(signature=b"invalid"))
        self.assertFalse(self.check(now=50))
        for field,value in (("debug_enabled",True),("measurement","unknown"),("audience","other"),("gpu_uuid","GPU-b")):
            original=self.claims[field]
            self.claims[field]=value
            self.assertFalse(self.check())
            self.claims[field]=original
        self.assertTrue(self.check())
if __name__=="__main__":
    unittest.main()
