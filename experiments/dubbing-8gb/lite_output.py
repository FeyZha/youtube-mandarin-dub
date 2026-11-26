"""Keep the native Mandarin dry and make room for it in loud backgrounds."""
import math

import numpy as np
from windows_audio import PcmOutput, Speaker


class DialogueMix:
    def __init__(self):
        self.gain = 1.
        self.clear()

    def clear(self):
        self.level = 0.
        self.hold = 0.

    def mix(self, voice):
        # Called in the shared renderer's room-effect slot, after mute/volume.
        # Keep the voice samples unchanged and use their level for the bed.
        self.level = float(np.sqrt(np.mean(voice.astype('float32')**2))) if len(voice) else 0.
        return None

    def background(self, bed, rate):
        if bed is None or not len(bed):
            return bed
        duration = len(bed)/rate
        target = 1.
        if self.level > 1:
            level = float(np.sqrt(np.mean(np.square(bed, dtype=np.float64))))
            # Aim for a 13 dB speech lead, with at most 9 dB of attenuation.
            target = max(.355, min(1., .224*self.level/max(level, 1.)))
            if target < 1. and target <= self.gain:
                self.hold = .13
        if target > self.gain and self.hold > 0:
            self.hold = max(0., self.hold-duration)
            target = self.gain
        if abs(self.gain-target) < .0001:
            self.gain = target
            return bed if target == 1. else bed*target
        tau = .035 if target < self.gain else .22
        end = target+(self.gain-target)*math.exp(-duration/tau)
        ramp = np.linspace(self.gain, end, len(bed), endpoint=False, dtype=np.float32)
        self.gain = end
        return bed*ramp[:,None]


class DialogueScene:
    def __init__(self, source, mix):
        self.source = source
        self.mix = mix

    @property
    def session(self):
        return self.source.session

    def sound_active(self):
        return self.source.sound_active()

    def render(self, count, rate, channels):
        return self.mix.background(self.source.render(count, rate, channels), rate)


class DialogueOutput:
    def __init__(self, *args, **kwargs):
        self.dialogue_mix = DialogueMix()
        self._scene = None
        super().__init__(*args, **kwargs)
        self.release = self.dialogue_mix

    @property
    def scene(self):
        return self._scene

    @scene.setter
    def scene(self, source):
        if self._scene is not None and self._scene.source is source:
            return
        self.dialogue_mix.clear()
        self.dialogue_mix.gain = 1.
        self._scene = DialogueScene(source, self.dialogue_mix) if source is not None else None


class LiteSpeaker(DialogueOutput, Speaker):
    pass


class LitePcmOutput(DialogueOutput, PcmOutput):
    """The same output path for offline playback comparisons."""
