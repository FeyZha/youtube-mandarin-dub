"""Keep direct speech audible and follow expression in the current original turn."""
import re

import numpy as np

from index_voice import IndexVoice, performance_text as plain_text
from narrator import scene_reference
from lite_clarity import clean_voice


QUOTE = re.compile(r'“([^“”]{2,90})”|「([^「」]{2,90})」|"([^"\n]{2,90})"')
DIRECT = re.compile(r'(?:说过?|问过?|回答|心想|想到|想着|心说|喊道|写道|告诉[我你他她](?:们)?)[：:，,\s]*$')


def performance_text(text, source):
    def quote(match):
        line = next(part for part in match.groups() if part is not None)
        before, after = text[:match.start()], text[match.end():]
        if not DIRECT.search(before) or not re.search(r'[\u3400-\u9fff]', line):
            return match[0]
        onset = '' if re.search(r'[，,。.!！?？：:]\s*$', before) else '：'
        end = '，' if (after and re.match(r'[\u3400-\u9fff]', after)
                      and not re.search(r'[，。！？!?]$', line)) else ''
        return onset+line+end
    return plain_text(QUOTE.sub(quote, text), source)


def clear_reference(role):
    # IndexVoice uses this lookup only when a verified source speaker is unavailable.
    replacements = {'zh-first': 'zh-low-01', 'zh-low-01': 'zh-first',
                    'zh-mid-03': 'zh-mimo-w', 'zh-mimo-w': 'zh-mid-03'}
    return scene_reference(replacements.get(role, role))


class LiteIndexVoice(IndexVoice):
    @staticmethod
    def strength(text, role, has_speaker, original):
        # A one-word reaction has little original pitch context. Keep the
        # Mandarin reference in front when rendering a short fallback line.
        letters = sum(char.isalnum() for char in text)
        return min(.35, original) if role == 'zh-mid-03' and not has_speaker and letters <= 5 else original

    @staticmethod
    def audible(pcm):
        # Match the shared edge trimmer's 10 ms, 100 PCM unit speech gate.
        frames = len(pcm)//240
        if not frames:
            return False
        blocks = pcm[:frames*240].reshape(frames,240).astype(np.float32)
        return bool(np.any(np.mean(blocks**2, axis=1)>100**2))

    def generate(self, text, voice, emotion, strength=.8, duration_factor=1.,
                 speaker_prompt=None, source_level=None):
        strength = self.strength(text, voice, speaker_prompt is not None, strength)
        pcm, first = super().generate(text, voice, emotion, strength, duration_factor,
                                      speaker_prompt, source_level)
        if self.audible(pcm):
            return pcm, first
        # Some very short English emotion crops make the model whisper below
        # its speech gate. Retry the same words, keeping the speaker fixed.
        neutral = clear_reference(voice)
        pcm, first = super().generate(text, voice, neutral[0], 0., duration_factor,
                                      speaker_prompt, source_level)
        if not self.audible(pcm):
            raise SilentTake('同一人物的两次配音均未生成可听人声')
        self.neutral_takes[text] = neutral[2]
        return pcm, first

    def warm(self):
        self.neutral_takes = {}
        return super().warm()

    def render(self, text, folder, shape, unit, work, *args, **kwargs):
        self.neutral_takes = {}
        pcm, first, detail = super().render(text, folder, shape, unit, work, *args, **kwargs)
        pcm, clarity = clean_voice(pcm)
        detail['voice_clarity'] = clarity
        detail['synthesis_text'] = performance_text(detail['spoken_text'], unit['source_text'])
        detail['emotion_alpha'] = self.strength(detail['synthesis_text'], detail['scene']['voice'],
                                                detail['speaker_reference'] == 'original',
                                                detail['emotion_alpha'])
        retry = self.neutral_takes.get(detail['synthesis_text'])
        if retry:
            detail.update(emotion_reference_retry=retry, emotion_alpha=0.)
        return pcm, first, detail


class SilentTake(ValueError):
    """A silent synthesis can be recovered for a single line."""
