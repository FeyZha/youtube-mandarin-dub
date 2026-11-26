"""Tidy a few recurrent spoken-Mandarin constructions while preserving translated content."""
import re

from spoken_dialogue import spoken_source


MONEY = r'[0-9零〇一二两三四五六七八九十百千万亿.,点]+(?:美[元金]|欧元|英镑|人民币|加元|澳元)'
ROLE = r'[\w· ]{1,18}?'
EARNINGS = re.compile(r'\b(?:earn\w*|salary|salaries|paycheck|making over)\b', re.I)


def conversational_turn(unit, text):
    source=unit['source_text'].strip().lower().replace('’',"'").rstrip(' .!?')
    before=unit.get('before','').strip().lower().replace('’',"'")
    after=unit.get('after','').strip().lower()
    if source in ('is this going anywhere','is this conversation going anywhere','is this discussion going anywhere'):
        if 'conversation' in source or 'discussion' in source or (
                before.endswith('what do you think?') and after.startswith('not really.')):
            return '这么聊能聊出点什么吗？'
    if source=='not really' and before.endswith('?'):
        question=re.split(r'[.!?]',before[:-1])[-1].strip()
        if re.fullmatch(r'is this (?:conversation |discussion )?going anywhere',question):
            return '估计没戏。'
        if re.fullmatch(r'(?:did|does) (?:it|that|this) (?:work|help)(?: at all)?',question):
            return '没多大用。'
        if re.match(r'do you (?:like|enjoy)\b',question) and ' or ' not in question:
            return '不太喜欢。'
    if source in ("i didn't think so either","i don't think so either") and re.search(
            r"(?:^|[.!?]\s+)(?:no|not really|i (?:don't|didn't) think so)[.!]?$",before):
        return '我看也是。'
    if source in ('are we still rolling','are we still recording','are we still filming'):
        context=before+' '+after
        recording=(source!='are we still rolling' or re.search(
            r'\b(?:camera|recording|microphone|on air|on mic|shooting a scene)\b',context)
            or (re.search(r'\b(?:feed|viewers|audience)\b',before) and after.startswith('can we stop?')))
        motion=re.search(r'\b(?:wheels?|truck|vehicle|train|car|bicycle|downhill|down the hill|dice|dough)\b',context)
        if recording and not motion:
            return '还在拍吗？' if source.endswith('filming') else '还在录吗？'
    if source=='can we stop' and re.search(r'are we still (?:rolling|recording|filming)\?$',before):
        return '能先停一下吗？'
    if source.startswith(('i do want to talk about ','i do want to chat about ')):
        text=re.sub(r'^我确实想(?:谈谈|谈论|聊聊)', '我倒想聊聊',text)
    if re.search(r'\b(?:photos|pictures|shots)\b',source) and 'almost exactly the same' in source:
        text=re.sub(r'((?:照片|相片|镜头))几乎都(?:完全|一模)一样',r'\1看着都差不多',text)
    if re.search(r'\bthe same (?:guy|man|person)\b',source) and re.search(r'\b(?:photos|pictures|portraits)\b',before):
        text=re.sub(r'^(?:简直|几乎)(?:就)?(?:像|好像)(?:都是|是)(同一个人)(?:一样)?([。！]?)$',r'看着跟\1似的\2',text)
    if source in ("let's see mine","let's look at mine") and re.search(
            r'\b(?:his|her|their|your) (?:photos?|pictures?|results?|scores?|answers?|drawings?)\b',before):
        return '再看看我的。'
    if re.search(r'\blongest[- ]serving host\b',source):
        text=text.replace('任职时间最长的主持人','做主持最久的人')
    if source in ("isn't he still on tv","isn't she still on tv"):
        text=re.sub(r'^(他|她)还在电视上吗[？?]$',r'\1不是还上电视吗？',text)
    if re.match(r"^(?:he|she|you|they)(?:'s|'ve| have| has) got (?:a|an) ",source):
        text=re.sub(r'有一个([^，。！？]{1,6}节目)和一个([^，。！？]{1,6}节目)',r'有\1，也有\2',text)
        text=re.sub(r'有一个(乐队|节目|播客)([。！]?)$',r'有个\1\2',text)
    if re.search(r'\bversion of you\b',source):
        text=re.sub(r'(他|她)几乎就像你(更[\u4e00-\u9fff]{1,4})的版本一样',r'\1有点像\2的你',text)
    if source in ('he literally is','she literally is','it literally is') and re.search(r'\b(?:like|version of)\b',before):
        return '还真是。'
    if source in ("that's when everyone tuned in","that's when everybody tuned in") and re.search(
            r'\b(?:tv|television|show|broadcast)\b',before):
        return '那会儿大家都在看。'
    # In spoken explanations, name the tool first, then say what it does.
    # Only split an affirmative, single-clause definition.
    if re.fullmatch(r"(?:so )?[\w -]+ is (?:a|an) (?:algorithm|method|technique|tool) (?:we|you) can use to [^,;:!?]+",source):
        definition=re.fullmatch(r'(?:那么)?([^，。！？]{1,18}?)(?:就是|是)(?:我们|你们|你)([^，。！？]+?)可以用的一种(算法|方法|技巧|工具)[。.]?',text)
        if definition:
            name,action,kind=definition.groups()
            action=action.replace('在数组中查找','在数组里找')
            return f'{name}是一种{kind}，可以用它{action}。'
    return text


def spoken_text(unit, text):
    text = conversational_turn(unit, text)
    source = unit['source_text']
    before = unit.get('before', '')
    if re.search(r'\barray is (?:already )?sorted\b',source,re.I):
        text=re.sub(r'数组是(?:已经)?(?:被)?排序(?:好)?的', '数组已经排好序',text)
        text=re.sub(r'才(?:无需|不用)查看就能','才能不看就',text)
    if re.search(r'\bwith you and\b',source,re.I):
        text=re.sub(r'(?:和|跟|与)你(?:和|与)([^，。？！、]{1,12}?)(?=一起|一块|共同)',r'跟你、\1',text)
    if re.search(r'\babout (?:one|two|three|\d+)\b.*\bin (?:six|ten|\d+)\b',source,re.I):
        if not re.search(r'大约|约|差不多|大概|左右|上下',text):
            text=re.sub(r'((?:每[隔过]?)?[零一二三四五六七八九十百\d]+(?:次|个|人|回|年|分之))',r'大约\1',text,count=1)
    if re.search(r'\bbillions of times\b',source,re.I) and not re.search(r'\b(?:hundreds|tens) of billions\b',source,re.I):
        text=re.sub(r'(?:数|几)百亿次','数十亿次',text)
    if re.search(r'\bI think\b', source, re.I):
        text = re.sub(r'^(那?我)认为', r'\1觉得', text)
    if re.search(r'\b(?:toxic|harmful) (?:message|signal)\b', source, re.I):
        def speak_consequence(match):
            audience = '大家' if match[1] == '人们' else match[1]
            reference = '这么' if match[2] == '这种' else '那么'
            return f'让{audience}{reference}想，对{match[3]}的伤害真的很大'

        text = re.sub(r'让(人们|大家|年轻人|学生|观众|孩子们?)有(这种|那种)想法会对(他们|她们)造成很大伤害',
                      speak_consequence, text)
    if re.search(r'\bmore harm than good\b', source, re.I):
        text = re.sub(r'(?:反而)?造成了更大的伤害', '坏处反而比好处多', text)
    if re.search(r'\b(?:teaching|taught)\b', source, re.I):
        text = text.replace('所教授的内容', '教的东西')
    if re.search(r'\b(?:pay(?:ing)?|spend(?:ing)?) twice as much\b', source, re.I):
        if re.search(r'\bworth (?:paying|spending) twice as much\b', source, re.I):
            text = text.replace('为了多付两倍的钱', '得花双倍的钱')
        text = re.sub(r'(多付|多花)(?:两|2)倍', r'\1一倍', text)
    if re.search(r'\b(?:versus|vs\.?)\b', source, re.I):
        text = re.sub(r'(每[天月周年])(' + MONEY + r')\s*vs\.?\s*\1(' + MONEY + ')',
                      r'\1一个要\2，一个要\3', text, flags=re.I)

    if EARNINGS.search(source + ' ' + before):
        # Preserve the unit, amount and open upper end of “over”; only move the verb.
        text = re.sub(r'(?:每年|一年)(?:都)?能(?:赚|挣)(?:到)?超过(' + MONEY + ')',
                      r'一年的收入能超过\1', text)
        if re.search(r'\b(?:that|this) (?:number|figure|amount)\b', source, re.I):
            text = re.sub(r'(?:这个|这一)(?:数字|数额)可能(?:会)?更(?:高|离谱)[，,](?:甚至)?超过(' + MONEY + ')',
                          r'这个数甚至可能超过\1', text)
        if re.search(r'\b(?:that (?:rich|wealthy)|(?:earn|make) that much)\b', source, re.I):
            text = re.sub(r'(?:以(' + ROLE + r')的身份|作为(?:一名|一个)?(' + ROLE
                          + r'))(?:来)?(?:赚|挣)(?:到)?(?:那|这)么多(?:钱)?',
                          lambda m: '当' + (m[1] or m[2]).strip() + '，也挣这么多', text)
    if re.search(r'\bthis (?:is (?:a|the) video for you|video is for you)[.!]?$', source, re.I):
        text = re.sub(r'(?:就)?看看这个吧[。！]?$', '就接着看吧。', text)
    if re.search(r'\bAI engineers?\b', source, re.I):
        text = text.replace('人工智能工程师', 'AI工程师')

    if (re.match(r'^That (?:this|that) is how (?:we|you|they) should\b', source, re.I)
            and spoken_source(unit).startswith('As if ')):
        # Restore the earlier speaker's reported stance only when the generated
        # sentence has a corresponding “how ... get along” construction.
        manner = re.fullmatch(r'(?:好像|仿佛|似乎|就好像|让人以为|让人觉得)?'
                              r'(?:这|那)(?:就是|是)(我们|你们?|他们)(?:(?:应该|应当|该))?'
                              r'(?:如何|怎么)?(?:跟|与|和)([^，。！？吗]{1,16}?)'
                              r'(?:相处|打交道)的方式(?:吗|吧|呢)?[？?。！!]*', text)
        if manner:
            action = '打交道' if '打交道的方式' in text else '相处'
            text = f'好像{manner[1]}就该这么跟{manner[2]}{action}似的。'
    return text
