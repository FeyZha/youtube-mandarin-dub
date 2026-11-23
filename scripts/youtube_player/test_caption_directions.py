import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

from caption_directions import split_directions
from local_player import Session, segment, stable_prefix
from opening_audio import StreamingAudio


class CaptionDirectionTests(unittest.TestCase):
    def test_ready_and_streaming_subtitles_show_only_dialogue(self):
        unit = dict(start_s=142., end_s=144., source_text='freedom.', caption_notes=['嗤笑一声'])
        with tempfile.TemporaryDirectory() as tmp, patch('local_player.OUTPUT', Path(tmp)):
            session = Session('exampleID01', 142., None, 'index')
            session.units = [unit]
            session.streams[0] = StreamingAudio(0, unit, '自由。')
            streaming = session.state()
            self.assertEqual(streaming['streams'][0]['text'], '自由。')
            session.ready[0] = dict(text='自由。', frames=15120)
            self.assertEqual(session.state()['ready'][0]['text'], '自由。')

    def test_same_timestamp_note_stays_out_of_speech_and_neighbor_context(self):
        cues = [dict(start_s=t, text=s) for t, s in [
            (0, "Let's start."), (2, "[snorts]"), (2, "freedom."),
            (4, "How rich are you?"), (6, "(Lex laughs)"), (8, "I don't know."),
            (10, "It depends."), (12, "We have time."), (14, "Let's go."),
        ]]
        capture = dict(cues=cues, duration=16, live=False, languages=['en'])
        units = segment(capture, scene=True, sentences=True)
        self.assertEqual(units[1]['source_text'], 'freedom.')
        self.assertEqual(units[1]['caption_notes'], ['嗤笑一声'])
        self.assertEqual((units[1]['start_s'], units[1]['end_s']), (2, 4))
        self.assertEqual(units[2]['end_s'], 6)
        self.assertEqual(units[3]['start_s'], 8)
        self.assertNotIn('snorts', units[0]['after'] + units[2]['before'])
        self.assertEqual(stable_prefix(cues, capture, True, True)[1], units[1])

    def test_recognizes_directions_and_preserves_spoken_parentheticals(self):
        self.assertEqual(split_directions('（轻笑一声）自由。'), ('自由。', ['轻笑一声']))
        self.assertEqual(split_directions('【清嗓子】'), ('', ['清嗓子']))
        self.assertEqual(split_directions('now [clears throat] go.'), ('now go.', ['清嗓']))
        for cue in ('[SNORTS.]', '(snorts with laughter)', '[snort of laughter]'):
            self.assertEqual(split_directions(cue + ' freedom.'), ('freedom.', ['嗤笑一声']))
        self.assertEqual(split_directions('I heard a snort of laughter.'), ('I heard a snort of laughter.', []))
        for text in ('数组[0]（从零开始）。', 'Freedom (of speech).', '他说他嗤笑了一声。'):
            self.assertEqual(split_directions(text), (text, []))

    @unittest.skipUnless(os.environ.get('WSL_DISTRO_NAME') == 'Ubuntu-AI', 'Index speech worker runs in Ubuntu')
    def test_reference_audio_and_both_scripts_at_synthesis(self):
        import numpy as np
        from index_voice import IndexVoice

        voice = object.__new__(IndexVoice)
        voice.clock = Mock(device='test', used=[])
        voice.clock.timing.return_value = (.05, 1., None)
        voice.generate = Mock(side_effect=[(np.ones(n, dtype='<i2'), 0.) for n in (48000, 24000)])
        shape = {'pitch': None}
        unit = dict(start_s=0., end_s=1.2, source_text='freedom.')
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with wave.open(str(folder / '0.vocals.wav'), 'wb') as wav:
                wav.setparams((1, 2, 44100, 0, 'NONE', ''))
                wav.writeframes(bytes(44100 * 3))
            with (patch('index_voice.profile', return_value=shape),
                  patch('index_voice.bind', return_value=(None, 'zh-first')),
                  patch('index_voice.scene_reference', return_value=(None, None, 'test')),
                  patch('index_voice.natural_take', side_effect=lambda pcm, *args: (pcm, {'matched': True}))):
                _, _, result = voice.render('[snorts] 自由自在。', folder, shape, unit, folder/'cue.wav',
                                            alternate_text='（嗤笑一声）自由。')
                with self.assertRaisesRegex(ValueError, '没有可朗读的台词'):
                    voice.render('[snorts]', folder, shape, unit, folder/'cue.wav')
        calls = voice.generate.call_args_list
        self.assertEqual([c.args[0] for c in calls], ['自由自在。', '自由。'])
        self.assertEqual(calls[0].args[2], calls[1].args[2])
        self.assertEqual(result['spoken_text'], '自由。')
