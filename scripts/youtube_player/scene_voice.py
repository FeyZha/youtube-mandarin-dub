"""Bind a caption to the original voice range, phrasing and spoken time."""
import math
from statistics import median

from dub_queue import read
from scene_layout import SceneLayout
from voice_cast import assign


def profile(folder,unit,*,cast=True):
    start,end=unit['start_s'],unit['end_s']
    frames=[]
    windows=[]
    layout=SceneLayout(folder)
    for block in layout.covering(start,end):
        path=folder/f'{block}.json'
        if not path.is_file():return None
        meta=read(path)
        origin=layout.start(block)
        frames.extend((origin+t,r,p) for t,r,p in meta['frames'] if start<=origin+t<end)
        for w in meta['voices']:
            left,right=origin+w['start'],origin+w['end']
            overlap=max(0,min(end,right)-max(start,left))
            if overlap:windows.append((overlap,w))
    person,voice=assign(folder,unit,windows) if cast else (None,None)
    if not frames:return dict(person=person,voice=voice,style='conversational',start=start,end=end,pitch=None,breaks=[])
    levels=sorted(r for _,r,_ in frames)
    gate=max(.0025,levels[int(.87*(len(levels)-1))]*.075)
    spoken=[(t,p) for t,r,p in frames if r>gate]
    pitches=sorted(p for _,p in spoken if p)
    pitch=median(pitches) if len(pitches)>=5 else None
    # Use the surrounding speech when a short word has too little pitch evidence.
    if pitch is None or (cast and 155<=pitch<=180):
        block=layout.index((start+end)/2)
        context=[p for t,r,p in read(folder/f'{block}.json')['frames'] if p and r>gate and abs(t+layout.start(block)-(start+end)/2)<5]
        if len(context)>=8:pitch=median(context)
    text=unit['source_text']
    spread=(12*math.log2(pitches[int(.85*(len(pitches)-1))]/pitches[int(.15*(len(pitches)-1))]) if pitches else 0)
    style='question' if '?' in text else 'animated' if '!' in text or spread>=6 else 'conversational'
    pitch_span=round(spread,2) if len(pitches)>=5 else None
    if len(spoken)<4:return dict(person=person,voice=voice,style=style,start=start,end=end,pitch=pitch,pitch_span=pitch_span,breaks=[])
    left=max(start,spoken[0][0]-.06)
    right=min(end,spoken[-1][0]+.10)
    breaks=[((a+b)/2,b-a) for (a,_),(b,_) in zip(spoken,spoken[1:]) if b-a>=.36 and a-left>.45 and right-b>.45]
    return dict(person=person,voice=voice,style=style,start=left,end=max(left+.12,right),pitch=pitch,pitch_span=pitch_span,breaks=breaks)


def natural_take(pcm,rate,shape,unit,next_onset):
    """Trim only the silent edges, preserving the model's phrasing and breaths."""
    import numpy as np
    hop=round(.01*rate)
    frames=len(pcm)//hop
    if not frames:return pcm,{}
    blocks=pcm[:frames*hop].reshape(-1,hop).astype('float32')
    rms=np.sqrt(np.mean(blocks**2,axis=1))
    voice=np.flatnonzero(rms>max(100.,np.percentile(rms,85)*.035))
    if not len(voice):return pcm,{}
    first=max(0,(voice[0]-4)*hop)
    last=min(len(pcm),(voice[-1]+7)*hop)
    take=pcm[first:last]
    return take,dict(raw_voice_s=len(take)/rate,source_voice_s=shape['end']-shape['start'],
                     end_gap_s=unit['end_s']-unit['start_s']-len(take)/rate,
                     phrase_tempos=[1.],next_source_onset=next_onset)


def fit(pcm,rate,shape,unit,*,conversation=False,next_onset=None,aligned_dialogue=False,spoken_chars=0):
    """Place phrases at source pauses; FFmpeg atempo preserves the voice's pitch."""
    import numpy as np
    import subprocess
    span=shape['end']-shape['start']
    hop=round(.02*rate)
    pcm=np.asarray(pcm,dtype='<i2')
    frames=len(pcm)//hop
    if not frames:return pcm,{}
    energy=np.sqrt(np.mean(pcm[:frames*hop].reshape(-1,hop).astype('float32')**2,axis=1))
    gate=max(105.,np.percentile(energy,80)*.055)
    loud=np.flatnonzero(energy>gate)
    if not len(loud):return pcm,{}
    first=max(0,(loud[0]-2)*hop)
    last=min(len(pcm),(loud[-1]+4)*hop)
    cuts=[0]
    anchors=[shape['start']]
    pause_room={}
    breaks=list(shape['breaks'])
    # Where English has continuous speech but Chinese has independent clauses,
    # distribute their starts through the available speech, instead of leaving
    # the entire timing difference after the last clause.
    chinese_pauses=[((a+b)*hop//2,b-a) for a,b in zip(loud,loud[1:]) if b-a>=6 and a*hop-first>.4*rate and last-b*hop>.4*rate]
    natural_end=(last-first)/rate
    for cut,width in chinese_pauses:
        fraction=(cut-first)/(last-first)
        projected=shape['start']+fraction*span
        nearby=[(abs(t-projected),t,seconds) for t,seconds in breaks if abs(t-projected)<min(1.6,span*.20)]
        anchor=min(nearby)[1] if nearby else projected
        if anchor-anchors[-1]>=.65 and (nearby or (not conversation and span-natural_end>1.0)):
            cuts.append(cut-first)
            anchors.append(anchor)
            if aligned_dialogue and nearby:
                pause_room[cut-first]=max(0.,min(nearby)[2]-width*hop/rate)
    cuts.append(last-first)
    anchors.append(shape['end'])
    chunks=[]
    elapsed=0
    rates=[]
    extra=0.
    if conversation and next_onset is not None:
        gap=max(0.,next_onset-unit['end_s'])
        extra=max(0.,min(1.05,gap*.7,gap-.15))
    for a,b,left,right in zip(cuts,cuts[1:],anchors,anchors[1:]):
        speech=pcm[first+a:first+b]
        gap=max(0,round((left-unit['start_s'])*rate)-elapsed)
        if a in pause_room:
            # Keep the English breath once; the Chinese audio may already contain it.
            gap=min(gap,round(pause_room[a]*rate))
            left=unit['start_s']+(elapsed+gap)/rate
        budget=max(.15,right-left)
        duration=len(speech)/rate
        if b==cuts[-1] and duration>budget:
            # Borrow room only to avoid rushing. Do not stretch into the original breath.
            budget=min(duration,budget+extra)
        minimum=1.
        if aligned_dialogue and budget>=1.4 and duration>=1.15 and budget-duration>.18:
            # A long, fast delivery can slow slightly more. Leave an already slow
            # voice near its usual cadence even when the translation is very short.
            minimum=max(.80,min(1.,3.2*natural_end/spoken_chars)) if spoken_chars and natural_end>=5. else .84
            if b==cuts[-1] and next_onset is not None:
                budget=min(budget,max(duration,next_onset-left-.08))
        tempo=(min(1.24,max(minimum,duration/budget)) if conversation
               else min(1.14,max(.80,len(speech)/rate/budget)))
        if .975<tempo<1.025:tempo=1.
        if tempo!=1.:
            audio=subprocess.run(['ffmpeg','-v','error','-nostdin','-f','s16le','-ar',str(rate),'-ac','1',
                '-i','pipe:0','-af',f'atempo={tempo:.5f}','-f','s16le','pipe:1'],input=speech.tobytes(),
                stdout=subprocess.PIPE,check=True,timeout=10).stdout
            if audio:speech=np.frombuffer(audio,dtype='<i2')
        if gap:chunks.append(np.zeros(gap,dtype='<i2'))
        chunks.append(speech)
        elapsed+=gap+len(speech)
        rates.append(round(tempo,3))
    alignment=dict(raw_voice_s=round(natural_end,3),source_voice_s=round(span,3),
                   end_gap_s=round(shape['end']-unit['start_s']-elapsed/rate,3),phrase_tempos=rates)
    if conversation:
        alignment.update(next_source_onset=next_onset,extra_budget_s=round(extra,3))
    return np.concatenate(chunks),alignment
