"""IndexTTS-2.5 with a fixed speaker and a separate original per-line emotion prompt."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import math
import os
from pathlib import Path
import random
import sys
import time
import wave

import numpy as np
from scipy.signal import butter,resample_poly,sosfilt
import torch

from narrator import EXTRA, REFERENCE, scene_reference
from scene_voice import natural_take,profile
from voice_cast import bind,supported_sample
from speech_words import WordClock
from scene_layout import SceneLayout
from word_emphasis import choose_focus,matched_words,render_focus,score_words
from caption_directions import split_directions
from dub_queue import put,read

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dubbing_benchmark_models import load_engine


def source_prompt(folder,unit,destination):
    rate=44100
    left=round(unit['start_s']*rate)
    right=round(unit['end_s']*rate)
    layout=SceneLayout(folder)
    with wave.open(str(destination),'wb') as result:
        result.setparams((1,2,rate,0,'NONE','not compressed'))
        for index in layout.covering(left/rate,right/rate):
            with wave.open(str(folder/f'{index}.vocals.wav'),'rb') as block:
                if (block.getframerate(),block.getnchannels(),block.getsampwidth())!=(rate,1,2):
                    raise ValueError('原声语气参考格式异常')
                origin=layout.start(index)*rate
                start=max(0,left-origin)
                end=min(block.getnframes(),right-origin)
                if end>start:
                    block.setpos(start)
                    result.writeframesraw(block.readframes(end-start))
        if not result.getnframes():raise ValueError('原声语气参考为空')
        # Very short interjections still need enough samples for the acoustic encoder.
        padding=max(0,rate//2-result.getnframes())
        if padding:result.writeframesraw(bytes(2*padding))


def fixed_source_reference(folder,person,sample,timed,aligned):
    """Choose a single clean reference per person, including a persistent fallback decision."""
    if person is None:return None
    import fcntl
    # Re-evaluate old preset choices while retaining the person's established ID.
    base=folder/'index-references-v2'
    base.mkdir(exist_ok=True)
    marker=base/f'{person}.json'
    recording=base/f'{person}.wav'
    with (base/f'{person}.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if marker.exists():
            saved=read(marker)
            if not saved['source']:return None
            if recording.is_file():return recording
            a,b=saved['span']
            tmp=recording.with_suffix('.tmp')
            try:
                source_prompt(folder,dict(start_s=a,end_s=b),tmp)
                tmp.replace(recording)
            finally:tmp.unlink(missing_ok=True)
            return recording
        span=None
        # A high speaking pitch alone is insufficient evidence for a preset.
        # Use this person's clean original in any register when we can verify it.
        if aligned and sample is not None:
            vector,pitch,_=sample
            a,b=timed['start_s'],timed['end_s']
            rows=[]
            layout=SceneLayout(folder)
            for block in layout.covering(a,b):
                path=folder/f'{block}.json'
                if path.exists():
                    for row in read(path)['voices']:
                        x,y=layout.start(block)+row['start'],layout.start(block)+row['end']
                        score=float(vector@np.asarray(row['embedding']))
                        compatible=score>=.48 and abs(12*math.log2(max(1.,row['pitch'])/pitch))<4.5
                        rows.append((x,y,compatible))
            inside=[ok for x,y,ok in rows if min(b,y)-max(a,x)>.50]
            if b-a>=2.4 and inside and all(inside):
                span=(a,min(a+8.,b))
            else:
                # A subtitle can include a cut or a raised word. Use only
                # agreeing consecutive windows touching the verified utterance.
                pairs=[(max(0.,min(b,v)-max(a,x)),x,v)
                       for (x,y,ok),(u,v,also) in zip(rows,rows[1:])
                       if ok and also and abs(u-y)<.03 and v-x>=4. and min(b,v)>max(a,x)]
                if pairs:
                    _,left,right=max(pairs)
                    span=(left,right)
        if span:
            tmp=base/f'.{person}.{os.getpid()}.wav'
            try:
                source_prompt(folder,dict(start_s=span[0],end_s=span[1]),tmp)
                tmp.replace(recording)
            finally:tmp.unlink(missing_ok=True)
        put(marker,dict(source=bool(span),span=span))
        return recording if span else None


def performance_text(text,source):
    # Quotation marks are for the displayed transcript. The native normalizer
    # turns them into apostrophes, which can produce an extra voiced syllable.
    spoken=text.translate(str.maketrans('','','“”「」『』'))
    if spoken.count('"') and spoken.count('"')%2==0:spoken=spoken.replace('"','')
    if source.rstrip().endswith('?') and not spoken.rstrip().endswith(('？','?','！','!')):
        spoken=spoken.rstrip('。. ')+'？'
    return spoken


class IndexVoice:
    def __init__(self,clock=None):
        bank=read(REFERENCE.parent/'bank.json')['templates']
        refs={voice:scene_reference(voice) for voice in [*EXTRA,*(r['id'] for r in bank)]}
        self.model,self.rate,self.chunks=load_engine('index','singlebeam',refs)
        self.clock=clock or WordClock()
        self.analysis=ThreadPoolExecutor(max_workers=1,thread_name_prefix='source-emphasis')

    def close(self):
        self.analysis.shutdown(wait=True,cancel_futures=True)
        self.clock.close()

    def generate(self,text,voice,emotion,strength=.8,duration_factor=1.,speaker_prompt=None,source_level=None):
        random.seed(42)
        np.random.seed(42)
        torch.manual_seed(42)
        parts=[]
        first=None
        with torch.inference_mode():
            for chunk in self.chunks(text,voice,0,emotion=emotion,emotion_strength=strength,duration_factor=duration_factor,speaker_prompt=speaker_prompt):
                if first is None:first=time.time()
                parts.append(chunk)
        if not parts:raise ValueError('Index 配音为空')
        samples=np.concatenate(parts)
        if not np.isfinite(samples).all() or len(samples)>self.rate*90:
            raise ValueError('Index 配音异常')
        factor=math.gcd(self.rate,24000)
        samples=resample_poly(samples,24000//factor,self.rate//factor)
        if source_level is not None:
            level=speech_level(samples,24000)
            if level:
                # One gain for the complete take preserves its native accent and dynamics.
                samples*=min(1.,max(.40,source_level/level),.94/max(.94,float(np.max(np.abs(samples)))))
        return (np.clip(samples,-1,1)*32767).astype('<i2'),first

    def warm(self):
        from voice_check import encoder
        self.clock.start()
        encoder()
        pcm,_=self.generate('准备好了。','zh-first',scene_reference('zh-first')[0])
        if not np.any(pcm):raise ValueError('Index 预热没有生成声音')
        self.clock.finish_warm()
        return len(pcm)

    def render(self,text,folder,shape,unit,work,word_links=(),alternate_text=None,next_unit=None,stops=()):
        text, notes = split_directions(text)
        if not text:
            raise ValueError('这句只有字幕提示，没有可朗读的台词')
        if notes:
            word_links = [dict(link,char_start=text.index(link['zh'])) for link in word_links
                          if link['zh'] and text.count(link['zh']) == 1]
        if alternate_text:
            alternate_text, _ = split_directions(alternate_text)
        # A unique path per job and cue also avoids the SDK reusing its prior emotion embedding.
        prompt=work.with_suffix('.source.wav')
        timed=unit
        matched=self.clock.timing(folder,unit)
        if next_unit:self.clock.prefetch(folder,next_unit,stops)
        next_onset=None
        if matched:
            real=dict(unit,start_s=max(0,matched[0]-.035),end_s=matched[1]+.045)
            adjusted=profile(folder,real,cast=False)
            if adjusted is not None:
                timed,shape=real,adjusted
                next_onset=matched[2]
        try:
            source_prompt(folder,timed,prompt)
            digest=hashlib.sha256(prompt.read_bytes()).hexdigest()
            with wave.open(str(prompt),'rb') as recording:
                english=np.frombuffer(recording.readframes(recording.getnframes()),dtype='<i2').astype('float32')/32768
            source_scores=None
            if word_links and timed is not unit:
                words=matched_words(folder,unit,timed['start_s'],timed['end_s'])
                source_scores=self.analysis.submit(score_words,english,44100,words)
            sample=None
            length=timed['end_s']-timed['start_s']
            if shape['pitch'] and length>=.35 and np.max(np.abs(english))>.009:
                from voice_check import embedding
                sample=supported_sample(folder,timed['start_s'],timed['end_s'],embedding(english,44100),shape['pitch'])
            person,voice=bind(folder,unit,sample,aligned=True)
            shape=dict(shape,person=person,voice=voice)
            reference=fixed_source_reference(folder,person,sample,timed,timed is not unit)
            upper=voice in ('zh-mid-03','zh-high-04','zh-mimo-w')
            strength=.55 if upper else .75
            pitch_span=shape.get('pitch_span')
            if pitch_span is not None and timed is not unit:
                movement=min(1.,max(0.,(pitch_span-3.)/6.))
                if upper:
                    # A very short name has little acoustic evidence. Long turns
                    # can drift into a high register if a single accent dominates.
                    spoken_chars=sum(c.isalnum() for c in text)
                    if length>=1. or spoken_chars>3:
                        ceiling=.65 if length>=4. else .82
                        strength=min(ceiling,round(.65+.17*movement,2))
                elif pitch_span>=6.:
                    strength=.85
            source_level=speech_level(english,44100) if reference else None
            def take(script):
                raw,first=self.generate(performance_text(script,unit['source_text']),voice,prompt,strength,
                                        speaker_prompt=reference,source_level=source_level or None)
                if upper:raw=soften_sibilants(raw)
                pcm,alignment=natural_take(raw,24000,shape,timed,next_onset)
                if not alignment:raise ValueError('中文配音中没有检测到人声')
                return pcm,first,alignment

            tts_start=time.time()
            pcm,first,alignment=take(text)
            if alternate_text and timed is not unit and len(pcm)/24000>length+.45:
                # Pick a complete natural reading. Slow or fast audio never competes.
                try:
                    short_pcm,short_first,short_alignment=take(alternate_text)
                except ValueError:
                    short_pcm=None
                def mismatch(samples):
                    difference=len(samples)/24000-length
                    return abs(difference)*(1.6 if difference>0 else 1.)
                if short_pcm is not None and mismatch(short_pcm)<mismatch(pcm):
                    pcm,first,alignment=short_pcm,short_first,short_alignment
                    text=alternate_text
                    word_links=[dict(link,char_start=text.index(link['zh'])) for link in word_links
                                if link['zh'] and text.count(link['zh'])==1]
            tts_end=time.time()
        finally:
            prompt.unlink(missing_ok=True)
        emphasis=None
        if source_scores is not None and word_links:
            focus=choose_focus(source_scores.result(),word_links,text)
            if focus:
                aligned=work.with_suffix('.alignment.wav')
                try:
                    with wave.open(str(aligned),'wb') as out:
                        out.setparams((1,2,24000,0,'NONE','not compressed'))
                        out.writeframes(pcm.tobytes())
                    pcm,emphasis=render_focus(pcm,24000,text,focus,self.clock.mandarin(aligned,text))
                finally:
                    aligned.unlink(missing_ok=True)
        return pcm,first,dict(engine='IndexTTS-2.5',emotion_source_sha256=digest,
                              word_clock=dict(device=self.clock.device,blocks=self.clock.used),
                              tts_window=[tts_start,tts_end],
                              speaker_reference='original' if reference else 'mandarin',
                              speaker_reference_sha256=hashlib.sha256(reference.read_bytes()).hexdigest() if reference else scene_reference(voice)[2],
                              emotion_alpha=strength,duration_factor=1.,spoken_text=text,word_emphasis=emphasis,scene=shape,alignment=alignment,play_start=timed['start_s'],
                              turn=dict(person=person,end=timed['end_s']) if timed is not unit and sample is not None and person is not None else None,
                              play_end=timed['end_s'],matched_words=timed is not unit)


def speech_level(samples,rate):
    hop=round(rate*.04)
    frames=len(samples)//hop
    if not frames:return None
    rms=np.sqrt(np.mean(samples[:frames*hop].reshape(frames,hop)**2,axis=1))
    active=rms[rms>max(.003,float(np.percentile(rms,90))*.12)]
    return float(np.percentile(active,70)) if len(active) else None


def soften_sibilants(pcm):
    # Attenuate only treble-heavy consonants, leaving the pitch contour and vowels intact.
    x=pcm.astype('float32')
    bright=sosfilt(butter(2,4300,fs=24000,btype='highpass',output='sos'),x)
    hop=240
    pad=(-len(x))%hop
    def power(samples):return np.mean(np.pad(samples,(0,pad)).reshape(-1,hop)**2,axis=1)
    ratio=power(bright)/np.maximum(power(x),1.)
    cut=np.clip((ratio-.10)*1.2,0,.35)
    envelope=np.interp(np.arange(len(x)),(np.arange(len(cut))+.5)*hop,cut)
    return np.clip(x-bright*envelope,-32768,32767).astype('<i2')
