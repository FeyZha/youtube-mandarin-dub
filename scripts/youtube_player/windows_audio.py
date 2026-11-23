"""Output only this session's Chinese track on the default Windows WASAPI endpoint."""
from collections import OrderedDict
from concurrent.futures import Future
import subprocess
import threading
import time

import numpy as np
from opening_audio import PacedAudio, StreamingAudio


def tame_sibilants(samples, rate):
    """Reduce loud, treble-dominated bursts in a decoded mono speech clip."""
    hop = max(1, round(.010 * rate))
    size = 2 * hop
    window = np.sqrt(np.hanning(size + 1)[:-1])
    hz = np.fft.rfftfreq(size, 1 / rate)
    # A smooth transition keeps the lower harmonics and vowel formants intact.
    treble = .5 - .5 * np.cos(np.pi * np.clip((hz - 3000) / 2000, 0, 1))
    # One-sided FFT power, normalized to mean-square PCM in each window.
    weights = np.full(len(hz), 2 / (size * np.sum(window**2)))
    weights[[0, -1]] *= .5
    padded = np.pad(samples, (hop, hop + (-len(samples)) % hop))
    frames = np.lib.stride_tricks.sliding_window_view(padded, size)[::hop]
    output = None
    for first in range(0, len(frames), 64):
        spectrum = np.fft.rfft(frames[first:first + 64] * window)
        power = np.abs(spectrum)**2 * weights
        high = np.sqrt(power @ treble)
        body = np.sqrt(power @ (1 - treble))
        # Ignore quiet consonants and treble masked by the body of the voice.
        threshold = np.maximum(.035 * 32768, .60 * body)
        gain = np.clip((threshold / np.maximum(high, 1.))**.80, .32, 1.)
        if np.all(gain == 1.):
            continue
        if output is None:
            output = padded.astype(np.float32)
        # Subtract only the excess treble. The two half-windows sum to unity.
        removed = np.fft.irfft(spectrum * ((1 - gain[:, None]) * treble), n=size) * window
        start = first * hop
        end = start + len(removed) * hop
        output[start:end] -= removed[:, :hop].ravel()
        output[start + hop:end + hop] -= removed[:, hop:].ravel()
    if output is None:
        return samples
    return np.clip(np.rint(output[hop:hop + len(samples)]), -32768, 32767).astype('<i2')


class VoiceRelease:
    """A quiet, short room response driven exclusively by the Chinese voice."""
    def __init__(self,rate):
        # A diffuse response avoids replaying a recognisable syllable as an echo.
        t=np.arange(round(.38*rate))/rate
        noise=np.random.default_rng(713).standard_normal(len(t))
        response=np.convolve(noise,[.16,.34,.34,.16],mode='same')*np.exp(-t/.066)
        response[t<.015]=0
        self.response=response*(.115/np.linalg.norm(response))
        self.pending=np.zeros(len(t)-1)
        self.spectrum=None
        self.fft_size=0
        self.left=0

    def clear(self):
        if self.left:self.pending.fill(0)
        self.left=0

    def mix(self,voice):
        count=len(voice)
        if np.any(voice):
            size=1<<(len(self.pending)+count-1).bit_length()
            if self.fft_size!=size:
                self.spectrum=np.fft.rfft(self.response,size)
                self.fft_size=size
            wet=np.fft.irfft(np.fft.rfft(voice,size)*self.spectrum,size)
            wet[:len(self.pending)]+=self.pending
            self.pending[:]=wet[count:count+len(self.pending)]
            self.left=len(self.pending)
            return wet[:count]
        if not self.left:return None
        n=min(self.left,count)
        wet=np.zeros(count)
        wet[:n]=self.pending[:n]
        self.left-=n
        self.pending[:self.left]=self.pending[n:n+self.left]
        self.pending[self.left:]=0
        return wet


class PcmOutput:
    def __init__(self,rate,channels):
        self.lock=threading.Lock()
        self.load_lock=threading.Lock()
        self.cache=OrderedDict()
        self.decoding={}
        self.rate=rate
        self.channels=channels
        self.unit=None
        self.samples=None
        self.live=None
        self.underrun_frames=0
        self.offset=0
        self.volume=1.
        self.running=False
        self.sequence=0
        self.speed=1.
        self.heartbeat=time.monotonic()
        self.closed=False
        self.scene=None
        self.release=VoiceRelease(rate)

    def render(self,count):
        result=np.zeros((count,self.channels),dtype='float32')
        with self.lock:
            if self.running and time.monotonic()-self.heartbeat<3:
                if self.live is not None:
                    part=self.live.block(self.offset,count,self.rate)
                    if not self.live.finished:self.underrun_frames+=count-len(part)
                else:
                    part=self.samples[self.offset:self.offset+count]
                self.offset+=len(part)
                if self.scene and self.live is None and len(part):
                    # Some completed takes end in the middle of a loud waveform.
                    # Round off only the last 24 ms, leaving its duration intact.
                    left=len(self.samples)-self.offset
                    fade=min(len(part),max(0,round(.024*self.rate)-left))
                    if fade:
                        part=part.astype('float32')
                        part[-fade:]*=np.minimum(1,(left+np.arange(fade-1,-1,-1))/(.024*self.rate))
                result[:len(part),:]=(part*self.volume)[:,None]
            if self.scene and self.volume>0 and self.scene.sound_active():
                wet=self.release.mix(result[:,0])
                if wet is not None:result+=wet[:,None]
            else:self.release.clear()
        if self.scene and not self.closed and not self.scene.session.stop.is_set():
            bed=self.scene.render(count,self.rate,self.channels)
            if bed is not None:
                result[:len(bed)]+=bed
            hot=np.abs(result)>30000
            result[hot]=np.sign(result[hot])*(30000+2766*np.tanh((np.abs(result[hot])-30000)/2766))
        return result.astype('<i2')

    def progress(self):
        with self.lock:
            if not self.running:return None
            if isinstance(self.live,PacedAudio):
                position=self.live.source_position(self.offset/self.rate)
                remaining=self.live.seconds_left(self.offset,self.rate)
                return dict(index=self.unit,seq=self.sequence,position=position,remaining=remaining,
                            ended=remaining==0.,underrun_frames=self.underrun_frames)
            if self.live is None:
                end=len(self.samples)
            else:
                end=self.live.available(self.rate) if self.live.finished else None
            remaining=None if end is None else max(0,end-self.offset)/self.rate
            return dict(index=self.unit,seq=self.sequence,position=self.offset*self.speed/self.rate,
                        ended=remaining==0.,remaining=remaining,
                        underrun_frames=self.underrun_frames)

    def note_picture(self,index,position):
        with self.lock:
            if self.running and self.unit==index and isinstance(self.live,PacedAudio):
                self.live.budget=self.offset/self.rate+self.live.unit['end_s']-position

    def decoded(self,index,wav,speed):
        key=(index,str(wav),speed)
        with self.load_lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            pending=self.decoding.get(key)
            if pending is None:
                pending=self.decoding[key]=Future()
                owner=True
            else:
                owner=False
        if not owner:
            return pending.result()
        try:
            tempo=[] if speed==1. else ['-af',f'atempo={speed:.8f}']
            parsed=subprocess.run(['ffmpeg','-v','error','-nostdin','-i',str(wav),*tempo,
                '-ar',str(self.rate),'-ac','1','-f','s16le','pipe:1'],capture_output=True,check=True,timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW)
            samples=np.frombuffer(parsed.stdout,dtype='<i2')
            if not len(samples):
                raise ValueError('无法解码中文音轨。')
            if self.scene is not None and self.scene.session.engine == 'index':
                samples = tame_sibilants(samples, self.rate)
            with self.load_lock:
                self.cache[key]=samples
                if len(self.cache)>8:
                    self.cache.popitem(last=False)
            pending.set_result(samples)
            return samples
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.load_lock:
                self.decoding.pop(key,None)

    def command(self,seq,index,wav,source_time,speed,volume):
        # Drop stale play requests even when the earlier request is still decoding.
        with self.lock:
            if self.closed or seq<=self.sequence:
                return
            self.sequence=seq
            self.running=False
            if index is None:
                self.release.clear()
                return
            if isinstance(wav,StreamingAudio):
                if source_time is not None or self.live is not wav:
                    self.offset=0 if isinstance(wav,PacedAudio) else round((source_time or 0)*self.rate)
                if self.live is not wav:self.underrun_frames=0
                self.live=wav
                self.unit=index
                self.speed=1.
                self.samples=None
                self.volume=volume
                self.heartbeat=time.monotonic()
                self.running=True
                return
        samples=self.decoded(index,wav,speed)
        with self.lock:
            if self.closed or seq!=self.sequence:
                return
            self.unit=index
            self.live=None
            self.speed=speed
            self.samples=samples
            self.offset=min(len(samples),max(0,round(source_time*self.rate/speed)))
            self.volume=volume
            self.heartbeat=time.monotonic()
            self.running=True
            return len(samples)*speed/self.rate


def prepare_device_api():
    import pyaudiowpatch as pa
    return pa.PyAudio()


class Speaker(PcmOutput):
    def __init__(self,api=None):
        import pyaudiowpatch as pa
        self.api=api if api is not None else prepare_device_api()
        try:
            device=self.api.get_default_wasapi_device(d_out=True)
            self.name=device['name']
            super().__init__(int(device['defaultSampleRate']),min(2,int(device['maxOutputChannels'])))
            self.stream=self.api.open(format=pa.paInt16,channels=self.channels,rate=self.rate,output=True,
                output_device_index=device['index'],frames_per_buffer=self.rate//100,
                stream_callback=lambda _,count,_timing,_status:(self.render(count).tobytes(),pa.paContinue))
        except BaseException:
            self.api.terminate()
            raise

    def close(self):
        with self.lock:
            self.closed=True
            self.running=False
        self.stream.stop_stream()
        self.stream.close()
        self.api.terminate()
