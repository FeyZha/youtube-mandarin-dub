"""Give a ready first line a short head start over speculative CPU work."""
from contextlib import contextmanager
import json
from pathlib import Path
import time


def use_alignment_headroom(clock, folder, unit, cursor, stops):
    """Use time ahead of playback for original word timing without holding a due cue."""
    from dub_queue import read
    from scene_layout import SceneLayout
    start = unit['start_s']
    duration = unit['end_s'] - start
    position = read(cursor)['position']
    reserve = 1. + duration * .55
    budget = min(3., start - position - reserve)
    if budget <= 0 or clock.timing(folder, unit) is not None:
        return
    blocks = SceneLayout(folder).covering(start, unit['end_s'])
    missing = [folder / f'{b}.words-v1.json' for b in blocks]
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline and not any(p.exists() for p in stops):
        missing = [p for p in missing if not p.is_file()]
        if not missing:
            return
        current = read(cursor)['position']
        if current < position - .25 or start - current <= reserve:
            return
        time.sleep(min(.06, max(0.,deadline-time.monotonic())))


@contextmanager
def opening_source(owner, block):
    """Protect separation of a first spoken block once the next translation exists."""
    if int(block['id']) != 0:
        marker=owner/'separating.json'
        temp=marker.with_suffix('.tmp')
        try:
            temp.write_text(json.dumps(dict(start=block['start'],end=block['start']+block['length'],
                expires=time.monotonic()+15)), 'utf8')
            temp.replace(marker)
        except OSError:
            yield
            return
        try:
            yield
        finally:
            marker.unlink(missing_ok=True)
        return
    manifest = owner/'input.json'
    if not manifest.is_file():
        manifest = owner/'preview'/'input.json'
    try:
        units = json.loads(manifest.read_bytes())['units']
    except FileNotFoundError:
        units = []
    if not units or units[0]['start_s'] >= block['start'] + block['length']:
        yield
        return
    marker = owner/'first-source-priority.json'
    now = time.monotonic()
    # This worker runs in the standalone separator environment. Publish its
    # optional hint atomically, independently of the translation worker.
    temp = marker.with_suffix('.tmp')
    try:
        temp.write_text(json.dumps(dict(start=now, until=now+3., required_end=units[0]['end_s'])), 'utf8')
        temp.replace(marker)
    except OSError:
        yield
        return
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


@contextmanager
def first_line(job, request):
    from dub_queue import put
    from scene_layout import SceneLayout
    unit = request['units'][0]
    span = unit['end_s'] - unit['start_s']
    # The timeline already provides a lead-in for a short opening interjection.
    # In that case the next sentence needs the CPU sooner than playback needs this one.
    if unit['start_s'] >= 3 and span <= 1.5:
        yield
        return
    owner = job.parent if request.get('preview') else job
    marker = owner / 'first-voice-priority.json'
    layout = SceneLayout(Path(request['scene_dir']))
    started = time.monotonic()
    # Keep the block containing the second line moving while the first is rendered.
    second = request['units'][1] if len(request['units']) > 1 else unit
    put(marker, dict(start=started, until=started + min(8., span * 1.3),
        next_until=started + min(1.5, span * .35),
        required_end=unit['end_s'],
        first_block=layout.index(max(unit['start_s'], unit['end_s'] - .001)),
        second_block=layout.index(max(second['start_s'], second['end_s'] - .001))))
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def yield_to_first_line(owner, stops, block=None):
    marker = owner / 'first-voice-priority.json'
    try:
        state = json.loads(marker.read_bytes())
    except FileNotFoundError:
        if block is not None:
            return
        marker = owner/'first-source-priority.json'
        try:
            state = json.loads(marker.read_bytes())
        except FileNotFoundError:
            return
    if block is not None and block <= state['first_block']:
        return
    deadline = state['next_until'] if block is not None and block <= state['second_block'] else state['until']
    now = time.monotonic()
    if not state['start'] <= now < deadline:
        return
    began = now
    while now < deadline and marker.is_file() and not any(p.exists() for p in stops):
        try:
            if json.loads((owner/'cursor.json').read_bytes())['position'] > state['required_end'] + .25:
                break
        except FileNotFoundError:
            break
        time.sleep(min(.06, deadline-now))
        now = time.monotonic()
    if now-began >= .1:
        print(f'Opening voice priority: {now-began:.3f}s, background block={block}',flush=True)


def give_source_cpu(owner, cue_start, cue_index):
    """Yield only while CPU separation is active and its output is almost due."""
    try:
        scene=json.loads((owner/'separating.json').read_bytes())
        cursor=json.loads((owner/'cursor.json').read_bytes())
    except (OSError, ValueError):
        return False
    picture=cursor.get('picture',cursor['position'])
    next_cue=cursor.get('next')
    return (time.monotonic()<scene['expires'] and picture-1 < scene['end']
            and scene['start'] <= picture+10 and cue_start > picture+12
            and isinstance(next_cue,int) and cue_index > next_cue+2)
