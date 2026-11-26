"""Use the caption's speaker identity when the recording has an explicit name."""
import hashlib
import math
import os

from lite_evidence import acoustic_windows
from voice_cast import bind, observation, supported_sample


def local_sample(folder, start, end, vector, pitch):
    rows=[(min(end,b)-max(start,a),r) for a,b,r in acoustic_windows(folder,start,end)
          if min(end,b)-max(start,a) >= .6 and min(end,b)-max(start,a) >= .6*(b-a)]
    sample=observation(rows)
    if sample and sample[2] >= 1.8:
        return sample
    return supported_sample(folder,start,end,vector,pitch)


def acoustic_reference(original, folder, person, sample, timed, aligned):
    # A clean separated window can establish someone's voice before English
    # word alignment is ready. The shared selector still validates every window.
    bank=folder/'index-references-v2'
    marker=bank/f'{person}.json'
    if person is not None and not marker.exists() and ('speaker_onset' in timed or 'speaker_offset' in timed):
        # Never enrol the tail of the host's question as the guest's voice.
        from dub_queue import put
        from index_voice import source_prompt
        if not sample:
            return None
        vector,pitch,_=sample
        a,b=timed['start_s'],timed['end_s']
        left=max(0.,a-2.5,timed.get('speaker_onset',0.))
        right=min(b+2.5,timed.get('speaker_offset',b+2.5))
        spans=[]
        for x,y,row in acoustic_windows(folder,left,right):
            if min(y,right)<=max(x,left) or float(vector@row['embedding'])<.48 or abs(12*math.log2(row['pitch']/pitch))>=4.5:
                continue
            start,end=max(x,left),min(y,right)
            if spans and abs(start-spans[-1][1])<.03:
                spans[-1]=(spans[-1][0],end)
            else:
                spans.append((start,end))
        eligible=[(x,y) for x,y in spans if y-x>=2.4 and min(y,b)-max(x,a)>.65]
        if not eligible:
            return None
        x,y=max(eligible,key=lambda span:min(b,span[1])-max(a,span[0]))
        bank.mkdir(exist_ok=True)
        recording=marker.with_suffix('.wav')
        temp=bank/f'.{person}.{os.getpid()}.wav'
        try:
            source_prompt(folder,dict(start_s=x,end_s=y),temp)
            temp.replace(recording)
            put(marker,dict(source=True,span=[x,y]))
        finally:
            temp.unlink(missing_ok=True)
        return recording
    # For a brief opening word the shared selector can still find two adjacent
    # agreeing windows. Keep its first verified reference across later lines.
    return original(folder,person,sample,timed,aligned or sample is not None)


def bind_caption_speaker(folder, unit, sample, *, aligned=False):
    label = unit.get('speaker_label')
    if not label:
        bank=folder/'lite-acoustic-cast'
        bank.mkdir(exist_ok=True)
        person,voice=bind(bank,unit,sample,aligned=aligned)
        return (f'lite-{person}' if person is not None else None),voice
    # Keep a brief named reply out of the preceding anonymous speaker's table.
    # An explicit identity can use that person's saved reference across seeks.
    key = hashlib.sha256(label.casefold().encode('utf8')).hexdigest()[:20]
    bank = folder / 'caption-speakers' / key
    bank.mkdir(parents=True, exist_ok=True)
    _, voice = bind(bank, unit, sample, aligned=aligned)
    return 'caption-'+key, voice
