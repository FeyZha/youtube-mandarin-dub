"""Shared file contract for one local viewing session and its reusable audio."""
import hashlib
import json
import os
import re
import time
import wave
from bisect import bisect_right
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def put(path, data):
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    for attempt in range(12):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 11:
                raise
            time.sleep(.015)


def video_jobs(root, check=None):
    """A switch can serve successive videos. Legacy workers still serve one request."""
    pooled = (root/'switch.json').is_file()
    previous = None
    deadline = time.monotonic() + 180
    while not (root/'stop').exists():
        if check:
            check()
        folder = root
        if pooled:
            if time.time() - (root/'heartbeat').stat().st_mtime > 150:
                (root/'stop').touch()
                return
            active = root/'active.json'
            job = read(active)['job'] if active.exists() else None
            if not job:
                time.sleep(.035)
                continue
            if not re.fullmatch(r'[0-9a-f]{32}',job):
                raise ValueError('无效的观看任务')
            folder = root.parents[1]/'sessions'/job
            if (folder/'stop').exists():
                time.sleep(.035)
                continue
            if not (folder/'input.json').exists() and (folder/'preview'/'input.json').is_file():
                folder=folder/'preview'
            if folder==previous:
                time.sleep(.035)
                continue
        if (folder/'input.json').is_file() and not (folder/'stop').exists():
            if pooled:
                previous = folder
            yield folder, read(folder/'input.json')
            if not pooled:
                return
        elif not pooled and time.monotonic()>deadline:
            raise TimeoutError('字幕未就绪')
        else:
            time.sleep(.035)


def cache_record(folder, index, verify=False):
    marker = folder / f'{index}.json'
    audio = folder / f'{index}.wav'
    try:
        item = read(marker)
        if not item['text'] or audio.stat().st_size != item['bytes']:
            return None
        if verify:
            if hashlib.sha256(audio.read_bytes()).hexdigest() != item['sha256']:
                return None
            with wave.open(str(audio)) as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) != (1, 2, 24000, item['frames']):
                    return None
        return item
    except (OSError, ValueError, KeyError, wave.Error, EOFError):
        return None


def publish(folder, index, wav, target, frames,*,play_start=None,turn=None):
    import shutil
    tmp = folder / f'.{index}.{os.getpid()}.wav'
    shutil.copyfile(wav, tmp)
    size = tmp.stat().st_size
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    tmp.replace(folder / f'{index}.wav')
    record=dict(text=target, frames=frames, bytes=size, sha256=digest)
    if play_start is not None:record['play_start']=play_start
    if turn is not None:record['turn']=turn
    put(folder / f'{index}.json',record)


def candidates(units, position, horizon):
    starts = [u['start_s'] for u in units]
    i = max(0, bisect_right(starts, position) - 1)
    while i < len(units) and units[i]['end_s'] <= position:
        i += 1
    while i < len(units) and units[i]['start_s'] <= position + horizon:
        yield i
        i += 1


def preview_indices(base,request,horizon,translating):
    job=base.parent
    done=set()
    cache=Path(request['cache_dir'])
    manifest=base/'input.json'
    stamp=None
    while not any(p.exists() for p in (job/'input.json',job/'stop',base/'stop')):
        modified=manifest.stat().st_mtime_ns
        if stamp!=modified:
            request.update(read(manifest))
            stamp=modified
        position=read(job/'cursor.json')['position']
        for index in candidates(request['units'],position,horizon):
            if index in done:continue
            translated=base/'translations'/f'{index:02}.json'
            # The speech worker must never wait for a provisional translation
            # once the translator has switched to the confirmed track.
            if not translating and not translated.is_file():break
            yield index
            if (translated.is_file() if translating else cache_record(cache,index)):
                done.add(index)
            break
        time.sleep(.02)


def adopt_preview(base,request,translating,cache=None):
    preview=base/'preview'
    if not (preview/'input.json').is_file():
        return
    draft=read(preview/'input.json')
    if draft['video_id']!=request['video_id'] or draft['engine']!=request['engine']:
        return
    cache=cache or Path(request['cache_dir'])
    stage='translations' if translating else 'speech'
    for source in (preview/stage).glob('*.json'):
        if not source.stem.isdigit():continue
        i=int(source.stem)
        if i>=min(len(draft['units']),len(request['units'])) or draft['units'][i]!=request['units'][i]:continue
        name=source.name
        if translating:
            if not (base/'translations'/name).exists():
                (base/'translations').mkdir(exist_ok=True)
                put(base/'translations'/name,read(source))
        else:
            item=cache_record(preview/'audio',i,verify=True)
            if item and not cache_record(cache,i,verify=True):
                (base/'speech').mkdir(exist_ok=True)
                publish(cache,i,preview/'audio'/f'{i}.wav',item['text'],item['frames'],play_start=item.get('play_start'),turn=item.get('turn'))
                put(base/'speech'/name,read(source))


def ordered(base, request, horizon, translating=False):
    """Demand follows the actual viewer, including a backward or forward seek."""
    units = request['units']
    if 'cache_dir' not in request:
        yield from range(len(units))
        return
    if request.get('preview'):
        yield from preview_indices(base,request,horizon,translating)
        return
    adopt_preview(base,request,translating)
    cache = Path(request['cache_dir'])
    done = {i for i in range(len(units)) if cache_record(cache, i, verify=True)}
    if translating:
        done.update(i for i in range(len(units)) if (base/'translations'/f'{i:02}.json').is_file())
    while len(done) < len(units) and not (base/'stop').exists():
        cursor=base/'cursor.json'
        if time.time()-cursor.stat().st_mtime>150:
            (base/'stop').touch()
            return
        position = float(read(cursor)['position'])
        for i in candidates(units, position, horizon):
            if i not in done:
                yield i
                if (translating and (base/'translations'/f'{i:02}.json').exists()) or cache_record(cache, i):
                    done.add(i)
                break
        else:
            time.sleep(.12)
