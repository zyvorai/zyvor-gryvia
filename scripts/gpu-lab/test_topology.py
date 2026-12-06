import pathlib
import tempfile
import unittest
from topology import discover,recommend

class TopologyTest(unittest.TestCase):
    def test_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            def pci(name,vendor,kind,node):
                p=root/"bus/pci/devices"/name
                p.mkdir(parents=True)
                for k,v in {"vendor":vendor,"class":kind,"numa_node":node,"device":"0x1234"}.items():
                    (p/k).write_text(v)
                return p
            pci("0000:01:00.0","0x10de","0x030200","0")
            pci("0000:02:00.0","0x1002","0x030000","-1")
            nic=pci("0000:03:00.0","0x15b3","0x020000","0")
            rdma=root/"class/infiniband/mlx5_0"
            rdma.mkdir(parents=True)
            (rdma/"device").symlink_to(nic)
            report=discover(root)
            self.assertEqual([x["vendor"] for x in report["accelerators"]],["nvidia","amd"])
            self.assertEqual(recommend(report)[0]["same_numa_rdma"],["mlx5_0"])
            self.assertEqual(recommend(report)[1]["same_numa_rdma"],[])
if __name__=="__main__":
    unittest.main()
