"""Context-aware Mandarin dialogue translation on CPU."""
import os
import re
import sys
import time
from pathlib import Path


def number_literal(source):
    match = re.fullmatch(r'([+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)([.!?]?)', source.strip())
    if match:
        value, end = match.groups()
        return value.replace(',', ''), {'!':'！', '?':'？'}.get(end, '。')


def make_translation(unit, text, started, **detail):
    from word_links import personal_pronoun
    from speech_words import tokens
    source = unit['source_text']
    links = []
    if not detail:
        for match in re.finditer(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)*", source):
            en = match.group()
            same = list(re.finditer(r'(?<![A-Za-z0-9])'+re.escape(en)+r'(?![A-Za-z0-9])', text, re.I))
            hit = (same[0].group(), same[0].start()) if len(same)==1 else personal_pronoun(en,text)
            if hit:
                i = len(tokens(source[:match.start()]))
                links.append(dict(en=en, zh=hit[0], char_start=hit[1], word_start=i, word_end=i+1))
    return dict(text=text, started_epoch_s=started, finished_epoch_s=time.time(), word_links=links, **detail)


def accepted_text(unit, candidate):
    from lite_captions import split_directions
    from spoken_dialogue import usable
    from spoken_mandarin import spoken_text
    source=unit['source_text']
    text,_=split_directions(candidate)
    if (unit.get('speaker_change') and 0 < unit.get('end_s',0)-unit.get('start_s',0) <= .85
            and re.fullmatch(r'(?:yeah|yep|uh-huh|mhm|mm-hmm)[.!]?',source.strip(),re.I)
            and re.fullmatch(r'是的[。！!]?|是啊[。！!]?',text.strip())):
        text='对。' if unit.get('before','').rstrip().endswith('?') else '嗯。'
    text=spoken_text(unit,text)
    if usable(unit,text) and (re.search('[\u3400-\u9fff]',text) or
            (source==text and re.fullmatch(r'[A-Z][\w-]*(?: [A-Z][\w-]*){0,2}[.!]?',source))):
        return text


def translate_line(unit, generate, previous=()):
    from spoken_dialogue import conditional_existence, contextual_request, dialogue_request, named_software, parse_group, spoken_source
    source = unit['source_text']
    started = time.time()
    contextual=contextual_request(unit)
    context_first=named_software(unit) or conditional_existence(source) or (not previous and spoken_source(unit)==source)
    prompts=(contextual,dialogue_request([unit],previous)) if context_first else (
        dialogue_request([unit],previous),contextual)
    for instruction in prompts:
        raw, complete = generate(instruction)
        if not complete:
            continue
        rows = parse_group(raw,[unit])
        text=accepted_text(unit,(rows[0] or '') if rows is not None else raw.strip())
        if text:
            return make_translation(unit,text,started)
    literal = number_literal(source)
    if literal:
        value, punctuation = literal
        return make_translation(unit,value+punctuation,started,literal_number=value,punctuation=punctuation)
    return make_translation(unit,source,started,fallback='original',error='本句未得到可朗读的中文')


def previous_lines(job, request, index):
    from dub_queue import read
    history=[]
    for n in range(index-1,max(-1,index-3),-1):
        file=job/'translations'/f'{n:02}.json'
        if not file.is_file() and request.get('cache_dir'):
            file=Path(request['cache_dir'])/f'{n}.json'
        if not file.is_file():
            break
        record=read(file)
        if not record.get('text') or record.get('fallback'):
            break
        history.append(record['text'])
    return history[::-1]


def linked_units(units, i):
    """Join only a split sentence or an interrupted thought already present in this caption batch."""
    first=units[i]
    window=units[i:i+3]
    if len(window)==3:
        reply, continuation=window[1:]
        if (reply.get('speaker_change') and len(reply['source_text'].split())<=3
                and continuation.get('speaker_change') and
                re.match(r'(?i)^(that|which|because|so that|to)\b',continuation['source_text'])):
            return window
    if len(window)>=2 and re.search(r'\b(?:that|this) (?:number|figure|amount|price)\b',first['source_text'],re.I):
        if re.search(r'\bthat (?:much|rich|wealthy|expensive)\b',window[1]['source_text'],re.I):
            return window[:2]
    group=[first]
    for other in window[1:]:
        if not first.get('sentence_context') or other.get('sentence_context')!=first['sentence_context']:
            break
        group.append(other)
    return group


def stop_files(base,job,request):
    paths=(base/'stop',job/'stop')
    return paths+(job.parent/'stop',job.parent/'input.json') if request.get('preview') else paths


def translate_job(job, request, base, generate, clock=None, prepare_cpu=None):
    from concurrent.futures import ThreadPoolExecutor
    from dub_queue import ordered, put, read
    from spoken_dialogue import dialogue_request, parse_group
    output=job/'translations'
    output.mkdir(exist_ok=True)
    stops=stop_files(base,job,request)
    cancelled=lambda: any(p.exists() for p in stops)
    for i in ordered(job, request, 60, translating=True):
        if cancelled():return
        if (output/f'{i:02}.json').is_file():continue
        if prepare_cpu:
            prepare_cpu(i)
        group=linked_units(request['units'],i)
        folder=Path(request['scene_dir']) if request.get('scene_dir') else None
        parts=[]
        draft=None
        previous=previous_lines(job,request,i)
        if clock and folder:
            from lite_evidence import source_parts, unpunctuated_turn
            clock.ahead(folder,job,request,i,stops)
            if i==0 and len(group)==1 and unpunctuated_turn(group[0]):
                # Read the recording on a separate thread. Only the main thread runs the model.
                with ThreadPoolExecutor(max_workers=1) as pool:
                    evidence=pool.submit(source_parts,folder,group[0],stops)
                    if not evidence.done():
                        try:
                            draft=translate_line(group[0],generate,previous)
                        except ValueError:
                            pass
                    parts=evidence.result()
            else:
                parts=source_parts(folder,group[0],stops)
            if parts:
                group=group[:1]
        for pos in range(1,len(group)):
            if (output/f'{i+pos:02}.json').is_file() or (request.get('cache_dir') and
                    (Path(request['cache_dir'])/f'{i+pos}.json').is_file()):
                group=group[:pos]
                break
        started=time.time()
        rows=None
        if len(group)>1:
            raw,complete=generate(dialogue_request(group,previous))
            if complete:rows=parse_group(raw,group)
        for offset,unit in enumerate(group):
            if cancelled():return
            target = rows[offset] if rows else None
            if target:
                target=accepted_text(unit,target)
            if parts:
                rendered=[]
                for pos, part in enumerate(parts):
                    current=dict(unit,**part)
                    if pos:
                        current['before']=parts[pos-1]['source_text']
                    if pos+1 < len(parts):
                        current['after']=parts[pos+1]['source_text']
                    line=translate_line(current,generate,previous[-1:] if not pos else [rendered[-1]['text']])
                    if not line.get('fallback') and not re.search(r'[。！？!?…][”」]?$',line['text']):
                        question=bool(re.match(r'^(?:when|where|what|why|how) (?:do|did|can|would) you\b',
                                               part['source_text'],re.I))
                        line['text']+='？' if question else '。'
                    rendered.append(dict(part,**line))
                if all(not p.get('fallback') for p in rendered):
                    result=make_translation(unit,''.join(p['text'] for p in rendered),started,parts=rendered)
                else:
                    result=translate_line(unit,generate,previous[-2:])
            elif draft is not None:
                result=dict(draft,draft_finished_epoch_s=draft['finished_epoch_s'],finished_epoch_s=time.time())
            elif target:
                result=make_translation(unit,target,started)
            else:
                try:
                    result=translate_line(unit,generate,previous[-2:])
                except ValueError as exc:
                    result=make_translation(unit,unit['source_text'],started,fallback='original',error=str(exc))
            if cancelled():return
            if request.get('preview'):
                current=read(job/'input.json')['units']
                if current[i+offset:i+offset+1] != [unit]:break
            put(output/f'{i+offset:02}.json',result)
            if result.get('fallback'):
                previous=[]
            else:
                previous.append(result['text'])


def main(base, project):
    sys.path.insert(0, str(project / 'scripts/youtube_player'))
    from dub_queue import put, video_jobs
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, StoppingCriteria, StoppingCriteriaList

    opening_priority = '--first-voice-priority' in sys.argv[3:]
    # Leave half of the logical CPUs to audio separation, decoding and playback.
    threads = min(8, max(1, len(os.sched_getaffinity(0)) // 2)) if opening_priority else 4
    torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    assert os.getenv('WSL_DISTRO_NAME') == 'Ubuntu-AI' and not torch.cuda.is_available()
    checkpoint = '/srv/ai/models/Hy-MT2-1.8B'
    tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(checkpoint, local_files_only=True,
                                                dtype=torch.bfloat16, attn_implementation='sdpa').eval()

    class Cancelled(StoppingCriteria):
        paths = (base/'stop',)
        next_check = 0.
        opening_owner = None
        first_speech = None
        second_translation = None
        playback_owner = None
        cue_index = 0
        cue_start = 0.
        def __call__(self,*args,**kwargs):
            now=time.monotonic()
            if now>=self.next_check:
                self.next_check=now+.2
                if any(p.exists() for p in self.paths):
                    raise InterruptedError('当前视频已切换')
                if self.playback_owner and self.cue_index >= 3:
                    while give_source_cpu(self.playback_owner,self.cue_start,self.cue_index):
                        if any(p.exists() for p in self.paths):
                            raise InterruptedError('当前视频已切换')
                        time.sleep(.08)
                    elapsed=time.monotonic()-now
                    if elapsed>=.12:
                        print(f'Playback priority: yielded {elapsed:.2f}s on translation {self.cue_index+1}',flush=True)
                if self.opening_owner:
                    if self.first_speech.is_file():
                        self.opening_owner = None
                    elif self.second_translation.is_file():
                        yield_to_first_line(self.opening_owner, self.paths)
            return False
    cancel=Cancelled()
    if opening_priority:
        from opening_priority import give_source_cpu, yield_to_first_line
    criteria=StoppingCriteriaList([cancel])

    def generate(instruction):
        ids = tokenizer.apply_chat_template([{'role':'user','content':instruction}], tokenize=True,
                    add_generation_prompt=True, return_tensors='pt', return_dict=True)
        with torch.inference_mode():
            seq = model.generate(**ids, max_new_tokens=256, do_sample=False, temperature=None, top_p=None,
                                 top_k=None, pad_token_id=tokenizer.eos_token_id, stopping_criteria=criteria)
        generated = seq[0, ids['input_ids'].shape[1]:]
        return tokenizer.decode(generated, skip_special_tokens=True), len(generated) < 256

    probe = translate_line(dict(source_text='We can begin now.'), generate)
    if probe.get('fallback'):
        raise RuntimeError('CPU 翻译预热未产生中文')
    put(base / 'translator-ready.json', dict(epoch_s=time.time(), model=checkpoint, pid=os.getpid(),
        device=str(next(model.parameters()).device), dtype=str(next(model.parameters()).dtype),
        threads=torch.get_num_threads(), cuda_visible=torch.cuda.is_available()))
    from lite_words import WordClock
    clock=WordClock(realtime=True)
    def prepare_cpu(index):
        cancel.cue_index=index
        cancel.cue_start=request['units'][index]['start_s']
        # The opening source blocks share the CPU with the first translations.
        opening = index < 3 or (cancel.opening_owner is not None and not cancel.first_speech.is_file())
        count = min(4, threads) if opening else threads
        if torch.get_num_threads() != count:
            torch.set_num_threads(count)
    try:
        clock.start()
        for job, request in video_jobs(base):
            cancel.paths=stop_files(base,job,request)
            if opening_priority:
                cancel.opening_owner = job.parent if request.get('preview') else job
                cancel.playback_owner = cancel.opening_owner
                cancel.first_speech = Path(request['cache_dir'])/'0.json'
                cancel.second_translation = job/'translations/01.json'
            try:
                translate_job(job,request,base,generate,clock,prepare_cpu if opening_priority else None)
            except InterruptedError:
                if not any(p.exists() for p in cancel.paths):
                    raise
    finally:
        clock.close()


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]))
