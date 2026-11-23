"""Translate consecutive original YouTube caption units with their neighbors."""

import json
import os
from pathlib import Path
import re
import sys
import time

from caption_directions import split_directions
from dub_queue import ordered, video_jobs
from dialogue_translation import (BASE_MODEL, accept_timing_revision, dialogue_messages, edit_revision, model_for_switch,
                                  review_revision, shorter_reading, spoken_length, timing_revision, valid_line)
from word_links import predict_links


def write(path, payload):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def main():
    if os.environ.get('WSL_DISTRO_NAME') != 'Ubuntu-AI':
        raise RuntimeError('Ubuntu-AI only')
    base = Path(sys.argv[1])
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.set_num_threads(5)
    torch.backends.cuda.enable_cudnn_sdp(False)
    if torch.cuda.mem_get_info()[0] < 10 * 2**30:
        raise RuntimeError('Insufficient GPU memory for concurrent translation')
    model_name = model_for_switch(base)
    checkpoint = '/srv/ai/models/' + model_name
    tokenizer = AutoTokenizer.from_pretrained(checkpoint, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(checkpoint, local_files_only=True, dtype=torch.bfloat16,
                                                   attn_implementation='sdpa').eval().cuda()
    system = json.loads(Path(__file__).with_name('translation-prompt.json').read_text('utf-8'))

    template_options = {'enable_thinking': False} if model_name != BASE_MODEL else {}

    def generate(messages):
        inputs=tokenizer.apply_chat_template(messages,tokenize=True,add_generation_prompt=True,
                                             return_dict=True,return_tensors='pt',**template_options).to('cuda')
        with torch.inference_mode():
            tokens=model.generate(**inputs,max_new_tokens=180,do_sample=False,
                                  pad_token_id=tokenizer.eos_token_id)[0,inputs['input_ids'].shape[1]:]
        return tokenizer.decode(tokens,skip_special_tokens=True).strip(),len(tokens)

    def generate_line(messages):
        text, count = generate(messages)
        spoken, _ = split_directions(text)
        return spoken, count

    def translate(unit, viewing=False, scene=False, retry=False,scene_dir=None):
        glossary = '术语约定：binary search=二分查找，linear search=线性查找，array=数组，midpoint=中点，target=目标值。'
        if viewing:
            seconds = unit['end_s'] - unit['start_s']
            glossary = (f'这句话有约{seconds:.1f}秒的配音位置。按日常语速，尽量在约{max(4, round(seconds*4))}个汉字内讲清；'
                        '完整保留原意，保留数字、条件和否定，避免重复。')
        if scene and model_name == BASE_MODEL:
            seconds = unit['end_s'] - unit['start_s']
            glossary=(f'给真人对白配音，这段约{seconds:.1f}秒。用中国大陆日常聊天的表达，忠实保留原话的铺垫、转折、强调、问句和有意的重复。'
                      '按原文语序分出自然的短句，用逗号、问号等提示语气。不要写解说词，不总结、不添信息、不为凑时长加词。不要输出语气指令或音效。')
        user = (f'{glossary}\n【前文，仅供理解】\n{unit["before"]}\n【后文，仅供理解】\n{unit["after"]}'
                f'\n【唯一待译片段】\n{unit["source_text"]}\n【目标结束】只输出这段适合朗读的普通话。')
        messages = [system, {'role': 'user', 'content': user}]
        if scene and model_name != BASE_MODEL:
            messages = dialogue_messages(unit, retry)
        elif retry:
            messages=[{'role':'user','content':'请把下面这一句翻成口语中文，只写译文。英文软件名可以照写。\n'+unit['source_text']}]
        started = time.time()
        target,token_count=generate_line(messages)
        if not re.search(r'[\u4e00-\u9fff]', target) or '<think>' in target or token_count >= 180:
            source=unit['source_text'].strip()
            short={'okay':'好','ok':'好','yes':'是的','no':'不','yeah':'嗯','right':'对','sure':'当然','uh':'呃','um':'嗯'}
            plain=source.lower().strip('.,! ?')
            if plain in short:
                target=short[plain]+('？' if source.endswith('?') else '。')
            elif not retry:
                return translate(unit,viewing,scene,retry=True,scene_dir=scene_dir)
            elif (target.casefold().strip('.,! ') == source.casefold().strip('.,! ')
                    and re.fullmatch(r'[A-Z][\w-]*(?: [A-Z][\w-]*){0,2}[.!]?',source)):
                target=source
            else:
                raise ValueError('未能译出这句字幕')
        draft=target
        revision=None
        if viewing and scene and model_name!=BASE_MODEL and not retry:
            from speech_words import cached_voice_seconds
            seconds=cached_voice_seconds(Path(scene_dir),unit) if scene_dir else None
            revision=timing_revision(unit,draft,seconds)
        if revision:
            wanted,revision_messages=revision
            candidate,count=generate_line(revision_messages)
            for attempt in range(2):
                if count>=180:break
                if accept_timing_revision(draft,candidate,wanted):
                    verdict,_=generate(review_revision(unit,draft,candidate))
                    if verdict.strip('。.!！ ')=='可用':
                        target=candidate
                        break
                if attempt==0:
                    candidate,count=generate_line(edit_revision(unit,candidate,wanted))
        result = {'text': target, 'started_epoch_s': started, 'finished_epoch_s': time.time(), 'messages': messages}
        if revision:
            result['timing_draft']=draft
            if target!=draft and spoken_length(target)>max(20,wanted*.90) and spoken_length(target)>spoken_length(draft):
                goal=round(wanted*.87)
                (left,right),edit=shorter_reading(unit,target,goal)
                replacement,count=generate_line(edit)
                shorter=(replacement if (left,right)==(0,len(target)) else
                         target[:left]+replacement.strip('“”「」，。！？；,;!? ')+target[right:])
                for option in dict.fromkeys([shorter if replacement and count<180 else '',draft]):
                    if not (0<spoken_length(option)<spoken_length(target) and valid_line(target,option)):continue
                    approved,_=generate(review_revision(unit,target,option))
                    if approved.strip('。.!！ ')=='可用':
                        result['alternate_text']=option
                        break
        if scene and model_name != BASE_MODEL:
            result['word_links'] = predict_links(unit['source_text'],target,tokenizer,model,torch,template_options)
            result['links_finished_epoch_s'] = time.time()
        return result

    translate({'before':'','after':'','source_text':'We can begin now.','start_s':0,'end_s':2}, viewing=True)
    write(base / 'translator-ready.json', {'epoch_s': time.time(), 'model': checkpoint, 'pid': os.getpid(), 'torch': str(torch.__version__),
                                          'gpu_peak_gib': torch.cuda.max_memory_allocated() / 2**30})
    for job, request in video_jobs(base):
        output=job/'translations'
        output.mkdir(exist_ok=True)
        for index in ordered(job, request, 60, translating=True):
            if (base/'stop').exists() or (job/'stop').exists():
                break
            try:
                result=translate(request['units'][index], 'cache_dir' in request,bool(request.get('scene_dir')),scene_dir=request.get('scene_dir'))
            except ValueError as exc:
                write(job/'translation-error.json',dict(index=index,error=str(exc)))
                break
            write(output / f'{index:02}.json',result)


if __name__ == '__main__':
    main()
