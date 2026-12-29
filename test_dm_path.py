from collections import deque
from types import SimpleNamespace
import unittest

from bot import Runner
from core import path_reply

SELF='ab'*32
PEER='12'*32


class DMPathTests(unittest.TestCase):
    def setUp(self):
        self.runner=Runner.__new__(Runner)
        self.runner.rx_logs=deque()
        self.dm={'_dm_sender':PEER,'path_len':2,'path_hash_mode':1,'SNR':4}

    def log(self,path='aabbccdd',mode=1,header=9,prefix='ab12',snr=4):
        scope=bytes(4) if header&3==0 else b''
        packet=bytes([header])+scope+bytes([mode*64+2])+bytes.fromhex(path+prefix)+bytes(18)
        self.runner.receive_rx_log(SimpleNamespace(payload={'payload':packet.hex(),'snr':snr}))

    def test_flood_and_independent_return_path(self):
        self.log(header=8)
        self.log(prefix='ff12')
        self.log(prefix='abff')
        self.log(header=10)
        self.log(header=13)
        self.log(snr=5)
        self.runner.attach_dm_path(self.dm,SELF)
        contacts={PEER:dict(out_path_len=1,out_path_hash_mode=0,out_path='ef'),
                  'aabb'+'00'*30:dict(type=2,adv_name='West')}
        rx,tx=path_reply([],self.dm,contacts).split('TX learned')
        self.assertIn('West/aabb',rx)
        self.assertIn('/ccdd',rx)
        self.assertIn('/ef',tx)
        self.assertNotIn('aabb',tx)
        self.runner.attach_dm_path(self.dm,SELF)
        self.assertNotIn('path',self.dm)

    def test_widths(self):
        for mode in range(3):
            path='00'*(mode+1)+'bb'*(mode+1)
            self.log(path,mode)
            self.dm['path_hash_mode']=mode
            self.runner.attach_dm_path(self.dm,SELF)
            self.assertEqual(self.dm['path'],path)

    def test_ambiguous_or_stale(self):
        self.log()
        self.log('11223344')
        self.runner.attach_dm_path(self.dm,SELF)
        self.assertIn('RX flood (2 hops) hashes unavailable',path_reply([],self.dm,{}))
        self.runner.rx_logs=deque([(0,self.runner.rx_logs[-1][1].copy())])
        self.runner.rx_logs[0][1].pop('_dm_used')
        self.runner.attach_dm_path(self.dm,SELF)
        self.assertNotIn('path',self.dm)

    def test_direct_and_missing_routes(self):
        self.dm.update(path_len=255,path_hash_mode=-1)
        self.assertEqual(path_reply([],self.dm,{PEER:{'out_path_len':-1}}),
                         'RX: direct routed\nTX: unknown (flood fallback)')
        self.dm.update(path_len=0,_tx_unavailable=True)
        self.assertEqual(path_reply([],self.dm,{}),'RX flood (0 hops)\nTX: route lookup unavailable')
        self.assertEqual(path_reply(['aabb'],self.dm,{}),path_reply(['aabb'],{},{}))
