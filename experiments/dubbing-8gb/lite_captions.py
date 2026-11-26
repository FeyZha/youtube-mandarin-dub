"""Prepare explicit caption turns and keep stage directions outside the dialogue."""
import html
import re
from bisect import bisect_right

from caption_directions import BRACKETS, split_directions as shared_directions


BOOING = re.compile(r'(?:audience|crowd) (?:booing|boos)|booing|boos|'
                    r'(?:观众(?:们|席)?(?:发出|一片|在)?)?(?:起哄(?:声)?|嘘声(?:一片)?|喝倒彩)', re.I)
NAME = r"[A-Z][a-zA-Z'’.\-]*(?: [A-Z][a-zA-Z'’.\-]*){0,3}"
TAG = re.compile(r'\[(' + NAME + r')\][ \t]+')
# Mid-sentence dashes and hyphenated words belong to the speaker. A bare dash
# after a sentence is a dialogue turn when the same cue uses a named speaker.
LABELED_DASH = re.compile(r'(?<!\S)-[ \t]+(?=\[' + NAME + r'\][ \t]+)')
LINE_DASH = re.compile(r'^[ \t]*-[ \t]+', re.M)
DIALOGUE_DASH = re.compile('|'.join((LINE_DASH.pattern, LABELED_DASH.pattern,
                                    r'(?<=[.?!])[ \t]+-[ \t]+')), re.M)


def split_directions(text):
    notes = []

    def classify(match):
        content = next(value for value in match.groups() if value is not None).strip().rstrip('.。…')
        if BOOING.fullmatch(content):
            notes.append('嘘声')
            return ' '
        spoken, known = shared_directions(match.group())
        notes.extend(known)
        return spoken if not known else ' '

    spoken = BRACKETS.sub(classify, text)
    if notes:
        spoken = ' '.join(spoken.split())
        spoken = re.sub(r'(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])| (?=[，。！？；、,.!?;])', '', spoken)
        if not re.search(r'\w', spoken):
            spoken = ''
    return spoken, notes


def dialogue_capture(capture):
    cues, named_spans = [], []
    rows = capture['cues']
    for i, row in enumerate(rows):
        text = html.unescape(row.get('text') or '')
        separator = DIALOGUE_DASH if LABELED_DASH.search(text) else LINE_DASH
        cuts = list(separator.finditer(text))
        if not cuts:
            cues.append(row)
            continue
        turns, begin, changed = [], 0, False
        for match in cuts:
            if (part := text[begin:match.start()].strip()):
                turns.append((part, changed))
            begin, changed = match.end(), True
        if (part := text[begin:].strip()):
            turns.append((part, changed))
        if not turns:
            cues.append(row)
            continue
        parts = []
        for part, changed in turns:
            tag = TAG.match(part) if changed else None
            # A sound tag such as "[Music]" remains a direction.
            if tag and not split_directions(tag.group().strip())[1]:
                parts.append((part[tag.end():], changed, tag[1]))
            else:
                parts.append((part, changed, None))
        start = float(row['start_s'])
        weights = [max(1, len(phrase.split())) for phrase, _, _ in parts]
        total = sum(weights)
        end = float(rows[i+1]['start_s']) if i+1 < len(rows) else min(
            capture['duration'], start + min(40., max(4., total*.85+1.5)))
        used = 0
        for weight, (phrase, changed, name) in zip(weights, parts):
            left = start+(end-start)*used/total
            used += weight
            right = start+(end-start)*used/total
            cues.append(dict(row, start_s=left, text=('>> ' if changed else '')+phrase))
            if name:
                named_spans.append((left, right, name))
    return dict(capture, cues=cues), named_spans


def segment(shared, capture, scene=False, sentences=False, *, stable=False):
    spans = []
    if scene:
        capture, spans = dialogue_capture(capture)
    units = shared(capture, scene, sentences, stable=stable)
    if not units:
        return units
    limit = len(units)
    if scene and stable:
        units = shared(capture, scene, sentences)
    starts = [entry[0] for entry in spans]
    for unit in units:
        index = bisect_right(starts, unit['start_s'])-1
        if index >= 0 and unit['start_s'] < spans[index][1]:
            unit['speaker_label'] = spans[index][2]
    if scene:
        # Resolve the same neighbours as the full caption track, then publish
        # only the prefix the shared segmenter considers stable.
        reflow_fragments(units)
    return units[:limit]


def raw_fragment(unit):
    return (not unit.get('speaker_change') and not unit.get('speaker_label') and
            not re.search(r'[.!?,;:]', unit['source_text']) and len(unit['source_text'].split()) >= 7)


def reflow_fragments(units):
    """Keep a question opening or a dangling verb with its object across raw caption edges."""
    changed = set()
    for i, (left, right) in enumerate(zip(units, units[1:])):
        if not (raw_fragment(left) and raw_fragment(right)) or abs(left['end_s']-right['start_s']) > .15:
            continue
        a, b = left['source_text'], right['source_text']
        tail = re.search(r"\b(?:when|where|what|how|why) (?:did|do|would|could|can) (?:you|they|we)$|"
                         r"\b(?:and |but )?(?:I|we|they) (?:just )?(?:was|were|have been|had been) "
                         r"(?:just )?(?:talking|thinking|hearing|reading) about$|"
                         r"\b(?:I|we|they) (?:felt|feel) like (?:I|we|they) (?:was|were|am|are)$", a, re.I)
        head = re.match(r"([A-Z][a-zA-Z'-]*(?: [A-Z][a-zA-Z'-]*)?) (?=I (?:was|am|felt|thought)\b)", b)
        if tail and len(a[:tail.start()].split()) >= 4:
            piece = tail[0]
            boundary = left['end_s'] - (left['end_s']-left['start_s'])*len(piece.split())/len(a.split())
            left['source_text'], right['source_text'] = a[:tail.start()].rstrip(), piece+' '+b
        elif head and re.search(r'\b(?:watching|reading|meeting|visiting)$', a, re.I):
            boundary = right['start_s'] + (right['end_s']-right['start_s'])*len(head[1].split())/len(b.split())
            left['source_text'], right['source_text'] = a+' '+head[1], b[head.end():]
        else:
            continue
        left['end_s'] = right['start_s'] = boundary
        changed.update((i,i+1))
    for i, unit in enumerate(units):
        if i and ({i-1,i} & changed):
            unit['before'] = units[i-1]['source_text']
        if i+1 < len(units) and ({i,i+1} & changed):
            unit['after'] = units[i+1]['source_text']
