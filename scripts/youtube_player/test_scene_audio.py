import unittest
import sys
import wave
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from threading import RLock
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock,patch
import numpy as np
from scene import Scene,clean_background
from scene_layout import SceneLayout
from word_emphasis import render_focus


class SceneAudioTests(unittest.TestCase):
    @patch('windows_audio.subprocess.CREATE_NO_WINDOW', 0, create=True)
    def test_playback_tames_a_loud_consonant_in_an_existing_index_clip(self):
        from windows_audio import PcmOutput

        rate = 24000
        t = np.arange(rate) / rate
        vowel = 7000 * np.sin(2 * np.pi * 205 * t)
        burst = 16000 * np.sin(2 * np.pi * 6800 * t)
        # Straddle a processing batch and finish part way through a window.
        burst[:round(.60 * rate)] = 0
        burst[round(.74 * rate):] = 0
        raw = np.rint(vowel + burst).astype('<i2')[:-31]
        with TemporaryDirectory() as directory:
            path = Path(directory) / '0.wav'
            with wave.open(str(path), 'wb') as wav:
                wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
                wav.writeframes(raw.tobytes())
            speaker = PcmOutput(rate, 2)
            speaker.scene = SimpleNamespace(session=SimpleNamespace(engine='index'))
            duration = speaker.command(1, 0, path, 0., 1., 1.)
            fixed = speaker.samples
            self.assertEqual(duration, len(raw) / rate)
            self.assertIs(fixed, speaker.decoded(0, path, 1.))
            np.testing.assert_array_equal(fixed[:rate // 2], raw[:rate // 2])
            np.testing.assert_array_equal(fixed[-rate // 5:], raw[-rate // 5:])
            segment = slice(round(.62 * rate), round(.72 * rate))
            residual = fixed[segment] - vowel[segment]
            self.assertLess(np.linalg.norm(residual), .40 * np.linalg.norm(burst[segment]))
            with wave.open(str(path), 'rb') as wav:
                self.assertEqual(wav.readframes(len(raw)), raw.tobytes())

    def test_chinese_release_crosses_the_cue_boundary_without_delaying_next_cue(self):
        from windows_audio import PcmOutput
        s=PcmOutput(24000,2)
        s.scene=SimpleNamespace(session=SimpleNamespace(stop=Event()),sound_active=lambda:True,
                                render=lambda *args:None)
        t=np.arange(24000)/24000
        s.samples=np.rint(8000*np.cos(2*np.pi*t*223)).astype('<i2')
        s.running=True
        for _ in range(100):s.render(240)
        self.assertTrue(s.progress()['ended'])
        tail=np.concatenate([s.render(240)[:,0] for _ in range(40)]).astype(float)
        energy=lambda x:np.sqrt(np.mean(x*x))
        self.assertGreater(energy(tail[:1200]),energy(tail[2400:3600])*2)
        self.assertFalse(np.any(tail[-480:]))
        s.offset=0
        for _ in range(100):s.render(240)
        s.command(1,None,None,0,1,0)
        self.assertFalse(np.any(s.render(480)))

    def test_system_hold_releases_original_bed_but_pause_and_mute_are_quiet(self):
        scene=Scene.__new__(Scene)
        scene.layout=SceneLayout(Path('regular/video'))
        scene.blocks={0:np.full((44100*2,2),1000,dtype='<i2')}
        scene.duration=2
        scene.next_sample=None
        scene.clock=(0,0,False,0,None)
        with patch('scene.time.monotonic',return_value=10):
            scene.update(0,True,1)
            pre=scene.render(480,48000,2)
            scene.update(.01,False,1,buffering=True)
            self.assertAlmostEqual(scene.render(480,48000,2)[0,0],pre[-1,0])
        with patch('scene.time.monotonic',return_value=10.19):
            scene.update(.01,False,1,buffering=True)
            self.assertLess(scene.render(480,48000,2)[0,0],pre[-1,0]*.3)
            scene.update(.01,False,1)
            self.assertIsNone(scene.render(480,48000,2))
            scene.update(.01,True,0)
            self.assertFalse(scene.sound_active())

    @patch('scene.subprocess.CREATE_NO_WINDOW',0,create=True)
    def test_page_audio_supplies_only_complete_windows_without_waiting_for_network(self):
        with TemporaryDirectory() as directory:
            folder=Path(directory)
            scene=Scene.__new__(Scene)
            scene.session=SimpleNamespace(base=folder,stop=Event(),lock=RLock(),events=[])
            scene.duration=90
            scene.keep_vocals=True
            scene.stream=None
            scene.remote_start=Future()
            scene.checked_page=False
            scene.page_audio=None
            (folder/'browser-opening.webm').write_bytes(b'fixture')
            data=np.full(9*44100*2,1234,dtype='<i2').tobytes()
            with patch('scene.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout=data)) as decode:
                out=folder/'out.wav'
                scene.source_window(0,0,9,out,0)
                with wave.open(str(out),'rb') as f:self.assertEqual(f.readframes(f.getnframes()),data)
                self.assertFalse(scene.remote_start.done())
                self.assertFalse(scene.page_window(7,17,out))
                self.assertEqual(decode.call_count,1)

    @patch('scene.subprocess.CREATE_NO_WINDOW',0,create=True)
    def test_invalid_browser_opening_does_not_block_the_online_track(self):
        with TemporaryDirectory() as directory:
            folder=Path(directory)
            (folder/'browser-opening.webm').write_bytes(b'bad')
            scene=Scene.__new__(Scene)
            scene.session=SimpleNamespace(base=folder,stop=Event())
            scene.duration=90
            scene.keep_vocals=True
            scene.stream={'duration':90}
            scene.checked_page=False
            scene.page_audio=None
            scene.remote_start=Future()
            scene.remote_start.set_result(None)
            scene.decode_window=Mock()
            with patch('scene.subprocess.run',return_value=SimpleNamespace(returncode=1,stdout=b'')):
                out=folder/'out.wav'
                scene.source_window(0,0,9,out,0)
                scene.decode_window.assert_called_once_with(0,9,out)

    def test_source_windows_preserve_boundaries_and_old_caches(self):
        short=SceneLayout(Path('tracks-opening8/video'))
        old=SceneLayout(Path('tracks/video'))
        self.assertEqual([short.start(i) for i in range(5)],[0,8,16,32,48])
        self.assertEqual(list(short.covering(7.99,16)),[0,1])
        self.assertEqual(list(short.covering(8,16.01)),[1,2])
        self.assertEqual(list(old.covering(7.99,16)),[0])
        self.assertEqual(list(old.covering(16,32)),[1])

    def test_first_boundary_follows_the_cue_and_survives_reopening(self):
        for end,first in [(1,3),(3.24,5),(19,7),(None,5)]:
            with self.subTest(end=end),TemporaryDirectory() as directory:
                folder=Path(directory)/'tracks-opening-cue'/'video'
                folder.mkdir(parents=True)
                layout=SceneLayout(folder)
                layout.fix_opening([{'end_s':end}] if end else [])
                again=SceneLayout(folder)
                again.fix_opening([{'end_s':2}])
                self.assertEqual([again.start(i) for i in range(5)],[0,first,10,16,32])
                self.assertEqual(list(again.covering(0,first)),[0])
                self.assertEqual(list(again.covering(first-.01,16.1)),[0,1,2,3])
                self.assertEqual([again.index(again.start(i)) for i in range(6)],list(range(6)))

    @patch('scene.subprocess.CREATE_NO_WINDOW',0,create=True)
    def test_browser_prefix_can_grow_to_cover_the_complete_cue(self):
        with TemporaryDirectory() as directory:
            folder=Path(directory)
            scene=Scene.__new__(Scene)
            scene.session=SimpleNamespace(base=folder)
            scene.checked_page=0
            scene.page_audio=None
            packet=folder/'browser-opening.webm'
            out=folder/'out.wav'
            first=bytes(44100*4*4)
            full=first+b'\x01\x00'*44100*4
            with patch('scene.subprocess.run',side_effect=[SimpleNamespace(returncode=0,stdout=b)
                                                           for b in (first,full)]) as decode:
                packet.write_bytes(b'first')
                self.assertTrue(scene.page_window(0,3.5,out))
                self.assertFalse(scene.page_window(0,5.5,out))
                packet.write_bytes(b'first and second')
                self.assertTrue(scene.page_window(0,5.5,out))
                self.assertEqual(decode.call_count,2)
                with wave.open(str(out),'rb') as wav:
                    self.assertEqual(wav.getnframes(),round(5.5*44100))

    @unittest.skipUnless(sys.platform=='linux','Speaker references are written by the Ubuntu worker')
    def test_high_register_uses_its_own_verified_reference_across_turns(self):
        from index_voice import fixed_source_reference,source_prompt
        with TemporaryDirectory() as directory:
            folder=Path(directory)/'tracks-opening8'/'video'
            folder.mkdir(parents=True)
            rows=[dict(start=i,end=i+2.5,embedding=[1.,0.],pitch=185) for i in (0,2.5,5)]
            (folder/'0.json').write_text(json.dumps({'voices':rows}))
            for i in (0,1):
                with wave.open(str(folder/f'{i}.vocals.wav'),'wb') as w:
                    w.setparams((1,2,44100,0,'NONE','not compressed'))
                    w.writeframes(np.full(44100*8,1000+i,dtype='<i2').tobytes())
            (folder/'index-references-v1').mkdir()
            (folder/'index-references-v1/1.json').write_text('{"source":false}')
            sample=(np.array([1.,0.]),185.,3.)
            ref=fixed_source_reference(folder,1,sample,dict(start_s=0,end_s=3),True)
            self.assertTrue(ref.is_file())
            self.assertEqual(fixed_source_reference(folder,1,None,dict(start_s=4,end_s=5),False),ref)
            self.assertIsNone(fixed_source_reference(folder,2,None,dict(start_s=4,end_s=5),False))
            output=folder/'cross.wav'
            source_prompt(folder,dict(start_s=7,end_s=9),output)
            with wave.open(str(output),'rb') as w:
                np.testing.assert_array_equal(np.frombuffer(w.readframes(w.getnframes()),'<i2'),
                                              np.repeat([1000,1001],44100))

    def test_bad_initial_track_keeps_the_working_fallback(self):
        with TemporaryDirectory() as directory:
            s=Scene.__new__(Scene)
            s.session=SimpleNamespace(base=Path(directory),stop=Event())
            s.resolve=lambda quick,client,cancel:dict(duration=60,quick=quick)
            rejected=Mock()
            accepted=Mock()
            def decode(path,stream,start,end):
                path.touch()
                return rejected if stream['quick'] else accepted
            def first_window(proc,path,*args):
                if proc is rejected:raise ValueError('原声片段没有完整到达')
            s.open_range=decode
            s.wait_range=first_window
            s.open_first_window(0,17)
            self.assertIs(s.decoder,accepted)
            rejected.wait.assert_called_once()
            self.assertFalse((Path(directory)/'source-quick.pcm').exists())
            self.assertTrue(s.range_path.exists())
            s.close_decoder()
            self.assertFalse(s.range_path.exists())

    def test_removes_centered_leak_and_preserves_stereo_difference(self):
        rate=24000
        samples=np.arange(rate)/rate
        voice=np.rint(6000*np.sin(2*np.pi*190*samples)).astype('<i2')
        mid=np.rint(voice*.045).astype('<i2')
        side=np.rint(50*np.sin(2*np.pi*370*samples)).astype('<i2')
        bed=np.column_stack((mid+side,mid-side))
        fixed=clean_background(bed,voice,rate)
        self.assertLess(np.std(fixed.mean(axis=1)),.5*np.std(mid))
        np.testing.assert_allclose(fixed[:,0]-fixed[:,1],bed[:,0]-bed[:,1],atol=1)
        np.testing.assert_array_equal(clean_background(bed,np.zeros_like(voice),rate),bed)

    def test_delayed_voice_leak_under_centered_music(self):
        rate = 44100
        t = np.arange(rate * 2 + 19) / rate
        voice = np.rint(6400 * np.sin(2*np.pi*201*t) * ((t > .2) & (t < 1.7))).astype('<i2')
        # A quarter-cycle delay hides the leak from a zero-lag waveform correlation.
        leak = .07 * np.roll(voice, round(.00124*rate))
        music = 540*np.sin(2*np.pi*625*t) + 450*np.sin(2*np.pi*1380*t)
        side = 170*np.sin(2*np.pi*913*t)
        bed = np.rint(np.column_stack((music+leak+side, music+leak-side))).astype('<i2')
        fixed = clean_background(bed, voice, rate)
        active = (t > .3) & (t < 1.6)
        def level(signal, hz):
            window = np.hanning(active.sum()) * np.exp(2j*np.pi*hz*t[active])
            return abs(window @ signal[active].mean(axis=1))
        self.assertLess(level(fixed, 201), .56 * level(bed, 201))
        for hz in (625, 1380):
            self.assertAlmostEqual(level(fixed, hz)/level(bed, hz), 1., delta=.01)
        np.testing.assert_array_equal(fixed[t > 1.8], bed[t > 1.8])
        np.testing.assert_allclose(np.diff(fixed.astype(float)), np.diff(bed.astype(float)), atol=1)

    def test_word_accent_preserves_samples_outside_the_aligned_word(self):
        rate=24000
        x=np.rint(12000*np.sin(np.arange(rate)*.031)).astype('<i2')
        x[50]=32000
        out,details=render_focus(x,rate,'真的可以',dict(char_start=0,zh='真',en='really',score=7),
                                 [dict(i=0,start=.2,end=.45,confidence=.9)])
        self.assertEqual(details['before_s'],details['after_s'])
        self.assertLessEqual(details['gain_db'],2.7)
        np.testing.assert_array_equal(out[:4800],x[:4800])
        np.testing.assert_array_equal(out[10800:],x[10800:])
