"""Choose the translator before the switch is warmed and build one spoken-dialogue turn."""
import json
import re

BASE_MODEL = 'Qwen3-4B-Instruct-2507'
DIALOGUE_MODEL = 'Qwen3.5-9B'


def spoken_length(text):
    return len(re.findall(r'[\u3400-\u9fff]|[A-Za-z]+|[0-9]',text))


def timing_revision(unit,draft,voiced_seconds=None):
    """Adjust the wording to ordinary Mandarin cadence, leaving real pauses alone."""
    words=re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)*",unit['source_text'])
    seconds=voiced_seconds if voiced_seconds is not None else min(unit['end_s']-unit['start_s'],len(words)*.50)
    length=spoken_length(draft)
    if seconds<=0 or len(words)<10 or length<6:
        return None
    target=max(5,round(seconds*4.6))
    if length>max(target+5,seconds*6.0):
        instruction='用更简洁的日常中文说出英语原话。短应答要利落，删掉中文里可省的重复措辞，完整保留信息和语气。'
    elif seconds>=4 and length<seconds*4.05 and not unit.get('sentence_context'):
        instruction=('你是给播客写对白的中国大陆配音演员。把原意展开成两三口气，说话速度平稳。'
                     '英文里表达地点、身份、动作和比较的词，在中文里用完整的口语分句分别交代。避免总结成四字词。不要另加情节。')
    else:return None
    instruction+=' 只输出人物台词，不输出数字说明、标题或舞台提示。'
    return target,[{'role':'system','content':instruction},
                   {'role':'user','content':f"English: {unit['source_text']}\n人物开口时间约{seconds:.1f}秒，按每秒4.7个汉字写。目标长度约{round(seconds*4.7)}个汉字。请先理解整句意思，再用口语来讲。"}]


def accept_timing_revision(draft,candidate,target):
    length=spoken_length(candidate)
    return (abs(target-length)<abs(target-spoken_length(draft)) and length<=max(target+3,target*1.25)
            and valid_line(draft,candidate))


def valid_line(draft,candidate):
    return ('\n' not in candidate and not re.search(r'[`<>{}]|初译|译文[：:]|配音[：:]',candidate)
            and bool(re.search(r'[\u3400-\u9fff]',candidate))
            and set(re.findall(r'\d+',draft))==set(re.findall(r'\d+',candidate)))


def review_revision(unit,draft,candidate):
    return [{'role':'system','content':(
        '你负责校对访谈配音。判断备选译文能否直接替换初译。以英语原句为准：人称、时态、数量、否定、程度和话题都要准确；'
        '允许把原文说清楚和口语化，不能加出原文没有的感想、因果或具体事实。中文得像真人能自然说出口的表达。'
        '符合要求只答“可用”，否则只答“退回”。')},
        {'role':'user','content':f"前文仅供理解：{unit['before']}\n英文原句：{unit['source_text']}\n初译：{draft}\n备选译文：{candidate}"}]


def edit_revision(unit,candidate,target):
    return [{'role':'system','content':(
        '你是中文配音导演。修改给你的中文台词：照英语核对，改掉不通的比较、书面腔和直译，把夸大的程度和多余的感想删掉。'
        '原文的每一层内容和自然的小分句都要留下，人物怎么聊天就怎么说。只输出改好的中文台词。')},
        {'role':'user','content':f"英文：{unit['source_text']}\n待修的中文：{candidate}\n以平常语速说，大约{target}个汉字合适。"}]


def shorter_reading(unit,text,goal):
    clauses=list(re.finditer(r'[^，。！？；、,!?;：:“”「」]+',text))
    if len(clauses)>=2:
        clause=max(clauses,key=lambda part:spoken_length(part.group()))
        if spoken_length(clause.group())>=10:
            size=max(5,spoken_length(clause.group())-max(2,spoken_length(text)-goal))
            return clause.span(),[{'role':'system','content':(
                '你是中文配音演员。一整句台词中只允许精简指定的小分句。用常用的词，删繁复措辞，保留意思、语气和人称。'
                '只返回替换这小段的文字，不带引号、不加句末标点。')},
                {'role':'user','content':f"英文原话：{unit['source_text']}\n整句中文：{text}\n只改：{clause.group()}\n约{size}个字。"}]
    return (0,len(text)),[{'role':'system','content':(
        '给同一句配音留一版稍短的读法。只收紧几处措辞：删重叠的副词，换简短自然的动词，保留全部意思、转折和分句。'
        '不能把一整层意思压掉，也不要增添感想。只交付人物的中文台词。')},
        {'role':'user','content':f"原话：{unit['source_text']}\n当前中文：{text}\n改到约{goal}个字。"}]


def model_for_switch(base):
    switch = base / 'switch.json'
    if switch.is_file():
        config = json.loads(switch.read_text('utf8'))
        if config.get('scene') and config.get('engine') == 'index':
            return DIALOGUE_MODEL
    elif (base / 'input.json').is_file():
        request = json.loads((base / 'input.json').read_text('utf8'))
        if request.get('scene_dir') and request.get('engine') == 'index':
            return DIALOGUE_MODEL
    return BASE_MODEL


def dialogue_messages(unit, retry=False):
    # The next question can introduce a different predicate. Keep it out of an answer's context.
    before = unit['before']
    if re.search(r"""[?？]["'”’)]*\s*$""", before):
        system = (
            '你给访谈节目做中文配音。用户给你一条英语台词，只交付这条台词的普通话译文。'
            '按中文习惯重新组织语序，像当事人此刻开口接话，短促、感叹、调侃都留出分寸。'
            '忠实保留人名、谁对谁、数量、否定、可能性、问句和原话刻意的重复。遇到简短回答，承接上一个问题；省略的内容在中文里也可以省略。'
            '不要编动作、动机和额外的事实。原文若没说完，可以留口。专名有把握就用常见中文名，否则保留原文。'
            '\n这是之前说的话，仅供理解指代：\n' + before
        )
    else:
        system = (
            '把用户发的一句英语译成能直接说出口的中文。你是在给播客做配音：'
            '人物接话要像真人聊天，英语的名词短语也可以按中文习惯用动词来表达。保留谁做了什么、限定和商量的口气。'
            '说话人没明说的意思让观众自己体会。简短应答要接前一句，不得预先回答后面才问的问题。'
            '只要译文，不加括号或解释。'
        )
        # Unpunctuated automatic captions often run a suggestion and a statement together.
        source = unit['source_text']
        if len(source.split()) >= 20 and not re.search(r'[.!?,:;]', source):
            system = (
                '你是给真实访谈写普通话配音台词的译者。让中国大陆观众听得懂，一句就能顺着上句接下去。'
                '先辨清谁在跟谁说什么，再用常用的动词、中文语序和搭配说出来。英语名词串可用中文短句，感叹和口头禅不必字字对照。'
                '忠实保留人名、数字、否定、程度、商量或假设的语气。不要替人物揣测态度：原话可以两面理解，译文也留余地。'
                '遇到省略的回答，沿用刚才提问的意思，绝不要拿后来才出现的词替他回答。专名不确定就保留原文。'
                '用户只发需要翻译的一条台词。只给这条台词的中文，不复述背景、不补理由、不写舞台提示。'
            )
        system += (f'\n已说过（只用于理解当前这句）：{before}'
                   f'\n稍后才说（仅供辨认话题，不把其中的话提前说出来）：{unit["after"]}')
    if unit.get('sentence_context'):
        system += ('\n这是一句长台词中的一段。整句供你辨认指代、术语和上下句的关系。'
                   '只翻译用户给的这一段，自然地接上前半句或引出后半句。不要提前说后面的内容，也不要为凑时长扩写。'
                   '\n整句原话：' + unit['sentence_context'])
    if retry:
        system += '只返回一句普通话译文，不输出分析。'
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': unit['source_text']}]
