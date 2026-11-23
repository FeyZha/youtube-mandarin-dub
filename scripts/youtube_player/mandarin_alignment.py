"""Word timing for known Mandarin text using the worker's existing Whisper weights."""
import unicodedata

import numpy as np
from faster_whisper.audio import pad_or_trim
from faster_whisper.tokenizer import Tokenizer


def align_mandarin(model, samples, text):
    """Return character offsets into text, without asking ASR to rewrite the dialogue."""
    tokenizer=Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task='transcribe', language='zh')
    pieces=[]
    ids=[]
    for i,c in enumerate(text):
        if unicodedata.category(c)[0] not in ('L','N'):
            continue
        char_ids=tokenizer.encode(c)
        pieces.append((i,len(ids),len(ids)+len(char_ids)))
        ids.extend(char_ids)
    if not ids or not len(samples) or len(samples)>16000*28:
        return []
    features=model.feature_extractor(samples)
    frames=features.shape[-1]
    encoded=model.encode(pad_or_trim(features))
    result=model.model.align(encoded,tokenizer.sot_sequence,[ids],frames,median_filter_width=7)[0]
    pairs=np.asarray(result.alignments)
    jumps=np.r_[True,np.diff(pairs[:,0])!=0]
    edges=pairs[jumps,1]/model.tokens_per_second
    if len(edges)!=len(ids)+1:
        return []
    confidence=np.asarray(result.text_token_probs)
    return [dict(i=i,start=round(float(edges[a]),3),end=round(float(edges[b]),3),
                 confidence=round(float(confidence[a:b].mean()),3)) for i,a,b in pieces]
