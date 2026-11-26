"""Local candidate speech worker using the light edition's video queue."""
import concurrent.futures
import fcntl
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

BASE, PROJECT = map(Path, sys.argv[1:3])


def watch_owner():
    while os.read(0, 1):
        pass
    if not (BASE/'stop').exists():
        (BASE/'owner-lost.json').write_text(json.dumps({'epoch':time.time()}))
        (BASE/'stop').touch()
    try:
        job = json.loads((BASE/'active.json').read_bytes())['job']
    except (OSError, ValueError, KeyError):
        return
    if isinstance(job, str) and re.fullmatch(r'[0-9a-f]{32}', job):
        folder = BASE.parents[1]/'sessions'/job
        if folder.is_dir():
            (folder/'stop').touch()
            if (folder/'preview').is_dir():
                (folder/'preview'/'stop').touch()


if '--owner-pipe' in sys.argv[4:]:
    threading.Thread(target=watch_owner, name='windows-owner', daemon=True).start()

sys.path.insert(0,str(PROJECT/'scripts/youtube_player'))
os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',MODELSCOPE_OFFLINE='1',
                  HF_HOME='/srv/ai/cache/huggingface',TORCH_HOME='/srv/ai/cache/torch')
import torch
from dub_queue import put, video_jobs
import index_voice
from lite_delivery import clear_reference, performance_text, SilentTake, LiteIndexVoice
from lite_words import WordClock
from voice_candidates import CandidateVoice
import worker

PROFILE = sys.argv[3] if len(sys.argv) > 3 else 'cosy'
ENGINE, MODEL, MODE = {
    'vox': ('vox-fast', 'VoxCPM2', 'bf16-cpu-codec-graph-10'),
    'cosy': ('cosy', 'CosyVoice 3 0.5B', 'fp32-rl'),
}[PROFILE]


class CandidateDialogue(index_voice.IndexVoice):
    def __init__(self,clock):
        self.clock=clock
        self.analysis=concurrent.futures.ThreadPoolExecutor(max_workers=1)
        numbers = self.analysis.submit(self.prepare_numbers) if PROFILE == 'vox' else None
        self.backend=CandidateVoice(ENGINE,PROJECT)
        if numbers is not None:
            self.backend.model.text_normalizer = numbers.result()
        self.rate=self.backend.rate
        self.chunks=self.audio_chunks

    @staticmethod
    def prepare_numbers():
        # This is the same normalizer used by Vox's first numeric sentence.
        # Load its CPU dictionaries alongside the speech weights.
        from voxcpm.utils.text_normalize import TextNormalizer
        return TextNormalizer()

    def audio_chunks(self,text,role,_index,*,speaker_prompt=None,**kwargs):
        if speaker_prompt:
            ref=Path(speaker_prompt)
            transcript=''
            key=hashlib.sha256(ref.read_bytes()).hexdigest()
        else:
            ref,transcript,key=clear_reference(role)
        yield self.backend.render(text,ref,transcript,key)

    def generate(self,*args,**kwargs):
        pcm,first=super().generate(*args,**kwargs)
        if not LiteIndexVoice.audible(pcm):
            raise SilentTake(f'{MODEL} 未生成可听人声')
        return pcm,first

    def render(self,*args,**kwargs):
        pcm,first,detail=super().render(*args,**kwargs)
        detail.update(engine=MODEL,emotion_alpha=None,emotion_conditioning='speaker_reference_only')
        return pcm,first,detail


def number(value):
    # Reuse the identical conversion for signed values, decimals and leading zeros.
    code='import sys;sys.path[:0]=sys.argv[2:];from worker import mandarin_number;print(mandarin_number(sys.argv[1]))'
    return subprocess.check_output(['/srv/ai/venvs/speech-tts28/bin/python','-c',code,value,
        str(Path(__file__).parent),str(PROJECT/'scripts/youtube_player')],text=True).strip()


def run():
    if os.environ.get('WSL_DISTRO_NAME')!='Ubuntu-AI':
        raise RuntimeError('Ubuntu-AI only')
    from lite_captions import split_directions
    from lite_cast import bind_caption_speaker,local_sample
    from cosy_reference import cosy_reference
    index_voice.split_directions=split_directions
    index_voice.bind=bind_caption_speaker
    index_voice.supported_sample=local_sample
    index_voice.fixed_source_reference=partial(cosy_reference,index_voice.fixed_source_reference)
    index_voice.performance_text=performance_text
    index_voice.scene_reference=clear_reference
    worker.mandarin_number=number
    render_parts=worker.render_parts
    def parts(*args):
        pcm,first,detail=render_parts(*args)
        detail['engine']=MODEL
        return pcm,first,detail
    worker.render_parts=parts
    torch.set_num_threads(4)
    opening = None
    prepare_timing = None
    translator_options = []
    if PROFILE == 'vox':
        from opening_priority import first_line, use_alignment_headroom
        opening = first_line
        prepare_timing = use_alignment_headroom
        translator_options.append('--first-voice-priority')
    boot=time.time()
    with open('/srv/ai/config/gpu.lock','a') as lock:
        while not (BASE/'stop').exists():
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time()-boot>180:
                    raise TimeoutError('显卡仍在使用中')
                time.sleep(.2)
        else:
            return
        free,total=torch.cuda.mem_get_info()
        if PROFILE=='cosy' and free<4.5*2**30:
            raise RuntimeError('显卡可用空间不足 4.5 GiB')
        torch.cuda.set_per_process_memory_fraction(min(1.,4.5*2**30/total))
        with (BASE/'translator.log').open('wb') as log, subprocess.Popen([
            '/srv/ai/venvs/speech-transformers5/bin/python','-u',str(Path(__file__).with_name('cpu_translate.py')),
            str(BASE),str(PROJECT),*translator_options],env=dict(os.environ,CUDA_VISIBLE_DEVICES=''),stdout=log,stderr=log) as translator:
            clock=WordClock('cpu',realtime=True)
            voice=None
            try:
                clock.start()
                voice=CandidateDialogue(clock)
                weights=time.time()
                if (BASE/'stop').exists():
                    return
                frames=voice.warm()
                if (BASE/'stop').exists():
                    return
                put(BASE/'ready.json',dict(engine=MODEL,mode=MODE,epoch_s=time.time(),boot_epoch_s=boot,
                    weights_epoch_s=weights,probe_frames=frames,device='cuda',word_clock='cpu',pid=os.getpid(),
                    allocator_cap_gib=4.5,peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20))
                def check():
                    if translator.poll() is not None:
                        raise RuntimeError('CPU 翻译进程已退出')
                for job,request in video_jobs(BASE,check):
                    worker.speak(job,request,voice,translator,BASE,opening,prepare_timing)
            finally:
                if translator.poll() is None:
                    translator.terminate()
                if voice:
                    voice.close()
                else:
                    clock.close()


if __name__=='__main__':
    try:
        run()
    except torch.cuda.OutOfMemoryError:
        put(BASE/'worker-error.json',dict(error=f'{MODEL} 运行时可用显存不足。',epoch_s=time.time()))
        raise
    except Exception as exc:
        put(BASE/'worker-error.json',dict(error=repr(exc),epoch_s=time.time()))
        raise
