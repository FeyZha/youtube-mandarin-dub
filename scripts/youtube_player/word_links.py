"""Ask independently about each possible focus in the frozen translation."""
import re

from speech_words import tokens


def personal_pronoun(word,target):
    forms={'i':'我','me':'我','we':'我们|咱们','us':'我们|咱们','you':'你们|你|您',
           'he':'他','him':'他','she':'她','her':'她','they':'他们|她们','them':'他们|她们'}
    if word.casefold() not in forms:return None
    # In singular pronouns exclude the first character of a plural or reflexive.
    matches=list(re.finditer('(?:'+forms[word.casefold()]+')(?!们|自己)',target))
    return (matches[0].group(),matches[0].start()) if len(matches)==1 else ()


def alignment_prompts(source,translation):
    # Articles normally have no spoken Mandarin equivalent. Pronouns, contrastive
    # auxiliaries, negation and repeated words must remain eligible.
    for match in re.finditer(r"[a-z0-9]+(?:'[a-z0-9]+)*",source.replace('’',"'"),re.I):
        i=len(tokens(source[:match.start()]))
        word=match.group()
        if word.lower() in {'a','an','the'}:
            continue
        marked=source[:match.start()]+'【'+word+'】'+source[match.end():]
        context=(
            '你是双语编辑。用户给你英文原句和定稿的中文。英文【】只圈了一个词。'
            '若说话人特意重读这个英文词，中文应该重读原译文里的哪几个字才能表达同样的意思？'
            '按词义找，中文可以换序。只照抄一个连续、精确的中文片段；没有清晰对应就只写 ∅。'
            '别把相邻词的意思算进来，不能换词、不能解释。')
        yield i,word,[{'role':'system','content':context},
                      {'role':'user','content':'English: She put it on the 【left】.\n中文：左边那个是她放的。'},
                      {'role':'assistant','content':'左边'},
                      {'role':'user','content':f'English: {marked}\n中文：{translation}'}]


def predict_links(source,target,tokenizer,model,torch,template_options):
    probes=list(alignment_prompts(source,target))
    result=[]
    pending=[]
    for i,en,msg in probes:
        literal=list(re.finditer(r'(?<![a-z0-9])'+re.escape(en)+r'(?![a-z0-9])',target,re.I))
        if len(literal)==1 and re.search('[a-z]',en,re.I):
            hit=literal[0]
            result.append(dict(en=en,zh=hit.group(),word_start=i,word_end=i+1,char_start=hit.start()))
            continue
        exact=personal_pronoun(en,target)
        if exact is None:
            pending.append((i,en,msg))
        elif exact:
            zh,offset=exact
            result.append(dict(en=en,zh=zh,word_start=i,word_end=i+1,char_start=offset))
    probes=pending
    for start in range(0,len(probes),6):
        batch=probes[start:start+6]
        encoded=[tokenizer.apply_chat_template(msg,tokenize=True,add_generation_prompt=True,
                                                return_dict=True,**template_options)['input_ids'] for _,_,msg in batch]
        width=max(map(len,encoded))
        pad=tokenizer.pad_token_id if tokenizer.pad_token_id is not None else tokenizer.eos_token_id
        input_ids=torch.tensor([[pad]*(width-len(ids))+list(ids) for ids in encoded],device='cuda')
        mask=torch.tensor([[0]*(width-len(ids))+[1]*len(ids) for ids in encoded],device='cuda')
        with torch.inference_mode():
            seq=model.generate(input_ids=input_ids,attention_mask=mask,max_new_tokens=20,do_sample=False,pad_token_id=pad)
        for (i,en,_),out in zip(batch,seq[:,width:]):
            zh=tokenizer.decode(out,skip_special_tokens=True).strip().strip('“”「」"')
            if zh and len(zh)<=12 and target.count(zh)==1 and re.search(r'[\u3400-\u9fff]',zh):
                result.append(dict(en=en,zh=zh,word_start=i,word_end=i+1,char_start=target.index(zh)))
    return result
