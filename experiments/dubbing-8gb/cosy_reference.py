"""Recover a source reference when neighboring clips agree despite expressive pitch changes."""
from pathlib import Path
import os

import numpy as np

from dub_queue import put, read
from lite_cast import acoustic_reference
from lite_evidence import acoustic_windows


def matching_span(windows, vector, unit):
    left = max(unit['start_s'], unit.get('speaker_onset', 0.))
    right = min(unit['end_s'], unit.get('speaker_offset', unit['end_s']))
    spans = []
    for (a,b,first), (c,d,second) in zip(windows, windows[1:]):
        if abs(b-c) > .03 or min(right,b)-max(left,a) < .65 or min(right,d)-max(left,c) < .65:
            continue
        one, two = np.asarray(first['embedding']), np.asarray(second['embedding'])
        if min(float(vector@one), float(vector@two), float(one@two)) < .60:
            continue
        start, end = max(left,a), min(right,d)
        if end-start >= 2.4:
            spans.append((start,end))
    return max(spans,key=lambda s:s[1]-s[0],default=None)


def cosy_reference(original, folder, person, sample, unit, aligned):
    chosen = acoustic_reference(original,folder,person,sample,unit,aligned)
    if chosen or person is None or sample is None:
        return chosen
    windows = acoustic_windows(folder,unit['start_s'],unit['end_s'])
    span = matching_span(windows,sample[0],unit)
    if span is None:
        return None
    import fcntl
    from index_voice import source_prompt
    bank = Path(folder)/'index-references-v2'
    bank.mkdir(exist_ok=True)
    marker = bank/f'{person}.json'
    recording = marker.with_suffix('.wav')
    with (bank/f'{person}.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if marker.is_file() and read(marker).get('source') and recording.is_file():
            return recording
        temp = bank/f'.{person}.{os.getpid()}.wav'
        try:
            source_prompt(folder,dict(start_s=span[0],end_s=span[1]),temp)
            temp.replace(recording)
            put(marker,dict(source=True,span=span,method='adjacent_speaker_embeddings'))
        finally:
            temp.unlink(missing_ok=True)
        return recording
