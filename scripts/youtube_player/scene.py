"""Fetch only nearby original-audio windows and follow the YouTube picture clock."""
import json
import math
from pathlib import Path
import subprocess
import threading
import time
from urllib.request import getproxies
import wave
from concurrent.futures import FIRST_COMPLETED,Future,ThreadPoolExecutor,wait

import numpy as np

from dub_queue import read,candidates
from scene_layout import SceneLayout


BLOCK = 16
VERSION = 'en-htdemucs-campp-v2'
ROOT = Path(__file__).resolve().parents[2]
WORKER = Path(__file__).with_name('scene_separator.py')


def clean_background(bed,vocals,rate):
    """Lower quiet, centered speech leaking through the separator, keeping stereo ambience."""
    if len(bed)!=len(vocals) or not len(bed) or not np.any(vocals):return bed
    hop=round(.04*rate)
    pad=(-len(bed))%hop
    stereo=bed.astype('float32')
    mid=stereo.mean(axis=1)
    side=(stereo[:,0]-stereo[:,1])*.5
    def frames(x):
        return np.pad(x,(0,pad)).reshape(-1,hop)
    def power(x):
        return np.sqrt(np.mean(x*x,axis=1)+1.)
    m,s,v=frames(mid),frames(side),frames(vocals.astype('float32'))
    center,width,voice=power(m),power(s),power(v)
    corr=np.abs(np.mean(m*v,axis=1))/(center*voice)
    evidence=(np.clip((voice-180)/480,0,1)*np.clip((.20-center/voice)/.13,0,1)
              *np.clip((.85-width/center)/.55,0,1)*np.clip((corr-.06)/.18,0,1))
    smooth=np.convolve(np.pad(evidence,(2,2),mode='edge'),[.1,.2,.4,.2,.1],mode='valid')
    reduction=np.interp(np.arange(len(mid)),(np.arange(len(smooth))+.5)*hop,smooth)
    filtered_mid = suppress_voice_residue(mid * (1 - .78 * reduction), side, vocals, rate)
    return np.rint(np.clip(stereo + (filtered_mid - mid)[:, None], -32768, 32767)).astype('<i2')


def suppress_voice_residue(center, side, vocals, rate):
    """Attenuate weak center-channel remnants where the original voice dominates."""
    hop = max(1, round(.020 * rate))
    size = 2 * hop
    window = np.sqrt(np.hanning(size + 1)[:-1])
    padding = (hop, hop + (-len(center)) % hop)

    def frames(x):
        return np.lib.stride_tricks.sliding_window_view(np.pad(x, padding), size)[::hop]

    middle, sides, speech = (frames(x) for x in (center, side, vocals))
    removed = np.zeros(len(center) + sum(padding))
    # Ignore reference energy below the level of a soft consonant. The window
    # sum converts a bin amplitude to the corresponding full-scale PCM units.
    floor = (window.sum() * 12) ** 2
    for start in range(0, len(middle), 64):
        section = slice(start, start + 64)
        spectrum = np.fft.rfft(middle[section] * window)
        side_power = np.abs(np.fft.rfft(sides[section] * window)) ** 2
        voice_power = np.abs(np.fft.rfft(speech[section] * window)) ** 2
        # Demand a clear margin over both the center and spatial ambience in
        # the same band. A distinct instrument or effect can coexist with speech.
        bed_power = np.abs(spectrum) ** 2 + 4 * side_power + floor
        ratio = voice_power / bed_power
        cut = .94 * np.clip((ratio - 32) / (ratio + 128), 0, 1)
        difference = np.fft.irfft(spectrum * cut, n=size) * window
        left = start * hop
        right = left + len(difference) * hop
        removed[left:right] += difference[:, :hop].ravel()
        removed[left + hop:right + hop] += difference[:, hop:].ravel()
    return center - removed[hop:hop + len(center)]


def linux(path):
    path = path.resolve()
    return '/mnt/'+path.drive[0].lower()+'/'+ '/'.join(path.parts[1:])

class Separator:
    def __init__(self,root):
        self.lock=threading.Lock()
        with (root/'scene.log').open('wb') as log:
            self.process=subprocess.Popen(['wsl','-d','Ubuntu-AI','--exec','/srv/ai/venvs/speech-preprocess/bin/python',
                '-u',WORKER,linux(root/'scene-ready.json')],stdin=subprocess.PIPE,stdout=log,stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW)

    def separate(self,request,marker,stop):
        with self.lock:
            if stop.is_set() or marker.exists():return
            self.process.stdin.write((json.dumps(request)+'\n').encode())
            self.process.stdin.flush()
            deadline=time.monotonic()+65
            while not marker.exists():
                if (stop_file:=marker.parent/(request['token']+'.error')).is_file():
                    raise ValueError(stop_file.read_text('utf8'))
                if self.process.poll() is not None or time.monotonic()>deadline:raise ValueError('原声分离失败')
                time.sleep(.08)

    def close(self):
        try:self.process.stdin.close()
        except OSError:pass


def run_resolver(args,timeout,stop,cancel):
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        deadline = time.monotonic()+timeout
        try:
            while not stop.is_set() and not (cancel and cancel.is_set()) and time.monotonic()<deadline:
                try:
                    output,diagnostic = proc.communicate(timeout=.25)
                except subprocess.TimeoutExpired:
                    continue
                if proc.returncode:
                    message=diagnostic.lower()
                    cause=next((tag for tag in ('timed out','403','429','format is not available','not a bot','unable to download')
                                if tag.encode() in message),'extractor')
                    raise ValueError(f'原声轨读取失败 ({cause})')
                return output
            raise TimeoutError('原声轨读取超时')
        finally:
            if proc.poll() is None:proc.kill()

def resolve_stream(video,stop,quick=False,client=None,cancel=None):
    exe = ROOT/'.venv/Scripts/yt-dlp.exe'
    options='youtube:skip=dash,hls,translated_subs'
    if client:options+=';player_client='+client+';player_skip=configs,initial_data'
    formats=['--extractor-args',options] if quick else []
    info = json.loads(run_resolver([str(exe),'--ignore-config','--no-playlist','--no-warnings',
        '--socket-timeout','5' if quick else '8','--extractor-retries','0','--retries','0' if quick else '1','--js-runtimes','node',*formats,
        '-f','ba[language^=en]/ba[language_preference>=0]/ba','-J','https://www.youtube.com/watch?v='+video],26 if quick else 55,stop,cancel))
    if not isinstance(info,dict) or info.get('id')!=video or info.get('language') and not info['language'].lower().startswith('en'):
        raise ValueError('未取得英文原声轨')
    return info


class OpeningLookup:
    def __init__(self,video):
        self.video=video
        self.created=time.monotonic()
        self.stop=threading.Event()
        self.future=Future()
        def run():
            try:self.future.set_result(resolve_stream(video,self.stop,True,'visionos'))
            except Exception as exc:self.future.set_exception(exc)
        threading.Thread(target=run,name='youtube-source-lookup',daemon=True).start()

    def matches(self,video):
        return self.video==video and time.monotonic()-self.created<75 and not self.stop.is_set()


def scene_folder(scenes,video,keep_vocals):
    version=VERSION+'-vocals-v1' if keep_vocals else VERSION
    folder=scenes/version/video
    if not keep_vocals:return folder
    adaptive=scenes/(version+'-opening-cue')/video
    old=scenes/(version+'-opening8')/video
    for candidate in (adaptive,old,folder):
        if any(candidate.glob('[0-9]*.json')):return candidate
    return adaptive


class Scene:
    page_source_end = 17.25
    page_decode_seconds = 32
    last_page_block = 2

    def __init__(self, session, separator, early_lookup=None):
        self.early_lookup=early_lookup
        self.session = session
        self.keep_vocals = session.engine=='index'
        scenes=session.base.parents[1]/'scenes'
        self.folder=scene_folder(scenes,session.video,self.keep_vocals)
        self.layout=SceneLayout(self.folder)
        self.folder.mkdir(parents=True,exist_ok=True)
        self.position = session.start
        self.duration = math.inf
        self.clock = (session.start,0.,False,0.,None)
        self.next_sample = None
        self.blocks = {}
        self.error = ''
        self.separator=separator
        self.stream = None
        self.decoder = None
        self.source_pool=None
        self.remote_start=None
        self.page_audio=None
        self.checked_page=0
        self.range_start = self.range_end = 0.
        self.thread = threading.Thread(target=self.prepare,name='youtube-scene')
        self.thread.start()

    def resolve(self,quick=False,client=None,cancel=None):
        pending=self.early_lookup if quick else None
        if pending:
            self.early_lookup=None
            try:
                while not pending.future.done():
                    if self.session.stop.is_set() or (cancel and cancel.is_set()):raise InterruptedError()
                    time.sleep(.05)
                return pending.future.result()
            finally:pending.stop.set()
        return resolve_stream(self.session.video,self.session.stop,quick,client,cancel)

    def open_first_window(self,left,right):
        # Some apparently valid track URLs fail in ffmpeg. Keep the fallback
        # alive until a whole playable window exists, not just its metadata.
        cancel=threading.Event()
        def fetch(quick):
            stream=self.resolve(quick,'visionos' if quick else None,cancel)
            duration=float(stream['duration'])
            end=min(duration,left+5*BLOCK+2)
            path=self.session.base/('source-quick.pcm' if quick else 'source-full.pcm')
            if duration<=left:return stream,None,path,end
            proc=self.open_range(path,stream,left,end)
            try:
                self.wait_range(proc,path,0,min(right,duration)-left,right>=duration-.05,cancel)
                return stream,proc,path,end
            except BaseException:
                self.discard_range(proc,path)
                raise
        winner=None
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs=[pool.submit(fetch,True)]
            try:
                pending=set(jobs)
                done,_=wait(pending,timeout=2)
                if not done or jobs[0].exception() is not None:
                    jobs.append(pool.submit(fetch,False))
                    pending.add(jobs[-1])
                while pending:
                    done,pending=wait(pending,return_when=FIRST_COMPLETED)
                    for future in done:
                        try:
                            self.stream,self.decoder,self.range_path,self.range_end=future.result()
                            self.duration=float(self.stream['duration'])
                            self.range_start=left
                            winner=future
                            return
                        except (ValueError,TimeoutError) as exc:error=exc
                raise error
            finally:
                cancel.set()
                for job in jobs:
                    if job is winner:continue
                    try:_,proc,path,_=job.result()
                    except Exception:continue
                    self.discard_range(proc,path)

    @staticmethod
    def discard_range(proc,path):
        if proc is not None:
            if proc.poll() is None:proc.kill()
            proc.wait()
        path.unlink(missing_ok=True)

    def close_decoder(self):
        if self.decoder:
            self.discard_range(self.decoder,self.range_path)
            self.decoder=None

    def wait_range(self,proc,path,offset,seconds,at_end,cancel=None):
        end=offset+round(seconds*44100)*4
        deadline=time.monotonic()+40
        while not path.exists() or path.stat().st_size<end:
            if self.session.stop.wait(.08) or (cancel and cancel.is_set()):raise InterruptedError()
            code=proc.poll()
            if code==0 and path.exists() and at_end and path.stat().st_size>max(offset,end-44100*4*.7):break
            if code is not None or time.monotonic()>deadline:raise ValueError('原声片段没有完整到达')

    def decode_window(self,left,right,temp):
        if self.decoder is None or left<self.range_start or right>self.range_end+.001:
            self.close_decoder()
            self.range_start=left
            self.range_end=min(self.duration,left+5*BLOCK+2)
            self.range_path=self.session.base/'source-range.pcm'
            self.decoder=self.open_range(self.range_path,self.stream,left,self.range_end)
        # The next few windows download while the CPU separates the first one.
        offset=round((left-self.range_start)*44100)*4
        end=round((right-self.range_start)*44100)*4
        self.wait_range(self.decoder,self.range_path,offset,right-left,right>=self.duration-.05)
        with self.range_path.open('rb') as raw,wave.open(str(temp),'wb') as wav:
            raw.seek(offset)
            wav.setparams((2,2,44100,0,'NONE','not compressed'))
            wav.writeframes(raw.read(end-offset))

    def open_range(self,path,stream,start,end):
        args = ['ffmpeg','-hide_banner','-loglevel','error','-nostdin','-y','-rw_timeout','12000000']
        proxy = getproxies().get('https')
        if proxy:args+=['-http_proxy',proxy]
        headers = ''.join(k+': '+v+'\r\n' for k,v in stream.get('http_headers',{}).items()
                          if k.lower() in ('user-agent','origin','referer','accept'))
        if headers:args+=['-headers',headers]
        if start:args+=['-ss',str(start)]
        args+=['-i',stream['url'],'-t',str(end-start),'-vn','-ac','2','-ar','44100',
               '-flush_packets','1','-f','s16le',str(path)]
        path.unlink(missing_ok=True)
        return subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)

    def page_window(self,left,right,temp):
        path=self.session.base/'browser-opening.webm'
        if path.exists() and path.stat().st_size>self.checked_page:
            try:
                packet=path.read_bytes()
                self.checked_page=len(packet)
                decoded=subprocess.run(['ffmpeg','-v','error','-nostdin','-protocol_whitelist','pipe',
                    '-f','matroska','-i','pipe:0','-map','0:a:0','-t',str(self.page_decode_seconds),'-ac','2','-ar','44100',
                    '-f','s16le','pipe:1'],input=packet,capture_output=True,timeout=4,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                if decoded.returncode==0:self.page_audio=decoded.stdout
            except (OSError,subprocess.TimeoutExpired):pass
        first,last=round(left*44100)*4,round(right*44100)*4
        if not self.page_audio or len(self.page_audio)<last:return False
        with wave.open(str(temp),'wb') as wav:
            wav.setparams((2,2,44100,0,'NONE','not compressed'))
            wav.writeframes(self.page_audio[first:last])
        return True

    def source_window(self,index,left,right,temp,attempt):
        # Keep the online reader fetching subsequent blocks even when the page
        # already holds enough clear audio for the first sentence.
        if not index and not attempt and self.keep_vocals and self.stream is None and self.remote_start is None:
            self.source_pool=ThreadPoolExecutor(max_workers=1)
            self.remote_start=self.source_pool.submit(self.open_first_window,left,right)
        while not self.session.stop.is_set():
            if right<=self.page_source_end and self.page_window(left,min(right,self.duration),temp):
                with self.session.lock:
                    self.session.events.append(dict(event='page_source_window',index=index,epoch=time.time()))
                return
            if self.remote_start is None or self.remote_start.done():break
            self.session.stop.wait(.05)
        if self.session.stop.is_set():raise InterruptedError()
        if self.remote_start is not None:
            pending,self.remote_start=self.remote_start,None
            pending.result()
        if right>self.page_source_end:self.page_audio=None
        if self.stream is None:
            if attempt==0:self.open_first_window(left,right)
            else:
                self.stream=self.resolve()
                self.duration=float(self.stream['duration'])
        if left<self.duration:self.decode_window(left,min(right,self.duration),temp)

    def opening_units(self):
        return self.session.units

    def separate(self,index):
        folder=self.folder
        temp=self.session.base/'source-window.wav'
        plan=self.layout.adaptive and not self.layout.plan.exists()
        if self.layout.adaptive and (index or not plan):self.layout.fix_opening(self.session.units)
        start=self.layout.start(index)
        left=max(0,start-1)
        for attempt in range(2):
            began=time.monotonic()
            try:
                have=0
                if plan and index==0:
                    # Translation and metadata can arrive while the first PCM is in flight.
                    self.source_window(0,0,3.5,temp,attempt)
                    have=3.5
                    self.layout.fix_opening(self.opening_units())
                    plan=False
                end=self.layout.start(index+1)
                right=end+(.5 if not index and self.layout.adaptive else 1)
                if right>have:self.source_window(index,left,right,temp,attempt)
                if start>=self.duration:return
                with self.session.lock:
                    self.session.events.append(dict(event='source_window_ready',index=index,start=left,
                        end=min(right,self.duration),epoch=time.time()))
                break
            except (ValueError,TimeoutError) as exc:
                stage='source_decode' if self.stream is not None else 'source_resolve'
                with self.session.lock:
                    self.session.events.append(dict(event=stage+'_retry',attempt=attempt+1,elapsed=round(time.monotonic()-began,2),
                                                    reason=str(exc),epoch=time.time()))
                self.close_decoder()
                self.stream=None
                if attempt or self.session.stop.is_set():raise
        request=dict(folder=linux(folder),source=linux(temp),start=start,trim=start-left,length=end-start,keep_vocals=self.keep_vocals,
                     id=str(index),token=self.session.job,bank=linux(ROOT/'voice-templates/knowledge-zh-v1/bank.json'))
        self.separator.separate(request,folder/f'{index}.json',self.session.stop)
        temp.unlink(missing_ok=True)

    def prepare(self):
        try:
            while not self.session.stop.is_set():
                position=self.position
                if position>0 and self.layout.cue_blocks and not self.layout.plan.exists():
                    self.layout.fix_opening(self.session.units)
                first=self.layout.index(position)
                ahead=self.layout.index(position+3*BLOCK)
                units=self.session.units
                cue=next(candidates(units,position,0),None)
                left=self.layout.index(units[cue]['start_s']) if cue is not None else first
                for i in [first,*range(left,first),*range(first+1,ahead+1)]:
                    start=self.layout.start(i)
                    if start>=self.duration:break
                    if i in self.blocks:continue
                    marker=self.folder/f'{i}.json'
                    if not marker.exists():self.separate(i)
                    if self.session.stop.is_set() or not marker.exists():break
                    with wave.open(str(self.folder/f'{i}.wav'),'rb') as wav:
                        data=np.frombuffer(wav.readframes(wav.getnframes()),dtype='<i2').reshape(-1,2)
                    if self.keep_vocals:
                        with wave.open(str(self.folder/f'{i}.vocals.wav'),'rb') as wav:
                            vocals=np.frombuffer(wav.readframes(wav.getnframes()),dtype='<i2')
                            data=clean_background(data,vocals,wav.getframerate())
                    meta=read(marker)
                    new={k:v for k,v in self.blocks.items() if min(first-1,left)<=k<=ahead}
                    new[i]=data
                    self.blocks=new
                    if start+meta['duration']<self.layout.start(i+1)-.025:self.duration=start+meta['duration']
                    break
                self.session.stop.wait(.08)
        except Exception as exc:
            if not self.session.stop.is_set():
                self.error='未能读取这条视频的原声，已切回原声播放。'
                with self.session.lock:
                    self.session.events.append(dict(event='scene_error',reason=type(exc).__name__,epoch=time.time()))
        finally:
            if self.early_lookup:self.early_lookup.stop.set()
            if self.source_pool:self.source_pool.shutdown(wait=True)
            self.close_decoder()
            (self.session.base/'browser-opening.webm').unlink(missing_ok=True)
            (self.session.base/'source-range.pcm').unlink(missing_ok=True)
            (self.session.base/'source-window.wav').unlink(missing_ok=True)

    def update(self,position,playing,volume,buffering=False):
        self.position=position
        now=time.monotonic()
        last=self.clock
        held=None
        if buffering and not playing and volume>0:
            if last[4] is not None:held=last[4]
            elif last[2] and now-last[1]<.55:held=now
        self.clock=(position,now,playing,volume,held)
        return position>=self.duration-.02 or self.layout.index(position) in self.blocks

    def sound_active(self):
        _,at,playing,volume,held=self.clock
        now=time.monotonic()
        return volume>0 and now-at<.55 and (playing or held is not None and now-held<.38)

    def render(self,count,rate,channels):
        position,at,playing,volume,held=self.clock
        elapsed=time.monotonic()-at
        held_for=0 if held is None else time.monotonic()-held
        if (not playing and held is None) or volume<=0 or elapsed>.55 or held_for>=.38:
            self.next_sample=None
            return None
        picture=position+(elapsed if playing else held_for)
        pos=self.next_sample
        if pos is None or abs(pos-picture)>.09:pos=picture
        self.next_sample=pos+count/rate
        index=self.layout.index(pos)
        data=self.blocks.get(index)
        if data is None:return None
        frames=(pos-self.layout.start(index))*44100+np.arange(count)*(44100/rate)
        split=np.searchsorted(frames,len(data))
        if split<count:
            following=self.blocks.get(index+1)
            if following is not None:
                frames-=max(0,len(data)-2048)
                data=np.concatenate((data[-2048:],following[:2048]))
            else:frames=frames[:split]
        frames=frames[(frames>=0)&(frames<len(data))]
        left=frames.astype(int)
        right=np.minimum(left+1,len(data)-1)
        mix=data[left].astype('float32')+(data[right].astype('float32')-data[left])*(frames-left)[:,None]
        if channels==1:mix=mix.mean(axis=1,keepdims=True)
        if held is not None:
            gain=np.maximum(0,1-(held_for+np.arange(len(mix))/rate)/.38)**2
            mix*=gain[:,None]
        return mix*volume*.92
