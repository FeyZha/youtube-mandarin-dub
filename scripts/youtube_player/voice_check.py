"""Check the rendered Mandarin against this person's fixed voice before playback."""
from functools import lru_cache
import sys

import numpy as np
import soundfile as sf
import torch

from narrator import scene_reference
from scene_voice import fit


@lru_cache(maxsize=1)
def encoder():
    sys.path.insert(0,'/srv/ai/services/speech-sources/fireredtts3-official')
    from fireredtts3.campp.campp import CamppEmbedding
    return CamppEmbedding('/srv/ai/models/FireRedTTS3/campp/campplus_voxceleb.bin').eval()


def embedding(pcm,rate):
    samples=torch.from_numpy(np.asarray(pcm,dtype='float32').copy())[None]
    with torch.inference_mode():
        vector=encoder()(samples,rate).numpy().ravel()
    return vector/max(1.e-8,np.linalg.norm(vector))


@lru_cache(maxsize=8)
def reference_embedding(voice):
    data,rate=sf.read(scene_reference(voice)[0],dtype='float32',always_2d=True)
    return embedding(data.mean(axis=1),rate)


def checked_take(synthesize,shape,unit):
    voice=shape['voice']
    strengths=(2.5,1.8) if voice=='zh-low-01' else (1.8,1.)
    takes=[]
    checks=[]
    for strength in strengths:
        raw,first,removed=synthesize(strength)
        pcm,alignment=fit(raw,24000,shape,unit)
        if not alignment:raise ValueError('中文配音中没有检测到人声')
        gap=abs(alignment['end_gap_s'])
        similarity=None
        if alignment['raw_voice_s']>=.7:
            similarity=float(embedding(raw.astype('float32')/32768.,24000)@reference_embedding(voice))
        # Sub-second interjections give unreliable speaker embeddings. Rerender
        # for a measurable duration error there, rather than chasing noise.
        score=(similarity or 0.)-.09*max(0.,gap-.35)
        checks.append(dict(strength=strength,similarity=round(similarity,3) if similarity is not None else None,
                           end_gap_s=alignment['end_gap_s']))
        takes.append((score,pcm,first,removed,alignment))
        if gap<=.85 and (alignment['raw_voice_s']<1.2 or (similarity is not None and similarity>=.68)):break
    choice=max(range(len(takes)),key=lambda i:takes[i][0])
    _,pcm,first,removed,alignment=takes[choice]
    return pcm,first,removed,dict(scene=shape,alignment=alignment,voice_check=dict(chosen=choice,takes=checks))
