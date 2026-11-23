"""Verified Mandarin reference recordings used by the YouTube speech worker."""
import json
from functools import lru_cache
from hashlib import sha256
from pathlib import Path


REFERENCE = Path(__file__).resolve().parents[2] / 'voice-templates/knowledge-zh-v1/zh-low-02.wav'
REFERENCE_HASH = 'df5e2cd157b8421557871b15e279004255619eba67b490345d1a5ab6b4c292cf'
REFERENCE_TEXT = '花草茶的口味一般比普通的茶叶要苦一些。'
ROOT = REFERENCE.parents[2]
EXTRA = {
    'zh-first': ('voice-templates/scene-zh/classic.wav',
        '2012年，一个电脑程序参加了一项识别照片中物体的竞赛，它的对手都是精心设计的系统。',
        'b02d311831b6b272f907fc0ef7f7c469e88db7f5fa942606c825c5620564603e'),
    'zh-mimo-w': ('sources/mimo-audio-official/examples/prompt_speech_zh_w.wav','然而阿卡显然已经拿定主意要研究黑老鼠',
        '7954f48a79e4478750d07eb88a4b88a61fde5476e8d5bd0a45dbdbe5b02c6f4b'),
    'zh-mimo-m': ('sources/mimo-audio-official/examples/prompt_speech_zh_m.wav','养殖场的工作人员说猪尾巴甩起来就说明猪高兴',
        '28528dd4032c5f731b8443b83704c242506bbf36f93067697f93bcf95e93351d'),
}


def check_reference():
    if sha256(REFERENCE.read_bytes()).hexdigest() != REFERENCE_HASH:
        raise ValueError('配音参考音频与本版不一致。')

@lru_cache(maxsize=8)
def scene_reference(name):
    if name == 'zh-first' and not (ROOT / EXTRA[name][0]).is_file():
        name = 'zh-low-02'
    if name in EXTRA:
        location,transcript,digest=EXTRA[name]
        path=ROOT/location
    else:
        record=next(r for r in json.loads((REFERENCE.parent/'bank.json').read_text('utf8'))['templates'] if r['id']==name)
        path,transcript,digest=REFERENCE.parent/(name+'.wav'),record['reference_text'],record['sha256']
    if sha256(path.read_bytes()).hexdigest()!=digest:raise ValueError('人物音色参考已改变')
    return path,transcript,digest
