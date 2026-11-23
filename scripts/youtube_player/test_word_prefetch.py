"""The foreground must only reuse words from the exact same source audio."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

from speech_words import WordClock


class PrefetchTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.clock=WordClock()
        self.addCleanup(self.clock.close)
        self.unit=dict(start_s=0,end_s=1,source_text='hello')
        self.clock._request=Mock(return_value=[[0.,1.,'hello']])
        (self.folder/'0.vocals.wav').touch()

    def prepare(self,stops=()):
        self.clock.prefetch(self.folder,self.unit,stops)
        self.clock.future.result(timeout=2)
        self.assertFalse((self.folder/'0.words-v1.json').exists())

    def test_early_words_are_only_published_when_the_speaker_block_is_ready(self):
        self.prepare()
        self.assertIsNone(self.clock.timing(self.folder,self.unit))
        (self.folder/'0.json').touch()
        self.assertEqual(self.clock.timing(self.folder,self.unit),(0.,1.,None))
        self.clock._request.assert_called_once()
        self.assertTrue(self.clock.used[0]['prefetched'])

    def test_new_neighbour_invalidates_an_early_result(self):
        self.prepare()
        (self.folder/'1.vocals.wav').touch()
        (self.folder/'0.json').touch()
        self.clock.timing(self.folder,self.unit)
        self.assertEqual(self.clock._request.call_count,2)
        self.assertTrue(self.clock._request.call_args.args[0][-1])
        self.assertFalse(self.clock.used[0]['prefetched'])

    def test_replaced_vocals_invalidate_an_early_result(self):
        self.prepare()
        (self.folder/'0.vocals.wav').write_bytes(b'replacement')
        (self.folder/'0.json').touch()
        self.clock.timing(self.folder,self.unit)
        self.assertFalse(self.clock.used[0]['prefetched'])

    def test_superseded_preview_stays_idle(self):
        stopped=self.folder/'stop'
        stopped.touch()
        self.prepare((stopped,))
        self.clock._request.assert_not_called()

    def test_switching_videos_discards_in_flight_work_from_the_old_video(self):
        started,release=Event(),Event()
        other=self.folder/'other'
        other.mkdir()
        (other/'0.vocals.wav').touch()
        def transcribe(message):
            started.set()
            if not release.wait(2):raise TimeoutError
            return [[0.,1.,'hello']]
        self.clock._request.side_effect=transcribe
        self.clock.prefetch(self.folder,self.unit,())
        self.assertTrue(started.wait(2))
        self.clock.prefetch(other,self.unit,())
        release.set()
        self.clock.future.result(timeout=2)
        self.assertEqual([key[0] for key in self.clock.prepared],[other])
        self.assertFalse((self.folder/'0.words-v1.json').exists())

    def test_gpu_failure_retries_this_request_on_cpu(self):
        self.clock.device='cuda'
        self.clock.finish_warm=Mock()
        self.clock.process=Mock()
        self.clock._stop_process=Mock()
        self.clock._receive=Mock(side_effect=[False,[[0.,1.,'hello']]])
        rows=WordClock._request(self.clock,['one block'])
        self.assertEqual(rows,[[0.,1.,'hello']])
        self.assertEqual(self.clock.device,'cpu')
