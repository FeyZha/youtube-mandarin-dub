"""Experimental switch. CPU handles translation and alignment, Index synthesizes on CUDA."""
import importlib.util
from contextlib import nullcontext
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

if __name__ == '__main__':
    BASE, PROJECT = map(Path, sys.argv[1:3])
    sys.path.insert(0, str(PROJECT / 'scripts/youtube_player'))
from dub_queue import candidates, ordered, publish, put, read, video_jobs
from scene_voice import profile


def original_line(folder, unit, work):
    """Use only this line's separated voice, since the player mixes the background."""
    import numpy as np
    from scipy.signal import resample_poly
    from index_voice import source_prompt
    source_prompt(folder, unit, work)
    with wave.open(str(work), 'rb') as recording:
        # Very short TTS reference prompts include padding for the encoder.
        frames = round((unit['end_s'] - unit['start_s']) * recording.getframerate())
        original = np.frombuffer(recording.readframes(frames), dtype='<i2').astype('float32')
    samples = resample_poly(original, 80, 147)  # 44.1 kHz source to 24 kHz player audio
    return np.rint(samples).clip(-32768, 32767).astype('<i2')


def mandarin_number(value):
    from cn2an import an2cn
    unsigned = value.lstrip('+-')
    integer, _, decimal = unsigned.partition('.')
    direct = len(integer) > 16 or len(decimal) > 16 or (len(integer) > 1 and integer.startswith('0'))
    sign = {'-':'负', '+':'正'}.get(value[0], '')
    return sign + an2cn(unsigned, 'direct' if direct else 'low')


def speaker_window(clock, folder, unit, shape):
    if not unit.get('speaker_label') or len(unit['source_text'].split()) > 3:
        return unit, shape
    if clock.timing(folder, unit) is not None:
        return unit, shape
    from lite_words import repair_named_window
    gap = repair_named_window(folder, unit)
    if gap:
        inferred = dict(unit, start_s=gap[0], end_s=gap[1], timing_source='speaker_gap')
        actual_shape = profile(folder, inferred, cast=False)
        if actual_shape is not None:
            return inferred, actual_shape
    return unit, shape


def render_parts(voice, folder, unit, parts, work, stops):
    import numpy as np
    chunks, details = [], []
    for i, part in enumerate(parts):
        current=dict(unit, source_text=part['source_text'], start_s=part['start_s'], end_s=part['end_s'])
        if i and parts[i-1].get('boundary')=='speaker_change':
            current['speaker_onset']=part['start_s']
        if part.get('boundary')=='speaker_change':
            current['speaker_offset']=part['end_s']
        shape=profile(folder,current,cast=False)
        if shape is None:
            raise ValueError('分句原声尚未就绪')
        samples, first, detail=voice.render(part['text'],folder,shape,current,
            work.with_name(f'{work.stem}-part{i}.wav'),part['word_links'],stops=stops)
        if not chunks:
            start=detail['play_start']
            first_chunk=first
            frames=0
        offset=max(frames,round((detail['play_start']-start)*24000))
        if offset>frames:
            chunks.append(np.zeros(offset-frames,dtype='<i2'))
        chunks.append(samples)
        frames=offset+len(samples)
        details.append(dict(detail,source_text=part['source_text'],boundary=part.get('boundary'),
                            output_offset_s=offset/24000))
    return np.concatenate(chunks), first_chunk, dict(engine='IndexTTS-2.5', play_start=start,
        play_end=details[-1]['play_end'],spoken_text=''.join(d['spoken_text'] for d in details),
        turn=None,parts=details,matched_words=all(d['matched_words'] for d in details),
        scene=dict(person=None,voice=None),speaker_reference='per-part',
        tts_window=[details[0]['tts_window'][0],details[-1]['tts_window'][1]])


def render_line(voice, folder, unit, shape, result, work, following, stops):
    from lite_delivery import SilentTake
    if result.get('fallback') == 'original':
        failure = dict(translation_error=result['error'])
    else:
        try:
            if result.get('parts'):
                return render_parts(voice,folder,unit,result['parts'],work,stops)
            text = result['text']
            if 'literal_number' in result:
                text = mandarin_number(result['literal_number']) + result['punctuation']
            spoken_unit, shape = speaker_window(voice.clock, folder, unit, shape)
            pcm, first, detail = voice.render(text, folder, shape, spoken_unit, work,
                result['word_links'], next_unit=following, stops=stops)
            if spoken_unit is not unit:
                detail.update(timing_source='speaker_gap', caption_span=[unit['start_s'], unit['end_s']])
            return pcm, first, detail
        except SilentTake as exc:
            failure = dict(synthesis_error=str(exc))
    pcm = original_line(folder, unit, work)
    return pcm, time.time(), dict(spoken_text=unit['source_text'], play_start=unit['start_s'],
                                  turn=None, fallback='original', **failure)


def speak(job, request, voice, translator, base, first_line_priority=None, prepare_timing=None):
    import torch
    speech = job / 'speech'
    speech.mkdir(exist_ok=True)
    cache = Path(request['cache_dir'])
    folder = Path(request['scene_dir'])
    preview = request.get('preview')
    cursor = (job.parent if preview else job) / 'cursor.json'
    stops = (job / 'stop', base / 'stop')
    if preview:
        stops += (job.parent / 'input.json', job.parent / 'stop')
    for i in ordered(job, request, 30):
        # ordered refreshes the manifest before yielding an appended preview line.
        units = request['units']
        unit = units[i]
        voice.clock.prefetch(folder, unit, stops)
        translation = job / 'translations' / f'{i:02}.json'
        shape = None
        while not any(p.exists() for p in stops):
            if not translation.is_file() and translator.poll() is not None:
                raise RuntimeError('CPU 翻译进程已退出')
            if i not in candidates(units, read(cursor)['position'], 30):
                break
            shape = profile(folder, unit, cast=False) if translation.is_file() else None
            if shape:
                break
            time.sleep(.05)
        else:
            return
        if not translation.is_file() or not shape:
            continue
        result = read(translation)
        if prepare_timing and i >= 3 and not (result.get('parts') or result.get('fallback')):
            prepare_timing(voice.clock, folder, unit, cursor, stops)
            if any(p.exists() for p in stops):
                return
            if i not in candidates(units, read(cursor)['position'], 30):
                continue
        work = speech / f'{i}.scene.wav'
        following = units[i+1] if i+1 < len(units) and not (cache / f'{i+1}.wav').exists() else None
        started = time.time()
        try:
            priority = first_line_priority(job, request) if i == 0 and first_line_priority else nullcontext()
            with priority:
                pcm, first, detail = render_line(voice, folder, unit, shape, result, work, following, stops)
            if any(p.exists() for p in stops):
                return
            with wave.open(str(work), 'wb') as out:
                out.setparams((1,2,24000,0,'NONE','not compressed'))
                out.writeframes(pcm.tobytes())
            publish(cache, i, work, detail['spoken_text'], len(pcm),
                    play_start=detail['play_start'], turn=detail['turn'])
            put(speech / f'{i:02}.json', dict(started_epoch_s=started, first_epoch_s=first,
                finished_epoch_s=time.time(), duration_s=len(pcm)/24000, frames=len(pcm), quiet_removed_s=0,
                peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20,
                peak_reserved_mib=torch.cuda.max_memory_reserved()/2**20, **detail))
        finally:
            work.unlink(missing_ok=True)


def run():
    import fcntl
    if os.getenv('WSL_DISTRO_NAME') != 'Ubuntu-AI':
        raise RuntimeError('Ubuntu-AI only')
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
                      HF_HOME='/srv/ai/cache/huggingface', TORCH_HOME='/srv/ai/cache/torch')
    from narrator import check_reference
    check_reference()
    with open('/srv/ai/config/gpu.lock', 'a') as lock:
        deadline = time.monotonic()+180
        while not (BASE / 'stop').exists():
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError('显卡仍在使用中')
                time.sleep(.25)
        else:
            return
        boot = time.time()
        with (BASE / 'translator.log').open('wb') as log, subprocess.Popen([
                '/srv/ai/venvs/speech-transformers5/bin/python', '-u', str(Path(__file__).with_name('cpu_translate.py')),
                str(BASE), str(PROJECT)], env=dict(os.environ, CUDA_VISIBLE_DEVICES=''), stdout=log, stderr=log) as translator:
            clock = voice = None
            try:
                import torch
                torch.set_num_threads(6)
                torch.set_num_interop_threads(2)
                torch.backends.cuda.enable_cudnn_sdp(False)
                free, total = torch.cuda.mem_get_info()
                if free < 4.5*2**30:
                    raise RuntimeError('显卡可用空间不足 4.5 GiB')
                # Limit the PyTorch allocator even when measuring on a 32 GiB card.
                torch.cuda.set_per_process_memory_fraction(min(1., 4.5*2**30 / total))
                from lite_words import WordClock
                from lite_captions import split_directions
                from functools import partial
                from lite_cast import acoustic_reference, bind_caption_speaker, local_sample
                import index_voice
                index_voice.split_directions = split_directions
                index_voice.bind = bind_caption_speaker
                index_voice.supported_sample = local_sample
                index_voice.fixed_source_reference = partial(acoustic_reference,index_voice.fixed_source_reference)
                from lite_delivery import LiteIndexVoice, clear_reference, performance_text
                index_voice.performance_text = performance_text
                index_voice.scene_reference = clear_reference
                sys.path.insert(0, '/srv/ai/services/indextts25')
                name = 'indextts.infer_v2_5'
                spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('infer_v2_5.py'))
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
                clock = WordClock('cpu', realtime=True)
                clock.start()
                voice = LiteIndexVoice(clock=clock)
                voice.model.low_vram = True
                weights = time.time()
                if (BASE / 'stop').exists():
                    return
                frames = voice.warm()
                put(BASE / 'ready.json', dict(pid=os.getpid(), engine='IndexTTS-2.5', mode='bf16-singlebeam',
                    epoch_s=time.time(), boot_epoch_s=boot, weights_epoch_s=weights, probe_frames=frames,
                    device=str(next(voice.model.gpt.parameters()).device), word_clock=clock.device,
                    reference_device=str(next(voice.model.semantic_model.parameters()).device),
                    allocator_cap_gib=4.5, peak_allocated_mib=torch.cuda.max_memory_allocated()/2**20))
                def check():
                    if translator.poll() is not None:
                        raise RuntimeError('CPU 翻译进程已退出')
                for job, request in video_jobs(BASE, check):
                    speak(job, request, voice, translator, BASE)
            finally:
                if translator.poll() is None:
                    translator.terminate()
                if voice:
                    voice.close()
                elif clock:
                    clock.close()


if __name__ == '__main__':
    try:
        run()
    except Exception as exc:
        put(BASE / 'worker-error.json', dict(error=repr(exc), epoch_s=time.time()))
        raise
