"""Separate conventional caption directions from words a speaker actually says."""
import re


BRACKETS = re.compile(r"\[([^\[\]]+)\]|\(([^()]+)\)|【([^【】]+)】|（([^（）]+)）|［([^［］]+)］")
# Captions can name the performer, e.g. "(Lex laughs)" or "(audience clapping)".
PERFORMER = r"(?:(?:[A-Z][a-z]+(?: and [A-Z][a-z]+)?|(?i:audience|crowd|speaker))\s+)?"
SOUNDS = [
    (r"(?:snorts?|snorting)(?: (?:with laughter|of laughter))?|scoffs?|scoffing", "嗤笑一声"),
    (r"chuckles?|chuckling|giggles?|giggling", "轻笑"),
    (r"laughs?|laughing|laughter", "笑声"),
    (r"clears? (?:his |her |their )?throat|throat clearing|clearing throat", "清嗓"),
    (r"sighs?|sighing", "叹气"),
    (r"gasps?|gasping|inhales?|inhaling", "吸气"),
    (r"exhales?|exhaling", "呼气"),
    (r"coughs?|coughing", "咳嗽"),
    (r"whispers?|whispering", "低声"),
    (r"sarcastically", "讽刺地"),
    (r"jokingly|playfully", "开玩笑地"),
    (r"applause|claps?|clapping", "掌声"),
    (r"music(?: playing)?", "音乐"),
]
ENGLISH = [(re.compile(PERFORMER + "(?i:" + pattern + ")" +
                       r"(?:\s+(?i:softly|quietly|loudly|nervously))?"), label)
           for pattern, label in SOUNDS]
CHINESE = re.compile(r"(?:轻轻地?|小声地?|大声地?|低声地?)?"
                     r"(?:嗤笑|哼笑|冷笑|轻笑|苦笑|干笑|大笑|笑|清嗓子?|清了清嗓子|"
                     r"咳嗽|叹气|叹息|叹了口气|吸气|倒吸一口气|呼气|喘气|抽泣|低声|耳语|"
                     r"鼓掌|音乐|掌声|笑声|讽刺地|开玩笑地)(?:了)?(?:一声|两声|几声|声)?")


def split_directions(text):
    notes = []

    def classify(match):
        inner = next(value for value in match.groups() if value is not None).strip().rstrip(".。…").rstrip()
        label = next((label for pattern, label in ENGLISH if pattern.fullmatch(inner)), None)
        if label is None and CHINESE.fullmatch(inner):
            label = inner
        if label is None:
            return match.group()
        notes.append(label)
        return " "

    spoken = BRACKETS.sub(classify, text)
    if notes:
        spoken = " ".join(spoken.split())
        spoken = re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])| (?=[，。！？；、,.!?;])", "", spoken)
        if not re.search(r"\w", spoken):
            spoken = ""
    return spoken, notes
