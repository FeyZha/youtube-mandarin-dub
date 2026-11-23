import base64
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace

from ego_companion import Companion


class OpeningPrefixTests(unittest.TestCase):
    def test_larger_packets_remain_usable_after_first_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = SimpleNamespace(base=Path(tmp), job='test', video='exampleID01', start=0,
                                      stop=threading.Event(), scene=SimpleNamespace(blocks={}))
            companion = Companion.__new__(Companion)
            companion.master = SimpleNamespace(session=session)
            def post(size):
                packet = bytes.fromhex('1a45dfa3') + bytes(size - 4)
                companion.handle('/opening', dict(job=session.job, video=session.video,
                                 data=base64.b64encode(packet).decode()))
                return (session.base / 'browser-opening.webm').stat().st_size
            self.assertEqual(post(64), 64)
            session.scene.blocks[0] = True
            self.assertEqual(post(128), 128)
            self.assertEqual(post(64), 128)
            session.scene.blocks[1] = True
            self.assertEqual(post(192), 192)
            session.scene.blocks[2] = True
            self.assertEqual(post(256), 192)
