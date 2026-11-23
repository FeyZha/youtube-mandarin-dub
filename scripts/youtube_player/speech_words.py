"""Locate English subtitle phrases in the separated, time-stamped original speech."""
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import sysconfig
import threading
import time

from dub_queue import put,read
from scene_layout import SceneLayout


def tokens(text):
    return re.findall(r"[a-z0-9]+",text.lower().replace("’","'"))


def locate(rows,unit):
    target=tokens(unit['source_text'])
    if not target:return None
    a,b=unit['start_s'],unit['end_s']
    words=[(part,left,right) for left,right,word in rows if a-4<=right and left<=b+4 for part in tokens(word)]
    best=None
    for first in range(len(words)):
        for count in range(max(1,len(target)-2),min(len(words)-first,len(target)+2)+1):
            chunk=words[first:first+count]
            left,right=chunk[0][1],chunk[-1][2]
            if right-left<.16 or abs(left-a)>4 or abs(right-b)>5:continue
            hits=SequenceMatcher(None,target,[w[0] for w in chunk],autojunk=False).get_matching_blocks()
            matched=sum(part.size for part in hits)
            if matched/len(target)<(.99 if len(target)<=3 else .72) or matched/count<.75:continue
            hit=next(h for h in hits if h.size)
            last=hits[-2]
            left=chunk[hit.b][1];right=chunk[last.b+last.size-1][2]
            score=2*matched/(len(target)+count)-.017*abs(left-a)-.009*abs(right-b)
            if best is None or score>best[0]:best=(score,left,right)
    return (best[1],best[2]) if best else None


def cached_voice_seconds(folder,unit):
    """Budget speech only when the already available original words match this cue."""
    rows=[]
    for i in SceneLayout(folder).covering(unit['start_s']-4,unit['end_s']+4):
        path=folder/f'{i}.words-v1.json'
        if path.is_file():rows.extend(read(path))
    match=locate(rows,unit) if rows else None
    if match is None:return None
    left,right=match
    cursor=left
    pauses=0.
    for start,end,_ in sorted(rows):
        if end<=left or start>=right:continue
        if start-cursor>.35:pauses+=start-cursor
        cursor=max(cursor,end)
    return right-left-pauses


class WordClock:
    def __init__(self,device='cpu'):
        self.device=device
        self.process=None
        self.ready=False
        self.lock=threading.RLock()
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='upcoming-words')
        self.cancel=threading.Event()
        self.future=None
        self.upcoming=None
        self.prepared={}
        self.used=[]

    def start(self):
        if self.process is None:
            env=os.environ.copy()
            if self.device=='cuda':
                libs=Path(sysconfig.get_paths()['purelib'])/'nvidia'
                dirs=[str(libs/pkg/'lib') for pkg in ('cublas','cudnn')]
                if env.get('LD_LIBRARY_PATH'):dirs.append(env['LD_LIBRARY_PATH'])
                env['LD_LIBRARY_PATH']=os.pathsep.join(dirs)
            self.process=subprocess.Popen(['/srv/ai/venvs/speech-asr/bin/python','-u',__file__,self.device],env=env,
                text=True,encoding='utf8',stdin=subprocess.PIPE,stdout=subprocess.PIPE)

    def _receive(self,timeout):
        if not select.select([self.process.stdout],[],[],timeout)[0]:
            raise TimeoutError('Speech alignment timed out')
        return json.loads(self.process.stdout.readline())

    def finish_warm(self):
        with self.lock:
            if self.ready:return
            self.start()
            try:
                self.ready=self._receive(30)==self.device
                if not self.ready:raise RuntimeError('Speech alignment initialization failed')
            except (OSError,ValueError,RuntimeError):
                self._stop_process()
                if self.device=='cpu':raise
                self.device='cpu'
                self.finish_warm()

    def _stop_process(self):
        if self.process:
            try:self.process.stdin.close()
            except BrokenPipeError:pass
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait()
            self.process.stdout.close()
            self.process=None
        self.ready=False

    def close(self):
        self.cancel.set()
        self.pool.shutdown(wait=True,cancel_futures=True)
        self._stop_process()

    def _request(self,message):
        with self.lock:
            for _ in range(2):
                try:
                    self.finish_warm()
                    self.process.stdin.write(json.dumps(message)+'\n')
                    self.process.stdin.flush()
                    rows=self._receive(12)
                    if isinstance(rows,list):return rows
                    if self.device=='cpu':return None
                except (ValueError,OSError,RuntimeError):
                    pass
                self._stop_process()
                self.device='cpu'
            return None

    @staticmethod
    def _context(folder,i):
        signature=[]
        for n in (i-1,i,i+1):
            try:
                info=(folder/f'{n}.vocals.wav').stat()
                signature.append((info.st_ino,info.st_mtime_ns,info.st_size))
            except FileNotFoundError:
                signature.append(None)
        return tuple(signature)

    def _english(self,folder,i,context):
        return self._request([str(folder),i,bool(context[0]),bool(context[2])])

    def prefetch(self,folder,unit,stop_files):
        # Keep at most one upcoming turn. Provisional words stay in memory until
        # the foreground sees the same neighbouring audio and needs the block.
        key=(folder,unit['start_s'],unit['end_s'],stop_files)
        if self.upcoming==key:return
        self.cancel.set()
        if self.future:self.future.cancel()
        self.cancel=threading.Event()
        self.upcoming=key
        self.future=self.pool.submit(self._prepare,folder,unit,stop_files,self.cancel)

    def _prepare(self,folder,unit,stops,cancel):
        indices=list(SceneLayout(folder).covering(unit['start_s'],unit['end_s'])[:2])
        deadline=time.monotonic()+12
        while indices and time.monotonic()<deadline and not cancel.is_set():
            if any(p.exists() for p in stops):return
            for i in indices.copy():
                # The separator atomically publishes the vocal track before
                # measuring pitch and speaker identity for the same block.
                if not (folder/f'{i}.vocals.wav').is_file():continue
                with self.lock:
                    if cancel.is_set():return
                    context=self._context(folder,i)
                    key=(folder,i,context)
                    if not (folder/f'{i}.words-v1.json').exists() and key not in self.prepared:
                        began=time.time()
                        rows=self._english(folder,i,context)
                        if rows is not None and not cancel.is_set():
                            if len(self.prepared)>=2:self.prepared.pop(next(iter(self.prepared)))
                            self.prepared[key]=(rows,began,time.time())
                indices.remove(i)
            if indices:cancel.wait(.05)

    def span(self,folder,unit):
        timing = self.timing(folder,unit)
        return timing[:2] if timing else None

    def mandarin(self,path,text):
        return self._request(dict(action='align_zh',path=str(path),text=text)) or []

    def timing(self,folder,unit):
        rows=[]
        self.used=[]
        for i in SceneLayout(folder).covering(unit['start_s']-4,unit['end_s']+4):
            if not (folder/f'{i}.json').exists():continue
            cache=folder/f'{i}.words-v1.json'
            if not cache.exists():
                with self.lock:
                    context=self._context(folder,i)
                    prepared=self.prepared.pop((folder,i,context),None)
                    if prepared:
                        block,began,ended=prepared
                    else:
                        began=time.time()
                        block=self._english(folder,i,context)
                        ended=time.time()
                    if block is None:continue
                    put(cache,block)
                    self.used.append(dict(block=i,prefetched=bool(prepared),start=began,end=ended))
            rows.extend(read(cache))
        match = locate(rows,unit)
        if not match:
            return None
        # Include interjections that the captions omitted. Look only in the audio
        # already aligned for this turn, without waiting for another chunk.
        next_onset = min((left for left,right,_ in rows if right > match[1]+.025
                          and left >= match[0] and left <= match[1]+2.5), default=None)
        return (*match,next_onset)


def worker():
    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio
    import numpy as np
    device=sys.argv[1] if len(sys.argv)>1 else 'cpu'
    model=WhisperModel('/srv/ai/models/faster-whisper-small',device=device,
                       compute_type='int8_float32' if device=='cuda' else 'int8',cpu_threads=4,local_files_only=True)
    segments,_=model.transcribe(np.zeros(16000,'f4'),language='en',word_timestamps=True,beam_size=2)
    list(segments)
    print(json.dumps(device),flush=True)
    for line in sys.stdin:
        try:
            req=json.loads(line)
            if isinstance(req,dict) and req.get('action')=='align_zh':
                from mandarin_alignment import align_mandarin
                rows=align_mandarin(model,decode_audio(req['path'],sampling_rate=16000),req['text'])
                print(json.dumps(rows),flush=True)
                continue
            directory,i,has_before,has_after=req
            folder=Path(directory)
            def load(n):return decode_audio(str(folder/f'{n}.vocals.wav'),sampling_rate=16000)
            core=load(i)
            pad=2*16000
            before=load(i-1)[-pad:] if has_before else np.empty(0,'f4')
            after=load(i+1)[:pad] if has_after else np.empty(0,'f4')
            layout=SceneLayout(folder)
            start,end=layout.start(i),layout.start(i+1)
            origin=start-len(before)/16000
            segments,_=model.transcribe(np.concatenate((before,core,after)),language='en',beam_size=2,
                word_timestamps=True,condition_on_previous_text=False)
            rows=[(round(origin+w.start,3),round(origin+w.end,3),w.word.strip())
                  for seg in segments for w in seg.words if start<=origin+(w.start+w.end)/2<end]
            print(json.dumps(rows),flush=True)
        except (ValueError,OSError,RuntimeError) as exc:
            print(f'Speech alignment: {exc}',file=sys.stderr)
            print('false',flush=True)


if __name__=='__main__':worker()
