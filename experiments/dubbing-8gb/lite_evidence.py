"""Restore a caption boundary only when nearby words and the original recording agree."""
from difflib import SequenceMatcher
import re
import time

from dub_queue import read
from scene_layout import SceneLayout


QUOTE = re.compile(r"\b(?:say|ask|wonder)(?:ed|s)?\s+why\s+(?=(?:their|my|your|his|her|the|that|they|we|I)\b)", re.I)
WORD = re.compile(r"[a-z0-9]+(?:['’][a-z0-9]+)*", re.I)


def acoustic_windows(folder, left, right):
    layout = SceneLayout(folder)
    windows = []
    for i in layout.covering(left,right):
        path = folder/f'{i}.json'
        if path.is_file():
            origin = layout.start(i)
            windows.extend((origin+r['start'], origin+r['end'], r) for r in read(path).get('voices', []))
    return windows


def changes(windows, left, right):
    def similarity(a,b):
        return sum(x*y for x,y in zip(a['embedding'],b['embedding']))
    edges = []
    for prev, a, b, following in zip(windows,windows[1:],windows[2:],windows[3:]):
        at = b[0]
        # The adaptive separator omits the last fraction of a block when
        # there is too little voiced material to measure a speaker embedding.
        if not left+.65 < at < right-.65 or max(a[0]-prev[1], b[0]-a[1], following[0]-b[1]) > .8:
            continue
        within=min(similarity(prev[2],a[2]),similarity(b[2],following[2]))
        across=max(similarity(a[2],b[2]),similarity(prev[2],following[2]))
        if within >= .40 and across < .31 and within-across >= .18:
            edges.append(at)
    return edges


def unpunctuated_turn(unit):
    source = unit['source_text']
    return len(source.split()) >= 9 and not re.search(r'[.!?]',source) and not unit.get('speaker_label')


def source_parts(folder, unit, stops=(), timeout=5.0):
    source = unit['source_text']
    quote = QUOTE.search(source)
    raw = unpunctuated_turn(unit)
    if not (quote or raw) or folder is None:
        return []
    left, right = unit['start_s'], unit['end_s']
    layout = SceneLayout(folder)
    blocks = list(layout.covering(left,right))
    # A question followed by a new first-person clause can contain the
    # answer in the same caption. Its last acoustic block is often still
    # being separated while the translator is already reading the question.
    likely_reply = raw and re.search(r'\b(?:when|how|where|why|what) (?:did|do|would|can) you\b.*'
                                     r'\bI (?:needed|wanted|was|had|started|thought|felt)\b',source,re.I)
    deadline = time.monotonic()+timeout*(2 if likely_reply else 1)
    while True:
        if any(p.exists() for p in stops):
            return []
        windows = acoustic_windows(folder,left-3,right+3)
        edges = changes(windows,left,right) if raw else []
        if not quote and not edges and all((folder/f'{i}.json').exists() for i in blocks):
            return []
        paths = [folder/f'{i}.words-v1.json' for i in blocks]
        if (quote or edges) and all(p.is_file() and read(p) for p in paths):
            break
        if time.monotonic() >= deadline:
            return []
        time.sleep(.05)
    rows = [row for p in paths for row in read(p) if row[1]>=left-2 and row[0]<=right+2]
    original = list(WORD.finditer(source))
    norm = lambda s: s.casefold().replace('’',"'")
    actual = [(norm(m[0]), a,b,w) for a,b,w in rows for m in WORD.finditer(w)]
    matches = SequenceMatcher(None,[norm(m[0]) for m in original],[x[0] for x in actual],autojunk=False)
    mapping = {m.a+j:m.b+j for m in matches.get_matching_blocks() for j in range(m.size)}
    if len(mapping) < .75*len(original):
        return []
    cuts = []
    for i in range(1,len(original)):
        if i not in mapping or mapping.get(i-1) != mapping[i]-1:
            continue
        a,b = actual[mapping[i-1]], actual[mapping[i]]
        at = (a[2]+b[1])/2
        gap = b[1]-a[2]
        if not left+.35 < at < right-.35:
            continue
        if quote and a[0]=='why' and original[i].start()==quote.end() and gap>=.4:
            cuts.append((i,a[2],b[1],'question_pause'))
        elif edges and any(abs(at-e)<=1.4 for e in edges) and gap>=.14 and re.search(r'[.!?]$',a[3]):
            cuts.append((i,a[2],b[1],'speaker_change'))
    if not cuts:
        return []
    parts = []
    begin, start = 0,left
    for i,end,onset,reason in cuts:
        body = source[begin:original[i].start()].rstrip()
        if reason=='question_pause':
            body = body.rstrip(',.;')+'?'
        parts.append(dict(source_text=body,start_s=start,end_s=end,boundary=reason))
        begin,start = original[i].start(),onset
    parts.append(dict(source_text=source[begin:],start_s=start,end_s=right))
    return parts
