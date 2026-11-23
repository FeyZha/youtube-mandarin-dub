"""Read the native worker's growing mono PCM WAV without holding up its final rename."""
import os
import re
import struct

import numpy as np


def shared_reader(path):
    if os.name != 'nt':
        return path.open('rb', buffering=0)
    import _winapi
    import msvcrt
    # DrvFS must remain free to update the WAV header and unlink the temporary file.
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 1 | 2 | 4, 0,
                                _winapi.OPEN_EXISTING, 0, 0)
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), 'rb', buffering=0)


class StreamingAudio:
    rate = 24000
    lead = int(.60 * rate)

    def __init__(self, index, unit, text):
        self.index, self.unit, self.text = index, unit, text
        self.samples = np.empty(65 * self.rate, dtype='<i2')
        self.frames = 0
        self.finished = False

    def read_more(self, source):
        if source.tell() < 44:
            source.seek(0)
            header = source.read(44)
            if len(header) < 44:
                return
            if (header[:4], header[8:16], header[16:36], header[36:40]) != (
                b'RIFF', b'WAVEfmt ', struct.pack('<IHHIIHH',16,1,1,self.rate,self.rate*2,2,16), b'data'
            ):
                raise ValueError('分块音轨的 PCM 格式不匹配')
        raw = source.read()
        if len(raw) % 2:
            source.seek(-1, os.SEEK_CUR)
            raw = raw[:-1]
        end = self.frames + len(raw)//2
        if end > len(self.samples):
            raise ValueError('分块音轨超出长度上限')
        self.samples[self.frames:end] = np.frombuffer(raw, dtype='<i2')
        self.frames = end

    def available(self, rate):
        n = self.frames
        if self.finished:
            return (n * rate + self.rate - 1) // self.rate
        # Keep the right interpolation sample until it has actually arrived.
        return max(0, ((n-1)*rate + self.rate-1)//self.rate)

    def block(self, offset, count, rate):
        end = min(offset + count, self.available(rate))
        if end <= offset:
            return self.samples[:0]
        positions = np.arange(offset, end, dtype=np.int64)*self.rate
        left, frac = np.divmod(positions, rate)
        right = np.minimum(left+1, self.frames-1)
        return ((self.samples[left]*(rate-frac) + self.samples[right]*frac)//rate).astype('<i2')


MAX_TEMPO = 1.10


def required_tempo(remaining, budget):
    if remaining <= max(0., budget) + .08:
        return 1.
    return round(min(MAX_TEMPO, remaining / max(.001, budget)),3)


class PacedAudio(StreamingAudio):
    """Pitch-preserving waveform-similarity overlap-add on the growing 24 kHz source."""
    hop = 480
    overlap = 240
    search = 160
    fade = np.arange(overlap,dtype=np.float32)/overlap

    def __init__(self,source,picture,offset):
        super().__init__(source.index,source.unit,source.text)
        self.source=source
        self.start_frame=round(offset*self.rate)
        self.nominal=float(self.start_frame)
        self.next_frame=self.start_frame
        self.tail=None
        self.budget=source.unit['end_s']-picture
        # A prior 75-cue lecture with this voice had a median of 4.5 spoken units/sec.
        words=re.findall(r'[\u3400-\u9fff]|[A-Za-z]+|[0-9]',source.text)
        self.estimated_end=len(words)/4.5*self.rate
        self.rates=[]

    def source_position(self,output_seconds):
        # The generated buffer leads the device by at most a hop (plus resampling lookahead).
        frames=self.next_frame-(self.frames-output_seconds*self.rate)
        return min(self.source.frames,max(self.start_frame,frames))/self.rate

    def seconds_left(self,offset,rate):
        if self.finished:
            return max(0,self.available(rate)-offset)/rate
        if not self.source.finished:
            return None
        return max(.001,self.source.frames/self.rate-self.source_position(offset/rate))

    def tempo(self):
        src=self.source
        estimate=src.frames if src.finished else max(src.frames,self.estimated_end)
        remaining=(estimate-self.next_frame)/self.rate
        budget=self.budget-self.frames/self.rate
        return 1. if self.frames<.12*self.rate else required_tempo(remaining,budget)

    def extend(self):
        src=self.source
        nominal=round(self.nominal)
        needed=max(self.next_frame,nominal+self.search)+self.hop+self.overlap
        if needed>src.frames:
            if not src.finished:
                return False
            rest=src.samples[self.next_frame:src.frames]
            self.samples[self.frames:self.frames+len(rest)]=rest
            self.frames+=len(rest)
            self.next_frame=src.frames
            self.finished=True
            return False
        # The opening passes through unchanged, including the first consonant.
        speed=self.tempo()
        if not self.rates or abs(self.rates[-1][1]-speed)>.000001:
            self.rates.append((self.frames,speed))
        start=self.next_frame
        if speed>1. and self.tail is not None:
            low=max(self.next_frame,nominal-self.search)
            area=src.samples[low:nominal+self.search+self.overlap].astype(np.float32)
            energy=np.r_[0.,np.cumsum(area.astype(np.float64)**2)]
            norm=np.sqrt(np.maximum(1.,energy[self.overlap:]-energy[:-self.overlap]))
            scores=np.correlate(area,self.tail,'valid')/norm
            start=low+int(np.argmax(scores)) if np.any(self.tail) else nominal
        grain=src.samples[start:start+self.hop+self.overlap]
        dst=self.samples[self.frames:self.frames+self.hop]
        dst[:]=grain[:self.hop]
        if self.tail is not None and start!=self.next_frame:
            dst[:self.overlap]=self.tail*(1-self.fade)+grain[:self.overlap]*self.fade
        self.tail=grain[self.hop:].astype(np.float32)
        self.next_frame=start+self.hop
        self.nominal=(self.nominal if speed>1. else start)+self.hop*speed
        self.frames+=self.hop
        return True

    def block(self,offset,count,rate):
        required=((offset+count)*self.rate+rate-1)//rate+1
        while self.frames<required and not self.finished:
            if not self.extend():
                break
        return super().block(offset,count,rate)
