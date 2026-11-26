"""Read a short translation block without letting neighbouring cues exchange lines or facts."""
import re
from decimal import Decimal


ROW = re.compile(r'^\s*(\d+)(?:[.．、)]\s*|\s+)(.+?)\s*$')
ZH_DIGITS = '零一二三四五六七八九'
ZH_SCALE = {'十':10, '百':100, '千':1000, '万':10000, '亿':100000000}
ZH_NUMBER = re.compile(r'[0-9零〇一二两三四五六七八九十百千万亿]+(?:[.点][0-9零〇一二两三四五六七八九]+)?(?:多?[万亿千百])?')
SCALES = {'hundred':100,'thousand':1000,'million':10**6,'billion':10**9}
EN_AMOUNT = re.compile(r'(?<![\w.])(?P<value>\d+(?:,\d{3})*(?:\.\d+)?)(?![\w])(?:\s+(?P<scale>hundred|thousand|million|billion)\b)?',re.I)
NAMED_AMOUNT = re.compile(r'\b(a|one|two|three|four|five|six|seven|eight|nine|ten) (hundred|thousand|million|billion)\b',re.I)


def chinese_value(expression):
    expression = expression.replace('多','').replace('两','二').replace('〇','零')
    for unit in '亿万千百十':
        if unit in expression:
            left, right = expression.split(unit, 1)
            return (chinese_value(left) if left else 1) * ZH_SCALE[unit] + (chinese_value(right) if right else 0)
    digits = expression.replace('点','.')
    digits = digits.translate(str.maketrans(ZH_DIGITS, '0123456789'))
    return Decimal(digits)


def amounts_preserved(source, text):
    expected = {Decimal(m['value'].replace(',', '')) * SCALES.get((m['scale'] or '').lower(), 1)
                for m in EN_AMOUNT.finditer(source)}
    names = ['one','two','three','four','five','six','seven','eight','nine','ten']
    for match in NAMED_AMOUNT.finditer(source.lower()):
        # A component of "one hundred and ten" or "half a million" has a different value.
        if (re.search(r'\b(?:half|quarter|hundred|thousand|million|billion)\s+(?:and\s+|of\s+)?$',source[:match.start()],re.I)
                or re.match(r'\s+(?:and\s+)?(?:\d|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|\w+ty)\b',
                            source[match.end():],re.I)):
            continue
        name,scale=match.groups()
        expected.add((1 if name=='a' else names.index(name)+1)*SCALES[scale])
    if not expected:
        return True
    numbers = {chinese_value(m.group()) for m in ZH_NUMBER.finditer(text.replace(',', ''))}
    return expected <= numbers


def named_software(unit):
    before=unit.get('before','')
    if re.search(r'\b(?:mac|pc|software|program|app|computer|windows|linux)\b',before,re.I):
        names=re.findall(r'\b(?:called|named) ["“\']?([A-Z][\w+-]*(?: [A-Z][\w+-]*){0,3})',before)
        for name in names:
            if re.search(r'\b(?:use|run|launch|open|install|download|update) '+re.escape(name)+r'\b',unit['source_text']):
                return name


def conditional_existence(source):
    return re.search(r'\bif (?:it|they|one) exists? at all\b',source,re.I)


def contextual_request(unit):
    context='\n'.join(filter(None,(unit.get('before'),unit.get('sentence_context'),unit.get('after'))))
    return (f'【背景信息】\n{context}\n\n请结合背景信息将以下文本翻译为简体中文。'
            f'注意翻译的风格要严格符合【中国大陆播客中的人物对白，自然、简短、口语化】。\n\n【待翻译文本】\n{spoken_source(unit)}')


def usable(unit, text):
    source = unit['source_text']
    label = unit.get('speaker_label')
    if not text or '\n' in text or re.search(r'^\d{1,2}[.、)]\s*(?=[^\d\s])|[<>{}`\[\]]|^(?:译文|中文|配音|主持人|嘉宾|旁白)\s*[：:]', text):
        return False
    if label and re.match(r'^'+re.escape(label)+r'\s*[：:]',text,re.I):
        return False
    name=named_software(unit)
    if name and name.lower() not in text.lower():
        return False
    if conditional_existence(source):
        conditional=re.search(r'如果|假如|假设|倘若|只要|要是|若|要真有|真要有|万一',text)
        if not conditional or re.search(r'(?:一定|肯定|必然|必定)(?:是)?(?:存在|有)',text[:conditional.start()]):
            return False
    if not amounts_preserved(source,text):
        return False
    if re.fullmatch(r'\s*[+\-]?[\d,]+(?:\.\d+)?[.!?]?\s*',source):
        # A short numeric answer can take a classifier, but must not repeat the question.
        if not re.fullmatch(r'[正负+\-]?[零〇一二两三四五六七八九十百千万亿点\d,\.]+'
                            r'(?:个(?:人|词|字)?|人|词|字|年|岁|天|次|项|例|美元|元|块|%|％)?[。！？，!?]?',text.strip()):
            return False
    if ('$' in source or re.search(r'\b(?:US dollars?|USD)\b',source,re.I)) and not re.search(r'美元|美金|美刀|USD|\$', text, re.I):
        return False
    uncertain = re.search(r'\b(?:may|might|could)\s+(?:go|get|be|reach|exceed|rise|fall|cost|happen|change)\b',source)
    if uncertain and not re.search(r'可能|也许|或许|没准|说不定|兴许|有望|有机会|有的|可以|能|会',text):
        return False
    if re.search(r'\b(?:over|more than)\s*\$?\d',source,re.I) and not re.search(r'超|突破|不止|不只|多[千百万元亿]|以上|逾|出头|有余',text):
        return False
    return True


def parse_group(raw, units):
    """Reject missing/extra/reordered rows as a block; only retranslate faulty text in good rows."""
    rows = [s.strip() for s in raw.strip().splitlines() if s.strip()]
    if len(rows) != len(units):
        return None
    translated = []
    for n,(line,unit) in enumerate(zip(rows,units),1):
        match = ROW.fullmatch(line)
        if not match or int(match[1]) != n:
            return None
        text = match[2].strip()
        translated.append(text if usable(unit,text) else None)
    return translated


MESSAGE = re.compile(r'\b(?P<idea>this|that) (?P<tense>is|was) (?:a|an) (?P<degree>(?:incredibly|really|very|extremely) )?'
                     r'(?P<adj>toxic|harmful|misleading) (?:message|signal) to send to '
                     r'(?P<audience>young people|people|children|kids|everyone|students|viewers)(?=[.,;!?]|$)',re.I)
DIGITAL = re.compile(r'\b(?:email|e-mail|text message|inbox|attachment|link|SMS|spam|phone|app)\b',re.I)
ACK = r'(?:yeah|yes|yep|right|uh-huh|mhm|mm-hmm|okay)'
THAT_COMPLEMENT = re.compile(r'^That\s+(?:we|you|I|they|she|he|it|this|our|my|your|their)\s+',re.I)
PAY = re.compile(r'\b(?:salary|salaries|earn(?:s|ed|ing)?|paycheck|income)\b|'
                 r'\bmak(?:e|es|ing)\s+(?:(?:over|under|around|about|up to|more than)\s+)?(?:[$£€]|\d+[\d,.]*\s+(?:dollars|euros|pounds))',re.I)


def figurative_message(source):
    match=MESSAGE.search(source)
    if match:
        prefix=source[:match.start()].strip()
        if (not prefix or re.fullmatch(r'(?:and|but|so)',prefix,re.I)
                or re.search(r'\b(?:think|believe|feel|suspect|know)\s*$',prefix,re.I)):
            return match


def spoken_source(unit):
    """Disambiguate recurrent spoken constructions before translating; keep the original cue for checks."""
    source=unit['source_text']
    before=unit.get('before','')
    after=unit.get('after','')
    thought=re.fullmatch(r'(when (?:do|did) you) (?:start to |begin to )?think to yourself\s*[,：:]?\s*'
                         r'(wait (?:a minute|a second)|maybe|what if)\b\s*[,，]?\s*(.+?)[?.!]*',source,re.I)
    if thought and len(re.findall(r"\bI (?:could|can|should|would|needed|wanted|was|had|started|thought|felt)\b",
                                  thought[3],re.I)) <= 1:
        lead=thought[2]+(',' if thought[2].lower().startswith('wait') else '')
        source=f'{thought[1]} first think, "{lead} {thought[3]}"?'
    source=re.sub(r'\bI (?:just was|was just) talking about (this|that) with (a friend|my friend) recently\s+(?=it (?:felt|was)\b)',
                  r'I recently talked to \2 about \1. ',source,flags=re.I)
    source=re.sub(r'\bit felt like coming out saying (I wanted to\b)',
                  r'it felt like revealing a secret to say \1',source,flags=re.I)
    source=re.sub(r"\bI(?:['’]m| am) based in\b", "I'm usually in", source,flags=re.I)
    condition=re.fullmatch(r'(.+?)\bcan only (.+?) if (.+?)[.!]?',source,re.I)
    if condition:
        action=re.sub(r'^leverage the power of eliminating\b','eliminate',condition[2],flags=re.I)
        subject=condition[1].strip()
        if subject.lower() in ('we','they','he','she','you','it'):
            subject=subject.lower()
        source=f'Only if {condition[3]} can {subject} {action}.'
    source=re.sub(r"If the value you(?:['’]re| are) looking for is in that element of the array,",
                  'If that array element equals the value you are looking for,',source,flags=re.I)
    match=figurative_message(source)
    following=re.sub(r'^'+ACK+r'[.!?]\s*','',after,flags=re.I)
    if match and THAT_COMPLEMENT.match(following) and not DIGITAL.search(before+' '+source):
        past=match['tense'].lower()=='was'
        idea=match['idea'].lower()
        audience=match['audience']
        if match['adj'].lower()=='misleading':
            gloss=f"giving {audience} {idea} impression {'was' if past else 'is'} {'very ' if match['degree'] else ''}misleading"
        else:
            gloss=f"giving {audience} {idea} idea {'did' if past else 'does'} them {'a lot of ' if match['degree'] else ''}harm"
        source=source[:match.start()]+gloss+source[match.end():]
    # A leading "That" can also introduce an independent statement ("That didn't work").
    previous=re.search(r'([^.!?]+)[.!?]\s*'+ACK+r'[.!?]?\s*$',before,re.I)
    if (unit.get('speaker_change') and THAT_COMPLEMENT.match(source) and previous
            and figurative_message(previous[1]) and not DIGITAL.search(before)
            and not re.search(r"\bnot\b|n't\b",previous[1],re.I)):
        source=re.sub(r'^that\b','As if',source,count=1,flags=re.I)
    if re.search(r'\$|\b(?:dollars|euros|pounds)\b',before,re.I) and PAY.search(before):
        def earning(match):
            role=match[1]
            article='an' if role[0].lower() in 'aeiou' else 'a'
            return f'earn that much working as {article} {role}'
        source=re.sub(r'\b(?:be|become) that (?:rich|wealthy) ([\w-]+(?: [\w-]+){0,3})(?=[,;.!?]|$)',
                      earning,source,flags=re.I)
    if re.search(r'\bif you\b',source,re.I):
        source=re.sub(r'\bthis (?:is (?:a|the) video for you|video is for you)(?=[.!?]|$)',
                      "you'll want to watch this",source,flags=re.I)
    return source


def dialogue_request(units, previous=()):
    instruction=('把下面每一句英文翻译成简体中文，译文将用来配音。中文要像平时聊天那样开口，接话简短。'
                 '数字、单位、可能性和人物的立场都保留。前一句已经讲过的东西可以说“这么多”之类的话来接。'
                 '只输出原编号和对应台词，每行一句。')
    lines='\n'.join(f'{i}. {spoken_source(unit)}' for i,unit in enumerate(units,1))
    if len(units)>1 and previous and re.search(r'\b(?:that|this) (?:number|figure|amount|price)\b',units[0]['source_text'],re.I):
        return f'【背景信息】\n上句中文：{previous[-1]}\n\n{instruction}\n{lines}'
    if len(units)==1:
        unit=units[0]
        context='\n'.join(filter(None,(unit.get('before',''),unit.get('sentence_context',''),
                                      unit.get('after',''),
                                      '上句中文：'+previous[-1] if previous else '')))
        if context:
            return f'【背景信息】\n{context}\n\n{instruction}\n{lines}'
    return instruction+'\n'+lines
