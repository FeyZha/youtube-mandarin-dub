"""Transfer audible word prominence through semantic links into a full Mandarin take."""
from difflib import SequenceMatcher
import math
import re

import numpy as np
from scipy.signal import correlate, find_peaks, resample_poly

from dub_queue import read
from speech_words import tokens
from scene_layout import SceneLayout


def matched_words(folder,unit,left,right):
    track=[]
    for n in SceneLayout(folder).covering(left,right):
        cache=folder/f'{n}.words-v1.json'
        if cache.is_file():
            for a,b,w in read(cache):
                if left<=(a+b)/2<=right:
                    track.extend((token,max(0.,a-left),min(right,b)-left) for token in tokens(w))
    source=tokens(unit['source_text'])
    matches=SequenceMatcher(None,source,[w for w,_,_ in track],autojunk=False).get_matching_blocks()
    return [(x.a+i,*track[x.b+i]) for x in matches for i in range(x.size)]


def score_words(waveform,rate,words):
    """Score acoustic contrasts within one speaker's turn, not across speakers."""
    g=math.gcd(rate,8000)
    y=resample_poly(waveform.astype('float32'),8000//g,rate//g)
    rms=[]; pitches=[]; centers=[]
    window=np.hanning(320)
    for at in range(0,len(y)-319,80):
        frame=y[at:at+320]
        level=float(np.sqrt(np.mean(frame**2)))
        z=(frame-frame.mean())*window
        ac=correlate(z,z,method='fft')[319:]
        peaks=find_peaks(ac)[0]
        peaks=peaks[(peaks>=18)&(peaks<=112)]
        good=peaks[ac[peaks]>=max(.48*ac[0],.90*np.max(ac[peaks]))] if len(peaks) and ac[0]>1e-8 else []
        rms.append(level);pitches.append(8000/good[0] if len(good) and level>.002 else np.nan)
        centers.append((at+160)/8000)
    t=np.asarray(centers); energy=np.asarray(rms); pitch=np.asarray(pitches)
    records=[]
    for i,word,a,b in words:
        ix=(t>=a)&(t<b)
        if ix.sum()<3:continue
        lvl=float(np.percentile(energy[ix],72))
        if lvl<.0025:continue
        hz=pitch[ix & np.isfinite(pitch)]
        syllables=len(re.findall(r'[aeiouy]+',word.lower().removesuffix('e'))) or 1
        records.append(dict(i=i,en=word,start=a,end=b,db=20*math.log10(lvl),
                            f0=float(np.percentile(hz,72)) if len(hz)>=3 else None,
                            per_syllable=min(.5,max(.055,(b-a)/syllables))))
    if not records:return []
    db=np.median([r['db'] for r in records])
    f0s=[r['f0'] for r in records if r['f0']]
    f0=np.median(f0s) if f0s else None
    dur=np.median([r['per_syllable'] for r in records])
    for r in records:
        height=12*math.log2(r['f0']/f0) if f0 and r['f0'] else 0.
        r['score']=round(float(np.clip(r['db']-db,-10,10)+.45*np.clip(height,-6,6)
                          +1.8*math.log2(r['per_syllable']/dur)),2)
    return records


def choose_focus(records,links,text):
    candidates=[]
    for r in records:
        link=next((x for x in links if x.get('word_start')==r['i'] and tokens(x.get('en',''))[:1]==[r['en']]),None)
        if not link:continue
        offset=link['char_start'];phrase=link['zh']
        if not phrase or text[offset:offset+len(phrase)]!=phrase:continue
        if r['en'].lower() in {'is','are','was','were','then','so','these','those','doing'} and r['score']<10:
            continue
        # English fillers often begin at a pitch reset without carrying a contrast.
        # Still allow them through when the acoustic evidence is strong.
        score=r['score']-(2.8 if r['en'] in ('oh','ah','uh','um','and','of','with','for','to','a','the') else 0.)
        candidates.append((score,link))
    candidates.sort(key=lambda p:p[0],reverse=True)
    if len(records)<2 or not candidates or candidates[0][0]<1.25:return None
    score,link=candidates[0]
    return dict(link,score=round(score,2))


def render_focus(pcm,rate,text,focus,boundaries):
    """Accent the aligned syllables while preserving the native waveform everywhere else."""
    start=focus['char_start'];end=start+len(focus['zh'])
    chars=[r for r in boundaries if start<=r['i']<end]
    if not chars or np.median([r['confidence'] for r in chars])<.15:return pcm,None
    a=max(0,round(chars[0]['start']*rate));b=min(len(pcm),round(chars[-1]['end']*rate))
    if b-a<.055*rate or b-a>.8*len(pcm):return pcm,None
    left,right=a,b
    amplitude=min(2.7,.85+.20*max(0.,focus['score']))
    raw=pcm.astype('float64')
    ramp=max(1,min(round(.04*rate),(right-left)//3))
    env=np.zeros(len(raw))
    env[left:right]=1.
    env[left:left+ramp]=.5-.5*np.cos(np.linspace(0,np.pi,ramp))
    env[right-ramp:right]=.5+.5*np.cos(np.linspace(0,np.pi,ramp))
    boosted=raw*10**(amplitude*env/20)
    # A soft saturation curve for peaks, without normalizing the whole performance.
    knee=28500.
    z=np.abs(boosted)
    hot=(env>0)&(z>knee)
    boosted[hot]=np.sign(boosted[hot])*(knee+(32766-knee)*np.tanh((z[hot]-knee)/(32766-knee)))
    info=dict(source=focus['en'],target=focus['zh'],score=focus['score'],before_s=[a/rate,b/rate],
              after_s=[left/rate,right/rate],gain_db=round(amplitude,2))
    return np.rint(boosted).astype('<i2'),info
