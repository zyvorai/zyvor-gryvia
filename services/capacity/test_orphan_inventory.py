import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from capacity import Capacity
from orphan_inventory import aws_orphans

ACCOUNT='123456789012'
REGION='us-east-1'


class Fake:
    meta=SimpleNamespace(region_name=REGION)
    def __init__(self,instances):
        self.instances=instances
    def get_caller_identity(self):return {'Account':ACCOUNT}
    def describe_instances(self,**kw):
        return {'Reservations':[{'OwnerId':ACCOUNT,'Instances':self.instances}]}


def instance(id,tag,client=None):
    return dict(InstanceId=id,State={'Name':'running'},ClientToken=tag if client is None else client,
                Tags=[{'Key':'gryvia:managed','Value':'true'},{'Key':'gryvia:command','Value':tag}])


class InventoryTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Capacity(Path(tmp.name)/'db')
    def scan(self,rows):
        fake=Fake(rows)
        return aws_orphans(self.store,account=ACCOUNT,region=REGION,clients={'sts':fake,'ec2':fake})
    def test_unknown_and_conflicting_tags(self):
        rows=[instance('i-12345678','a'*64),instance('i-12345679','b'*64,'wrong')]
        result=self.scan(rows)
        self.assertTrue(result['advisory_only'])
        self.assertEqual([r['classification'] for r in result['resources']],['untracked_candidate','identity_conflict'])
    def test_duplicate_tokens_not_adopted(self):
        result=self.scan([instance('i-12345678','a'*64),instance('i-12345679','a'*64)])
        self.assertTrue(all(r['classification']=='identity_conflict' for r in result['resources']))
    def test_unseen_attempt_never_absence(self):
        with self.store.tx() as c:
            c.execute('CREATE TABLE aws_launch(token TEXT,account TEXT,region TEXT,spec TEXT,instance TEXT,attempted INTEGER)')
            c.execute('INSERT INTO aws_launch VALUES (?,?,?,?,?,?)',('c'*64,ACCOUNT,REGION,'{}',None,1))
        self.assertEqual(self.scan([])['unresolved'][0]['classification'],'attempted_not_visible_unknown')


if __name__=='__main__':unittest.main()
