"""Warm translation and speech together, then follow the active YouTube video."""
import fcntl
import os
import subprocess
import sys
import time
import wave
from pathlib import Path
from dub_queue import candidates, ordered, publish, put, read, video_jobs
from dialogue_translation import BASE_MODEL, model_for_switch
from early_start import prefetch_weights
from narrator import check_reference, scene_reference, REFERENCE_HASH
from scene_voice import profile


def run(base,engine='index'):
    if engine != 'index':
        raise ValueError('This release uses IndexTTS-2.5')
    if os.environ.get('WSL_DISTRO_NAME')!='Ubuntu-AI':
        raise RuntimeError('Ubuntu-AI only')
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',
                      HF_HOME='/srv/ai/cache/huggingface',TORCH_HOME='/srv/ai/cache/torch',
                      TORCHINDUCTOR_CACHE_DIR='/srv/ai/cache/torchinductor/breeze-acceleration-20261118',
                      TRITON_CACHE_DIR='/srv/ai/cache/triton/breeze-acceleration-20261118')
    check_reference()
    stop=base/'stop'
    translator = model_for_switch(base)
    minimum_free_mib = (20 if translator == BASE_MODEL else 25)*1024
    with open('/srv/ai/config/gpu.lock','a') as lock:
        queued=time.monotonic()
        while not stop.exists():
            if time.monotonic()-queued>180:
                raise TimeoutError('等待空闲显卡超时')
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                time.sleep(.4)
                continue
            free_mib=subprocess.check_output(['/usr/lib/wsl/lib/nvidia-smi','--id=0',
                '--query-gpu=memory.free','--format=csv,noheader,nounits'],text=True,timeout=5)
            if int(free_mib.strip())>=minimum_free_mib:
                break
            fcntl.flock(lock,fcntl.LOCK_UN)
            time.sleep(.5)
        if stop.exists():
            return
        boot=time.time()
        # The small translator and the native TTS runtime fit under the same GPU lease.
        with (base/'translator.log').open('w',encoding='utf-8') as log:
            child=subprocess.Popen(['/srv/ai/venvs/speech-transformers5/bin/python','-u',
                str(Path(__file__).with_name('translate.py')),str(base)],stdout=log,stderr=subprocess.STDOUT)
            index_voice=None
            clock=None
            try:
                if engine=='index':
                    from speech_words import WordClock
                    clock=WordClock('cuda' if int(free_mib.strip())>=28*1024 else 'cpu')
                    clock.start()
                preparation={'lease_acquired':boot,'translation_launch':time.time(),'weights':{}}
                for checkpoint in ('IndexTTS-2.5',translator):
                    began=time.time()
                    size=prefetch_weights(Path('/srv/ai/models')/checkpoint)
                    preparation['weights'][checkpoint]=dict(prefetch_started=began,requested_bytes=size)
                preparation['tts_import']=time.time()
                put(base/'model-start.json',preparation)
                import numpy as np
                import torch
                torch.set_num_threads(6)
                torch.set_num_interop_threads(2)
                torch.backends.cuda.enable_cudnn_sdp(False)
                if stop.exists():
                    return
                if engine=='index':
                    from index_voice import IndexVoice
                    index_voice=IndexVoice(clock=clock)
                    weights_ready=time.time()
                    if stop.exists():return
                    probe_frames=index_voice.warm()
                    put(base/'ready.json',dict(epoch_s=time.time(),weights_epoch_s=weights_ready,boot_epoch_s=boot,
                        engine='IndexTTS-2.5',mode='bf16-singlebeam',word_clock=clock.device,pid=os.getpid(),probe_frames=probe_frames,
                        peak_allocated_mib=round(torch.cuda.max_memory_allocated()/2**20)))
                def check_translator():
                    if child.poll() is not None and (base/'switch.json').exists():
                        raise RuntimeError('翻译进程已退出')
                for job,request in video_jobs(base,check_translator):
                    speech=job/'speech'
                    speech.mkdir(exist_ok=True)
                    job_stop=job/'stop'
                    stops=(job_stop,stop)
                    if request.get('preview'):stops+=(job.parent/'input.json',)
                    for i in ordered(job,request,30):
                        unit=request['units'][i]
                        if clock and request.get('scene_dir'):
                            clock.prefetch(Path(request['scene_dir']),unit,stops)
                        trans=job/'translations'/f'{i:02}.json'
                        while not trans.exists() and not job_stop.exists():
                            if (job/'translation-error.json').exists():break
                            if i not in candidates(request['units'],read(job/'cursor.json')['position'],30):
                                break
                            if child.poll() is not None:
                                raise RuntimeError('翻译进程已退出')
                            time.sleep(.05)
                        if job_stop.exists() or (job/'translation-error.json').exists():
                            break
                        if not trans.exists():
                            continue
                        translation=read(trans)
                        target=translation['text']
                        shape=None
                        if request.get('scene_dir'):
                            scene_dir=Path(request['scene_dir'])
                            while not job_stop.exists() and not stop.exists():
                                shape=profile(scene_dir,unit,cast=index_voice is None)
                                if shape:break
                                if request.get('preview') and (job.parent/'input.json').exists():break
                                cursor=(job.parent if request.get('preview') else job)/'cursor.json'
                                if i not in candidates(request['units'],read(cursor)['position'],30):break
                                time.sleep(.1)
                            if not shape:continue
                        started=time.time()
                        work=speech/(f'{i}.scene.wav' if shape else f'{i}.tmp.wav')
                        try:
                            detail={}
                            if index_voice:
                                if not shape:raise ValueError('Index 配音需要原声')
                                following=i+1
                                next_unit=None
                                if following<len(request['units']) and not (Path(request['cache_dir'])/f'{following}.wav').exists():
                                    next_unit=request['units'][following]
                                pcm,first,detail=index_voice.render(target,scene_dir,shape,unit,work,
                                    translation.get('word_links') or (),translation.get('alternate_text'),next_unit,stops)
                                target=detail['spoken_text']
                                removed=0
                            with wave.open(str(work),'wb') as wav:
                                wav.setparams((1,2,24000,0,'NONE','not compressed'))
                                wav.writeframes(pcm.tobytes())
                            if job_stop.exists() or stop.exists():break
                            frames=len(pcm)
                            publish(Path(request['cache_dir']),i,work,target,frames,play_start=detail.get('play_start'),turn=detail.get('turn'))
                            voice=detail.get('scene',shape)
                            put(speech/f'{i:02}.json',dict(started_epoch_s=started,first_epoch_s=first,
                                finished_epoch_s=time.time(),frames=frames,duration_s=frames/24000,
                                quiet_removed_s=removed/24000,
                                voice_sha256=detail.get('speaker_reference_sha256') or (scene_reference(voice['voice'])[2] if voice else REFERENCE_HASH),**detail))
                        except InterruptedError:
                            if not (job_stop.exists() or stop.exists()):raise
                            break
                        finally:
                            work.unlink(missing_ok=True)
                    if not job_stop.exists() and not (job/'translation-error.json').exists():
                        put(job/'generation-complete.json',dict(epoch_s=time.time(),units=len(request['units'])))
            finally:
                if index_voice:index_voice.close()
                elif clock:clock.close()
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=15)


if __name__=='__main__':
    base=Path(sys.argv[1])
    try:
        run(base,sys.argv[2] if len(sys.argv)>2 else 'index')
    except BaseException as exc:
        put(base/'worker-error.json',dict(error=repr(exc),epoch_s=time.time()))
        raise
