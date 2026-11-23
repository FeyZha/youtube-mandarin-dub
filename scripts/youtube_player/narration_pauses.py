"""Shorten only sustained near-silence inside each generated 24 kHz mono line."""
import numpy as np


class NarrationPauses:
    hop = 240
    keep = 50  # Pass the first half-second of quiet unchanged.
    blend = np.linspace(0., 1., hop, dtype=np.float32)

    def __init__(self):
        self.pending = np.empty(0, dtype='<i2')
        self.quiet = self.removed = 0
        self.first = self.last = None

    def join(self, out):
        if self.first is not None:
            if self.first is self.last:
                out.append(self.first)
            else:
                out.append((self.first*(1-self.blend) + self.last*self.blend).astype('<i2'))
        self.first = self.last = None
        self.quiet = 0

    def push(self, pcm, final=False):
        data = np.concatenate((self.pending, pcm))
        end = len(data) // self.hop * self.hop
        blocks = data[:end].reshape(-1, self.hop)
        self.pending = data[end:]
        out = []
        for block in blocks:
            signal = block.astype(np.float32)
            # Both limits must hold. Keep breaths, soft consonants and all voiced frames.
            if np.max(np.abs(signal)) <= 260 and np.mean(signal*signal) <= 110**2:
                self.quiet += 1
                if self.quiet > self.keep:
                    if self.first is None:
                        self.first = block
                    else:
                        self.removed += self.hop
                    self.last = block
                    continue
            else:
                self.join(out)
            out.append(block)
        if final:
            self.join(out)
            out.append(self.pending)
            self.pending = np.empty(0, dtype='<i2')
        return np.concatenate(out) if out else np.empty(0, dtype='<i2')
