"""A single on-demand YouTube watch session. The Windows host never loads model weights."""
import argparse
import hashlib
import html
import json
import math
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import wave
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from caption_directions import split_directions
from dub_queue import adopt_preview, cache_record, candidates, put, read

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT/'runs/youtube-player'
ID = re.compile(r'[A-Za-z0-9_-]{11}')
INTRO_NAME = re.compile(r"(?:[Aa]nd )?I(?:['’]m| am) ([A-Z][a-z]+)[.,!]?$")


def parse_url(value):
    parts = urlsplit(value.strip())
    query = parse_qs(parts.query)
    path = parts.path.strip('/').split('/')
    if parts.scheme not in ('https', 'http') or parts.username or parts.password:
        raise ValueError('请粘贴 YouTube 视频的完整链接。')
    if parts.hostname in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
        video = query.get('v', [''])[0] if path == ['watch'] else (
            path[1] if len(path) == 2 and path[0] in ('shorts','embed','live') else '')
    elif parts.hostname == 'youtu.be' and len(path)==1:
        video = path[0]
    else:
        video = ''
    if not ID.fullmatch(video):
        raise ValueError('请粘贴 YouTube 视频的完整链接。')
    t = query.get('t', query.get('start',['0']))[0]
    match = re.fullmatch(r'(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?',t)
    return video, sum(int(n or 0)*scale for n,scale in zip(match.groups(),(3600,60,1))) if match else 0


def caption_phrases(rows, duration, scene=False, sentences=False):
    """Recover sentence breaks inside coarse transcript cues. Only internal times are estimated."""
    for i,(start,text) in enumerate(rows):
        end=rows[i+1][0] if i+1<len(rows) else duration
        words=text.split()
        if scene and words:
            end=min(end,start+min(40,max(4,len(words)*.85+1.5)))
        cuts=[]
        # Short two-person exchanges commonly share a single subtitle row.
        if scene and len(words)<9:
            for j,word in enumerate(words[:-1],1):
                following=' '.join(words[j:])
                introduction=INTRO_NAME.fullmatch(following)
                previous_intro=INTRO_NAME.fullmatch(' '.join(words[:j]))
                if ((word.endswith('?') and re.match(r'(?i)(?:yes|no|yeah|nope|sure)\b',following))
                        or (introduction and (word.endswith('.') or (previous_intro and word.endswith(',')
                             and previous_intro.group(1)!=introduction.group(1))))):
                    cuts.append(j)
        elif 3<=end-start and (end-start<=12 or scene) and len(words)>=9:
            for j,word in enumerate(words[:-1],1):
                if (re.search(r'[.!?]["”\')]*$',word) and words[j][0].isupper()
                        and not re.fullmatch(r'(?:[A-Za-z]\.)+|(?:Dr|Mr|Mrs|Ms|Prof|St|Jr)\.',word,re.I)
                        and not word.endswith('...')):
                    cuts.append(j)
                elif (scene and not sentences and end-start>=6 and j-(cuts[-1] if cuts else 0)>=5 and len(words)-j>=4
                      and (word.endswith((',', ';', ':')) or words[j].lower() in ('but','because','whereas'))):
                    cuts.append(j)
        previous=0
        for stop in [*cuts,len(words)]:
            # A spoken lead-in and its continuation in the very same transcript
            # row sound unnatural when synthesized as two isolated performances.
            if (scene and previous==0 and stop<len(words) and stop<=2
                    and ' '.join(words[:stop]).lower().rstrip('.,!') in ('all right','alright','well','so','okay')
                    and words[stop].lower().strip(',.') in ('um','uh','so','i','we')):
                continue
            left=start+(end-start)*previous/len(words) if previous else start
            right=start+(end-start)*stop/len(words) if stop<len(words) else end
            yield left,right,' '.join(words[previous:stop]),bool(cuts)
            previous=stop


CLAUSE_START = re.compile(
    r"(?:(?:and|but|because|so|yet|while|whereas|although) (?:i|you|we|he|she|they|it|this|that|there)\b"
    r"|but in order\b|and especially\b|that means\b|which means\b|i mean\b|for example\b|in other words\b)", re.I)


def dialogue_clauses(rows, end, split_long):
    """Keep the caption-row clock while breaking long turns at spoken clause boundaries."""
    start = rows[0][0]
    text = ' '.join(row[2] for row in rows)
    notes = [note for row in rows for note in row[3]]
    if not split_long or end-start < 8.5 or len(text.split()) < 20:
        return [(start, end, text, notes)]

    words, times, labels = [], [], {}
    for left, right, phrase, directions in rows:
        tokens = phrase.split()
        if directions:
            labels[len(words)] = directions
        words.extend(tokens)
        times.extend(left+(right-left)*i/len(tokens) for i in range(len(tokens)))
    times.append(end)

    def parts(a, b):
        span = times[b]-times[a]
        if span >= 8.5 and b-a >= 20:
            options = []
            for i in range(a+5, b-4):
                if min(times[i]-times[a], times[b]-times[i]) < 2:
                    continue
                following = ' '.join(words[i:i+4])
                comma_clause = words[i-1].endswith(',') and re.match(
                    r"(?:I|you|we|he|she|they|it|this|that)\b", following, re.I)
                if comma_clause or CLAUSE_START.match(following) or words[i-1].endswith((';', ':')):
                    options.append((abs(times[i]-(times[a]+span/2)), i))
            if options:
                _, mid = min(options)
                return parts(a, mid) + parts(mid, b)
        return [(times[a], times[b], ' '.join(words[a:b]),
                 [n for i in range(a, b) for n in labels.get(i, ())])]

    return parts(0, len(words))


def segment(capture, scene=False, sentences=False, *, stable=False):
    duration = capture['duration']
    if capture['live'] or not math.isfinite(duration) or duration <= 0:
        raise ValueError('目前支持已有英文字幕的录播视频。')
    rows = []
    turns=set()
    cues=capture['cues']
    for index,cue in enumerate(cues):
        start = float(cue['start_s'])
        if not math.isfinite(start) or not 0 <= start < duration:
            continue
        text = html.unescape(cue.get('text') or '')
        # Keep explicit speaker changes inside one caption as separate timed rows.
        # Without word timestamps the share of words gives a provisional boundary.
        if scene:
            text=re.sub(r'(?m)(?:^[ \t]*|>>[ \t]*)(?:[A-Z][A-Z .-]{1,32}|[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}):[ \t]+','>> ',text)
        marked=scene and text.lstrip().startswith('>>')
        parts=[part.strip() for part in text.split('>>') if part.strip()] if scene else [text]
        parts=parts or ['']
        end=min(duration,float(cues[index+1]['start_s'])) if len(parts)>1 and index+1<len(cues) else duration
        weights=[max(1,len(part.split())) for part in parts]
        total=sum(weights)
        used=0
        for n,(part,weight) in enumerate(zip(parts,weights)):
            at=start+(end-start)*used/total
            if marked or n:turns.add(at)
            used+=weight
            part=re.sub(r'\[(?:music[^\]]*|applause|laughter|silence|inaudible)\]|[♪♫]|>>',' ',part,flags=re.I)
            part=re.sub(r'^\s*[A-Z][A-Z .-]{2,32}:\s*','',part)
            part=' '.join(part.split())
            if rows and at<rows[-1][0]:raise ValueError('字幕时间顺序异常。')
            if rows and at==rows[-1][0]:
                rows[-1][1]=' '.join(filter(None,(rows[-1][1],part)))
            else:
                rows.append([at,part])
    combined = ' '.join(text for _,text in rows)
    words = re.findall(r"[a-zA-Z']+", combined.lower())
    common = set('a an i it in to of on at we you are is be for this that the and as my here these they with so can have what he not how'.split())
    languages={x.split('-')[0] for x in capture['languages']}
    if not words or (languages and 'en' not in languages) or (languages!={'en'} and not common.intersection(words)):
        raise ValueError('当前取得的字幕未能确认为英文，请换一个带英文字幕的视频。')
    units = []
    pending = []
    group_ends = []
    phrases = []
    for start, end, text, split in caption_phrases(rows, duration, scene, sentences):
        spoken, notes = split_directions(text)
        phrases.append((start, end, spoken, split, notes))
    coarse=False
    for i,(start,end,text,split,notes) in enumerate(phrases):
        if text:
            pending.append((start,end,text,notes))
            coarse=coarse or split
        if not pending:
            continue
        source = ' '.join(row[2] for row in pending)
        # A cut on "they have really..." forces Chinese to narrate half a clause.
        continuation = source.endswith(('...', '…')) and len(source)<260 and end-pending[0][0]<15
        boundary = re.search(r'[.!?]["\')]*$', source) or end-pending[0][0]>=7 or len(source)>=135
        if coarse:
            # Carry an unfinished clause into the following caption. Keep very short
            # sentences together; cap long unpunctuated speech for streaming.
            span=end-pending[0][0]
            boundary=(span>=3.5 and re.search(r'[.!?]["”\')]*$',source)) or span>=13 or len(source)>=250
        if scene and (split or (i+1<len(phrases) and phrases[i+1][0]-pending[0][0]>=3.2)):
            boundary=True
        if (scene and i+1<len(phrases) and phrases[i+1][0]-end<.3 and source.endswith(',')
                and len(source.split())<=8 and re.match('[a-z]',phrases[i+1][2])
                and not INTRO_NAME.fullmatch(phrases[i+1][2])):
            continuation=True
        if sentences:
            # Prefer a full thought across subtitle rows. Unpunctuated automatic
            # captions still need a bounded window before translation can start.
            ending=re.search(r'[.!?]["”\')]*$',source)
            nearby_punctuation=any(re.search(r'[.!?]',part[2]) for part in phrases[max(0,i-2):i+4])
            if nearby_punctuation:
                boundary=ending or end-pending[0][0]>=16 or len(source.split())>=48
            else:
                boundary=end-pending[0][0]>=7 or len(source.split())>=32
        if i+1==len(phrases) or not phrases[i+1][2] or phrases[i+1][0] in turns or (boundary and not continuation):
            clauses=dialogue_clauses(pending,end,scene and sentences)
            for left,right,clause,directions in clauses:
                unit=dict(start_s=left, end_s=right, source_text=clause)
                if len(clauses)>1:unit['sentence_context']=source
                if directions:unit['caption_notes']=directions
                if left in turns:unit['speaker_change']=True
                units.append(unit)
            group_ends.append(len(units))
            pending = []
            coarse=False
    if not units:
        raise ValueError('视频里没有可以配音的英文对白。')
    for i,u in enumerate(units):
        u['before'] = ' '.join(s['source_text'] for s in units[max(0,i-2):i])
        u['after'] = ' '.join(s['source_text'] for s in units[i+1:i+3])
    if stable:
        # A growing final caption group can gain several clauses at once.
        return units[:group_ends[-4]] if len(group_ends)>=4 else []
    return units


def linux(path):
    p = path.resolve()
    return '/mnt/' + p.drive[0].lower() + '/' + '/'.join(p.parts[1:])


def joined_window(previous,current,unit,*,same_sentence=False):
    """Allow a bounded move only across a verified, continuous speaker turn."""
    left=(previous or {}).get('turn')
    right=current.get('turn')
    if not left or not right or left['person']!=right['person'] or unit.get('speaker_change'):
        return None
    if re.search(r"\b(?:click|tap|press|point at|watch this|look (?:here|at this)|on (?:the |this )?screen)\b",unit['source_text'],re.I):
        return None
    start=current['play_start']
    gap=start-left['end']+.08  # The word aligner retains 35/45 ms at the excerpt edges.
    max_gap=.36
    if same_sentence and left['end']-previous['play_start']-previous['frames']/24000>=.8:
        # A short breath inside one thought can be preserved at the end of the
        # Mandarin clause even when its words finish early on the source clock.
        max_gap=.70
    if not -.12<=gap<=max_gap:return None
    # Protect short reactions and avoid pushing the end of a line across a cut.
    margin=min(.70,(right['end']-start)*.25)
    return dict(earliest=max(0.,start-margin),latest=start+margin,breath=max(.10,gap))


def plan_joins(ready,units,indices):
    """Share spare time across adjacent finished cues, anchored at both ends of the turn."""
    windows={}
    groups=[]
    for i in indices:
        if i not in ready:continue
        unit=units[i]
        sentence=unit.get('sentence_context')
        same_sentence=(i>0 and sentence and sentence==units[i-1].get('sentence_context')
                       and not sentence.startswith(unit['source_text']))
        window=joined_window(ready.get(i-1),ready[i],unit,same_sentence=same_sentence)
        if not window:continue
        windows[i]=window
        if not groups or groups[-1][-1]!=i-1:groups.append([i-1])
        groups[-1].append(i)
    for group in groups:
        starts=[ready[i]['play_start'] for i in group]
        lengths=[ready[i]['frames']/24000 for i in group]
        # A short rolling window is enough. Balance the breaths on both sides of
        # each movable line without crossing its original timing bounds.
        for _ in range(8):
            for k in range(1,len(group)):
                i=group[k]
                window=windows[i]
                left=starts[k-1]+lengths[k-1]+window['breath']
                right=(starts[k+1]-windows[group[k+1]]['breath']
                       if k+1<len(group) else ready[i]['turn']['end'])
                preferred=(left+right-lengths[k])/2
                starts[k]=min(window['latest'],max(window['earliest'],preferred))
        for k,i in enumerate(group[1:],1):
            windows[i]['earliest']=starts[k]
    return windows


def stable_prefix(cues,meta,scene=False,sentences=False):
    if len(cues)<4:return []
    # The last timestamp can gain more text. The last grouped sentence can
    # still grow, and the two preceding sentences use it as lookahead.
    cutoff=float(cues[-1]['start_s'])
    duration=min(cutoff,meta['duration']) if meta else cutoff
    try:
        return segment(dict(cues=cues,duration=duration,live=meta['live'] if meta else False,
                            languages=meta['languages'] if meta else []),scene,sentences,stable=True)
    except ValueError:
        return []


def ego_engine():
    return 'index'


def worker_command(engine, base):
    if engine != 'index':
        raise ValueError('This release uses IndexTTS-2.5')
    return ['wsl.exe', '-d', 'Ubuntu-AI', '--exec', '/srv/ai/venvs/speech-tts28/bin/python',
            '-u', linux(HERE/'native_worker.py'), linux(base), 'index']


def revision(video, units, engine, scene=False):
    from dialogue_translation import BASE_MODEL, DIALOGUE_MODEL
    translator = DIALOGUE_MODEL if scene and engine == 'index' else BASE_MODEL
    digest = hashlib.sha256(json.dumps([video,units,f'IndexTTS-2.5/{translator}/BF16/singlebeam'],
                                      ensure_ascii=False, sort_keys=True).encode())
    engine_files = ('native_worker.py', 'early_start.py', 'narrator.py', 'translate.py',
                    'caption_directions.py', 'translation-prompt.json')
    for name in engine_files:
        digest.update((HERE/name).read_bytes())
    if engine=='index':
        digest.update(b'IndexTTS-2.5/singlebeam/source-emotion')
        for file in (HERE/'index_voice.py',HERE/'speech_words.py',HERE/'word_links.py',HERE/'word_emphasis.py',
                     HERE/'word_timewarp.py',HERE/'mandarin_alignment.py',ROOT/'scripts/dubbing_benchmark_models.py'):
            digest.update(file.read_bytes())
    if scene:
        for file in (HERE/'dialogue_translation.py',HERE/'voice_cast.py',HERE/'voice_check.py',HERE/'scene_voice.py',HERE/'scene.py',HERE/'scene_layout.py',HERE/'scene_separator.py',
                     ROOT/'voice-templates/scene-zh/registers.json',ROOT/'voice-templates/knowledge-zh-v1/bank.json'):
            digest.update(file.read_bytes())
    if scene:
        classic = ROOT/'voice-templates/scene-zh/classic.wav'
        if classic.is_file():
            digest.update(classic.read_bytes())
    return digest.hexdigest()


class Session:
    def __init__(self, video, start, space, engine, warm_root=None):
        self.video, self.start, self.position, self.space = video,start,start,space
        self.engine=engine
        self.warm_root=warm_root
        self.job = uuid.uuid4().hex
        self.base = OUTPUT/'sessions'/self.job
        self.base.mkdir(parents=True)
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.units, self.ready = [], {}
        self.complete=False
        self.worker = self.cache = None
        self.error, self.title, self.message = '', '', '正在读取英文字幕…'
        self.last_seen = time.monotonic()
        self.opening_deadline = self.caption_deadline = 0.
        self.departed = None
        self.last_cursor_write = 0.
        self.events = [dict(event='link_submitted',epoch=time.time())]
        self.speaker = None
        self.audio_pool = None
        self.device_future = None
        self.clip_future = None
        self.streams = {}
        self.wait_for_opening = None
        self.estimated_starts = set()
        self.scene=None

    def opening_buffer(self,units):
        return list(candidates(units,self.position,12))

    def prepare_device(self):
        # Only enumerate devices here. Opening an output stream requires a play request.
        def initialize():
            from windows_audio import prepare_device_api
            return prepare_device_api()
        with self.lock:
            if self.stop.is_set() or self.speaker is not None or self.device_future is not None:
                return
            if self.audio_pool is None:
                self.audio_pool=ThreadPoolExecutor(max_workers=1)
            self.device_future=self.audio_pool.submit(initialize)

    def open_speaker(self):
        from windows_audio import Speaker
        if self.device_future is not None:
            future,self.device_future=self.device_future,None
            try:
                return Speaker(future.result())
            except Exception:
                # Device initialization or opening on an unplugged endpoint can fail.
                # Speaker releases a supplied API on failure. Retry with a fresh device list.
                pass
        return Speaker()

    def close_audio(self):
        with self.lock:
            speaker=self.speaker
            future,self.device_future=self.device_future,None
            pool,self.audio_pool=self.audio_pool,None
        if pool:
            pool.shutdown(wait=True)
        if future and future.exception() is None:
            future.result().terminate()
        if speaker:
            speaker.close()

    def finished_clip(self,index,picture=None,offset=0.):
        from opening_audio import required_tempo
        record=self.ready[index]
        unit=self.units[index]
        duration=record['frames']/24000
        path=record.get('audio_path') or self.cache/f'{index}.wav'
        speed=1. if self.scene else required_tempo(duration-offset,unit['end_s']-(unit['start_s'] if picture is None else picture))
        return path,speed,duration

    def prepare_next_clip(self,previous):
        with self.lock:
            speaker=self.speaker
            progress=speaker.progress() if speaker else None
            if not progress or self.stop.is_set():
                return None
            index=progress['index']+1
            if index not in self.ready:
                return None
            path,speed,_=self.finished_clip(index)
            key=(index,path,speed)
            if key==previous or (self.clip_future and not self.clip_future.done()):
                return previous
            if self.audio_pool is None:
                self.audio_pool=ThreadPoolExecutor(max_workers=1)
            # Schedule only one clip. A seek may need the session loop and a different file immediately.
            # On failure there is no cache entry; the actual play command will retry.
            self.clip_future=self.audio_pool.submit(speaker.decoded,*key)
            return key

    def follow_audio(self):
        from opening_audio import shared_reader
        skipped=set()
        while not self.stop.wait(.025):
            for stage in (self.base,self.base/'preview'):
                for work in (stage/'speech').glob('*.tmp.wav'):
                    index_text=work.name.split('.')[0]
                    if not index_text.isdigit() or work in skipped:continue
                    i=int(index_text)
                    with self.lock:
                        if i>=len(self.units) or i in self.ready:continue
                        unit=self.units[i]
                    manifest=read(stage/'input.json')
                    if (manifest['video_id']!=self.video or i>=len(manifest['units'])
                            or manifest['units'][i]!=unit):continue
                    try:
                        with shared_reader(work) as source:
                            self.follow_sentence(stage,i,unit,source)
                    except FileNotFoundError:
                        # A just-completed WAV may have been published between glob and open.
                        if i not in self.streams:continue
                        with self.lock:
                            if not self.stop.is_set():self.error='正在播放的分块音轨已丢失。'
                        return
                    except (OSError,ValueError,EOFError,wave.Error) as exc:
                        with self.lock:
                            self.events.append(dict(event='stream_unavailable',epoch=time.time(),index=i,reason=str(exc)))
                            if i in self.streams and not self.stop.is_set():
                                self.error=str(exc)
                                return
                        skipped.add(work)

    def follow_sentence(self,stage,i,unit,source):
        from opening_audio import StreamingAudio
        audio=StreamingAudio(i,unit,read(stage/'translations'/f'{i:02}.json')['text'])
        last_change=time.monotonic()
        while not self.stop.is_set():
            before=audio.frames
            audio.read_more(source)
            if audio.frames!=before:last_change=time.monotonic()
            with self.lock:
                if i>=len(self.units) or self.units[i]!=unit:
                    if i in self.streams:raise ValueError('字幕切换，当前配音与字幕不一致。')
                    return
                if i not in self.streams and i not in self.ready and audio.frames>=audio.lead:
                    self.streams[i]=audio
                    self.events.append(dict(event='stream_buffered',epoch=time.time(),index=i,frames=audio.frames))
                cache=stage/'audio' if stage!=self.base else self.cache
            if cache and (cache/f'{i}.json').is_file():
                item=cache_record(cache,i,verify=True)
                if not item:raise ValueError('完整音轨校验失败。')
                audio.read_more(source)
                path=cache/f'{i}.wav'
                with wave.open(str(path),'rb') as wav:
                    if (audio.frames!=item['frames'] or audio.text!=item['text'] or
                            audio.samples[:audio.frames].tobytes()!=wav.readframes(item['frames'])):
                        raise ValueError('分块音频与完整音轨不一致。')
                with self.lock:
                    if i>=len(self.units) or self.units[i]!=unit:return
                    audio.finished=True
                    if i not in self.ready:
                        self.ready[i]={**item,'audio_path':path}
                        self.events.append(dict(event='ready',epoch=time.time(),index=i))
                    self.events.append(dict(event='stream_verified',epoch=time.time(),index=i,frames=audio.frames))
                    # Keep the most recent handoff. An active speaker also owns its
                    # buffer until it has drained, even when the worker runs ahead.
                    self.streams={k:a for k,a in self.streams.items() if k==i or not a.finished}
                return
            if time.monotonic()-last_change>25:raise ValueError('分块音频生成中断。')
            self.stop.wait(.025)

    def cursor(self, position, next_unit=None):
        with self.lock:
            if not math.isfinite(position) or position < 0:
                raise ValueError('播放位置无效')
            picture = position
            if type(next_unit) is int and 0<=next_unit<len(self.units):
                if self.speaker:
                    self.speaker.note_picture(next_unit,position)
                # A late sentence stays in demand even if its original time has passed.
                position=min(position,self.units[next_unit]['start_s'])
            if abs(position-self.position)>.35 or abs(picture-getattr(self,'last_picture',picture))>.5 or time.monotonic()-self.last_cursor_write>8:
                self.position = position
                self.last_picture = picture
                put(self.base/'cursor.json',dict(position=position,picture=picture,next=next_unit))
                self.last_cursor_write=time.monotonic()
            self.last_seen = time.monotonic()
            self.departed = None
            if self.speaker:
                self.speaker.heartbeat = self.last_seen
            self.wake.set()

    def capture(self):
        if self.warm_root:
            deadline=time.monotonic()+85
            stream=self.base/'caption-stream.ndjson'
            offset=0
            cues=[]
            preview=self.base/'preview'
            units=[]
            draft=[]
            meta=None
            segmented_at=-1
            while not (self.base/'captions.json').exists():
                if (self.base/'caption-error.json').exists() or time.monotonic()>max(deadline,self.opening_deadline,self.caption_deadline):
                    raise ValueError('这次未取得英文字幕，请重新点「观看」。')
                meta_path=self.base/'caption-stream-meta.json'
                new_meta=meta is None and meta_path.exists()
                if new_meta:
                    meta=read(meta_path)
                    if meta['video']!=self.video:raise ValueError('字幕与视频不匹配')
                more=stream.exists() and stream.stat().st_size>offset
                if more:
                    with stream.open('rb') as source:
                        source.seek(offset)
                        for line in source:
                            if not line.endswith(b'\n'):break
                            offset+=len(line)
                            batch=json.loads(line)
                            if batch['video']==self.video and batch['offset']==len(cues):
                                cues.extend(batch['cues'])
                if new_meta or (segmented_at!=offset and (not units or units[-1]['end_s']<self.position+60)):
                    segmented_at=offset
                    stable=stable_prefix(cues,meta,bool(self.scene),self.engine=='index')
                    # Never associate an already-running preview index with a new
                    # prompt. A different final track is reconciled per unit.
                    if stable[:len(draft)]!=draft:
                        stable=[]
                    if len(stable)>len(draft):
                        preview.mkdir(exist_ok=True)
                        cache=preview/'audio'
                        cache.mkdir(exist_ok=True)
                        put(preview/'input.json',dict(video_id=self.video,units=stable,preview=True,
                                                      cache_dir=linux(cache),engine=self.engine,
                                                      scene_dir=linux(self.scene.folder) if self.scene else None))
                        if not draft:
                            self.events.append(dict(event='caption_prefix',epoch=time.time(),units=len(stable)))
                            self.prepare_device()
                        draft=stable
                    units=stable
                if meta and units:
                    with self.lock:
                        if self.units is not units and self.units and units[:len(self.units)]!=self.units:
                            raise ValueError('已确认的字幕发生变化，请重新打开视频。')
                        self.units,self.title=units,meta['title']
                        for i in candidates(units,self.position,30):
                            if i in self.ready:continue
                            record=cache_record(preview/'audio',i,verify=True)
                            if record:
                                self.ready[i]={**record,'audio_path':preview/'audio'/f'{i}.wav'}
                                self.events.append(dict(event='ready',index=i,epoch=time.time(),partial=True))
                if self.stop.wait(.035):
                    raise ValueError('观看已结束')
            capture=read(self.base/'captions.json')
            if capture['video']!=self.video or not capture['cues']:
                raise ValueError('字幕与视频不匹配')
            return capture
        put(self.base/'capture-request.json',dict(job=self.job,video=self.video,test_space=self.space))
        uri = self.base.as_uri()+'/'
        script = f"await (await import('{(HERE/'captions.mjs').as_uri()}')).collect('{uri}')"
        ego = shutil.which('ego-browser')
        if not ego:
            raise ValueError('本机找不到用于读取字幕的 Ego Lite。')
        with (self.base/'captions.log').open('w',encoding='utf-8') as log:
            result = subprocess.run([ego,'nodejs','-e',script],stdout=log,stderr=subprocess.STDOUT,timeout=95)
        if result.returncode or not (self.base/'captions.json').is_file():
            raise ValueError('未能取得英文字幕。可打开原视频确认字幕是否可用，再重新打开入口。')
        capture = read(self.base/'captions.json')
        if capture['video'] != self.video:
            raise ValueError('字幕与当前视频不匹配。')
        return capture

    def start_worker(self,early=False):
        with (self.base/'model.log').open('a',encoding='utf-8') as log:
            self.worker=subprocess.Popen(worker_command(self.engine,self.base),stdout=log,stderr=subprocess.STDOUT,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
        self.events.append(dict(event='worker_launched',epoch=time.time(),parallel=early))

    def run(self):
        try:
            if not self.warm_root and self.engine=='native' and not any((OUTPUT/'cache'/self.video).glob('*/*.json')):
                self.start_worker(early=True)
            capture = self.capture()
            self.prepare_device()
            units = segment(capture,bool(self.scene),self.engine=='index')
            if self.scene:self.scene.duration=capture['duration']
            source_starts={float(c['start_s']) for c in capture['cues']}
            cache = OUTPUT/'cache'/self.video/revision(self.video,units,self.engine,bool(self.scene))
            cache.mkdir(parents=True,exist_ok=True)
            ready = {i:r for i in range(len(units)) if (r:=cache_record(cache,i,verify=True))}
            cached=len(ready)
            self.cursor(min(self.position,max(0,capture['duration']-.1)))
            request=dict(video_id=self.video,units=units,cache_dir=linux(cache),engine=self.engine)
            if self.scene:request['scene_dir']=linux(self.scene.folder)
            # Import finished opening units before releasing the full manifest.
            # Each WSL worker also imports any work that was still in flight.
            if (self.base/'preview'/'input.json').exists():
                adopt_preview(self.base,request,True,cache)
                adopt_preview(self.base,request,False,cache)
            put(self.base/'input.json',request)
            with self.lock:
                for audio in self.streams.values():
                    if audio.index>=len(units) or audio.unit!=units[audio.index]:
                        raise ValueError('字幕来源切换时配音不一致，请重新打开视频。')
                for i,record in self.ready.items():
                    if i>=len(units) or self.units[i]!=units[i]:
                        raise ValueError('字幕来源切换时开头不一致，请重新打开视频。')
                    ready.setdefault(i,record)
                self.cache,self.units,self.ready,self.title = cache,units,ready,capture['title']
                self.estimated_starts={i for i,u in enumerate(units) if not self.scene and i and u['start_s'] not in source_starts
                                       and units[i-1]['end_s']==u['start_s']}
                if self.warm_root and not self.speaker and not (self.warm_root/'ready.json').exists():
                    near=self.opening_buffer(units)
                    if near and near[0] in ready:
                        missing=next((i for i in near if i not in ready and i not in self.streams),None)
                        if missing is not None:
                            self.wait_for_opening=(near[0],missing)
                            self.events.append(dict(event='opening_waits_for_uncached_cue',epoch=time.time(),index=missing))
                self.complete=True
                self.events.append(dict(event='captions',epoch=time.time(),units=len(units),cached=cached))
            prepared_clip=None
            while not self.stop.is_set():
                with self.lock:
                    window = list(candidates(units,self.position,30))
                    failure=self.base/'translation-error.json'
                    if failure.exists():
                        index=read(failure)['index']
                        raise ValueError(f"视频 {units[index]['start_s']:.0f} 秒处的字幕翻译失败，可切换视频继续配音。")
                    for i in window:
                        if i not in self.ready and (r:=cache_record(cache,i)):
                            self.ready[i]=r
                            self.events.append(dict(event='ready',index=i,epoch=time.time()))
                    missing = any(i not in self.ready for i in window)
                    if missing and self.worker is None and not self.warm_root:
                        self.start_worker()
                    self.message = ('正在启动本机模型…' if self.worker and not ((self.warm_root or self.base)/'ready.json').exists()
                                    else '正在准备中文配音…' if missing else '中文配音已就绪')
                    if self.worker and self.worker.poll() is not None and missing:
                        raise ValueError('本机配音未完成，请确认显卡空闲后重试。日志在 '+str(self.base/'model.log'))
                prepared_clip=self.prepare_next_clip(prepared_clip)
                self.wake.wait(.25)
                self.wake.clear()
        except Exception as exc:
            with self.lock:
                self.error = str(exc)
        finally:
            (self.base/'stop').touch()
            if (self.base/'preview').is_dir():
                (self.base/'preview'/'stop').touch()
            if self.worker and not self.warm_root:
                self.worker.wait()

    def state(self):
        with self.lock:
            visible = {i:dict(text=self.ready[i]['text'],duration=self.ready[i]['frames']/24000)
                       for i in candidates(self.units,self.position,32) if i in self.ready}
            live={i:dict(index=i,text=a.text,live=True,duration=None,bufferedSeconds=a.frames/a.rate)
                  for i,a in self.streams.items() if i not in self.ready}
            joins={}
            if visible and self.engine=='index':
                # Keep the preceding beats in the plan as the playback cursor passes them.
                indices=range(max(0,min(visible)-4),max(visible)+1)
                joins=plan_joins(self.ready,self.units,indices)
            for i,clip in (*visible.items(),*live.items()):
                if i in self.ready and 'play_start' in self.ready[i]:
                    clip['start']=self.ready[i]['play_start']
                    if i in joins:clip['join']=joins[i]
                elif i in self.estimated_starts:
                    clip['earlyBy']=min(1.2,(self.units[i-1]['end_s']-self.units[i-1]['start_s'])/3)
            first=next(candidates(self.units,self.start,30),None)
            message=self.message
            if self.wait_for_opening is not None:
                opening,missing=self.wait_for_opening
                if (missing in self.ready or missing in live or
                    next(candidates(self.units,self.position,30),None)!=opening):
                    self.wait_for_opening=None
                else:
                    visible.pop(opening,None)
                    live.pop(opening,None)
                    message='正在接好开头两句配音…'
            return dict(title=self.title, message=message,error=self.error,ready=visible,
                        streams=live,opening=live.get(first),
                        output=self.speaker.progress() if self.speaker else None,
                        count=len(self.units),complete=self.complete,video=self.video,start=self.start,selected=bool(self.warm_root))


def serve(session,port,open_browser,on_listen=None):
    controls_origin=getattr(session,'controls_origin',None)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def reply(self,status,body,kind='application/json; charset=utf-8'):
            self.send_response(status)
            self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store')
            if controls_origin and self.headers.get('Origin')==controls_origin:
                self.send_header('Access-Control-Allow-Origin',controls_origin)
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionResetError,BrokenPipeError,ConnectionAbortedError):
                pass

        def do_GET(self):
            if self.headers.get('Host') != host:
                return self.send_error(403)
            path = urlsplit(self.path).path
            if path=='/':
                with session.lock:
                    session.events.append(dict(event='page_opened',epoch=time.time()))
                body=(HERE/'watch.html').read_bytes()
                if session.warm_root:
                    src=(f'https://www.youtube.com/embed/{session.video}?enablejsapi=1&amp;autoplay=1&amp;mute=1'
                         f'&amp;controls=0&amp;disablekb=1&amp;playsinline=1&amp;origin=http://{host}&amp;start={int(session.start)}')
                    frame=f'<iframe id="movie" title="YouTube 视频" allow="autoplay; fullscreen" src="{src}"></iframe>'
                    body=body.replace(b'<div id="stage"><div id="movie"></div>',b'<div id="stage" class="preparing">'+frame.encode())
                return self.reply(200,body,'text/html; charset=utf-8')
            if path=='/state':
                return self.reply(200,json.dumps(session.state()).encode())
            if path=='/progress':
                speaker=session.speaker
                return self.reply(200,json.dumps(speaker.progress() if speaker else None).encode())
            if path=='/units':
                with session.lock:
                    times=[(u['start_s'],u['end_s']) for u in session.units]
                return self.reply(200,json.dumps(times).encode())
            self.send_error(404)

        def do_POST(self):
            origin=self.headers.get('Origin')
            if self.headers.get('Host')!=host or not origin or origin not in ('http://'+host,controls_origin):
                return self.send_error(403)
            try:
                length=int(self.headers.get('Content-Length',0))
                if not 0<length<=4096:
                    return self.send_error(400)
                payload=json.loads(self.rfile.read(length))
                if self.path=='/cursor':
                    session.cursor(float(payload['position']),payload.get('next'))
                    with session.lock:
                        if session.opening_deadline:
                            session.caption_deadline = session.last_seen + 85
                            session.opening_deadline = 0.
                    if type(payload.get('knownCount')) is int:
                        with session.lock:
                            state=session.state()
                            if session.scene:
                                position=float(payload['position'])
                                ready=session.scene.update(position,payload.get('audible') is True,
                                                           min(1.,max(0.,float(payload.get('volume',0)))),
                                                           buffering=payload.get('buffering') is True)
                                state['sceneReady']=ready
                                if session.scene.error:state['error']=session.scene.error
                                if ready and not payload.get('preparingOnly') and session.speaker is None and not session.stop.is_set():
                                    session.speaker=session.open_speaker()
                                    session.speaker.scene=session.scene
                            if payload['knownCount']!=state['count'] or payload.get('knownComplete')!=state['complete']:
                                state['times']=[(u['start_s'],u['end_s']) for u in session.units]
                        return self.reply(200,json.dumps(state).encode())
                elif self.path=='/speaker':
                    seq=float(payload['seq'])
                    idx=payload.get('index')
                    with session.lock:
                        if session.stop.is_set():
                            return self.reply(409,b'{}')
                        if idx is not None and type(idx) is not int:return self.send_error(400)
                        live=None
                        if idx is not None and payload.get('live') is True:
                            live=session.streams.get(idx)
                            if live is None and session.speaker:
                                playing=session.speaker.live
                                if playing and playing.index==idx:live=playing
                        if idx is not None and not live and idx not in session.ready:
                            return self.send_error(400)
                        if session.speaker is None and idx is not None:
                            try:
                                session.speaker=session.open_speaker()
                                session.speaker.scene=session.scene
                            except Exception as exc:
                                session.error='无法打开 Windows 扬声器，请检查默认输出设备。'
                                raise ValueError(session.error) from exc
                        speaker=session.speaker
                        if idx is not None:
                            picture=float(payload.get('picture',session.units[idx]['start_s']))
                            if not math.isfinite(picture):return self.send_error(400)
                        if live:
                            from opening_audio import PacedAudio
                            speed=1.
                            offset=None if payload.get('resume') is True else max(0.,float(payload.get('offset',0)))
                            current=speaker.live
                            if offset is None and isinstance(current,PacedAudio) and current.index==idx:
                                wav=current
                                wav.budget=speaker.offset/speaker.rate+wav.unit['end_s']-picture
                            else:
                                source=live.source if isinstance(live,PacedAudio) else live
                                wav=PacedAudio(source,picture,offset or 0.)
                        elif idx is not None:
                            length=session.ready[idx]['frames']/24000
                            offset=min(length,max(0.,float(payload.get('offset',0))))
                            wav,speed,length=session.finished_clip(idx,picture,offset)
                    if speaker:
                        decoded=speaker.command(seq,idx,wav if idx is not None else None,
                                        offset if idx is not None else 0.,
                                        speed if idx is not None else 1., min(1.,max(0.,float(payload.get('volume',1)))))
                        return self.reply(200,json.dumps(dict(duration=decoded,live=live is not None,
                            speed=speed if idx is not None else 1.,
                            sourceDuration=length if idx is not None and live is None else None)).encode())
                elif self.path=='/volume':
                    if session.speaker:
                        session.speaker.volume=min(1.,max(0.,float(payload['volume'])))
                elif self.path=='/leave':
                    with session.lock:
                        session.departed=time.monotonic()
                        if session.speaker:
                            session.speaker.command(float(payload['seq']),None,None,0,1,0)
                elif self.path=='/event':
                    with session.lock:
                        entry=dict(event=str(payload['event'])[:40],position=payload.get('position'),
                                   index=payload.get('index'),epoch=time.time())
                        if entry['event']=='cue_end' and session.speaker:
                            progress=session.speaker.progress()
                            if progress and progress['index']==entry['index']:
                                entry['underrun_frames']=progress.get('underrun_frames')
                        session.events.append(entry)
                elif self.path=='/end':
                    session.stop.set()
                else:
                    return self.send_error(404)
                self.reply(200,b'{}')
            except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
                self.send_error(400)

    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    server.timeout=.4
    host=f'127.0.0.1:{server.server_port}'
    print('本机播放页  http://'+host,flush=True)
    print('模型由中文配音总开关控制。' if session.warm_root else '关闭观看页后会自动释放模型，也可点「结束」。',flush=True)
    session.cursor(session.start)
    worker=threading.Thread(target=session.run)
    worker.start()
    stream_thread=None
    if session.engine=='native' and session.warm_root and not session.scene:
        stream_thread=threading.Thread(target=session.follow_audio)
        stream_thread.start()
    try:
        if on_listen:
            on_listen('http://'+host)
        if open_browser:
            webbrowser.open('http://'+host)
        while not session.stop.is_set() and time.monotonic()<max(session.last_seen+95,session.opening_deadline):
            server.handle_request()
            if session.departed is not None and time.monotonic()-session.departed>5:
                break
    finally:
        session.stop.set()
        (session.base/'stop').touch()
        server.server_close()
        if stream_thread:stream_thread.join()
        session.close_audio()
        worker.join()
        if session.scene:session.scene.thread.join()
        put(session.base/'viewing.json',dict(video=session.video,events=session.events,error=session.error))
