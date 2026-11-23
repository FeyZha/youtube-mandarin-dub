import unittest

import numpy as np

from dialogue_translation import dialogue_messages,timing_revision,accept_timing_revision
from local_player import joined_window,plan_joins,segment,stable_prefix
from scene_voice import natural_take


class DialogueTimingTests(unittest.TestCase):
    def setUp(self):
        self.rate=24000
        self.samples=(np.sin(np.arange(self.rate*2)*2*np.pi*200/self.rate)*8000).astype('<i2')
        self.unit=dict(start_s=10.,end_s=13.,source_text='they said they would take us around the entire city this morning',before='')
        self.shape=dict(start=10.,end=13.,breaks=[])

    def test_long_turn_follows_clause_and_uses_caption_clock(self):
        first='Suppose you have saved twenty thousand dollars and you need four thousand dollars a month,'
        second="that means you've got about five months of breathing room."
        cues=[dict(start_s=0,text=first),dict(start_s=7,text=second),dict(start_s=12,text='Freedom.')]
        capture=dict(cues=cues,duration=15,live=False,languages=['en'])
        units=segment(capture,True,True)
        self.assertEqual([(u['start_s'],u['end_s'],u['source_text']) for u in units],
                         [(0,7,first),(7,12,second),(12,15,'Freedom.')])
        self.assertIn(second,units[0]['after'])
        self.assertIn(first,units[1]['before'])
        messages=dialogue_messages(units[0])
        self.assertIn(first+' '+second,messages[0]['content'])
        self.assertEqual(messages[-1]['content'],first)
        self.assertIsNone(timing_revision(units[0],'假设你已经存了两万美元，每月花四千。',7.))

    def test_split_units_in_a_growing_caption_are_not_committed_early(self):
        short=['We can start.', 'It worked.', 'I saw it.', 'So did she.']
        cues=[dict(start_s=i*2,text=t) for i,t in enumerate(short)]
        long=('There were several people in this room and we spoke about it all day '
              'but they had to take a train and we had to leave by then, '
              'which means we had to finish everything quickly.')
        cues.extend([dict(start_s=8,text=long),dict(start_s=23,text=''),dict(start_s=24,text='Thank you.')])
        meta=dict(live=False,languages=['en'],duration=28)
        final=segment(dict(meta,cues=cues),True,True)
        for n in range(4,len(cues)+1):
            prefix=stable_prefix(cues[:n],meta,True,True)
            self.assertEqual(prefix,final[:len(prefix)])

    def test_long_list_without_a_clause_boundary_stays_together(self):
        text='We bought old desks, large tables, big wooden boxes, several folding chairs and the matching covers for our new library.'
        u=segment(dict(live=False,languages=['en'],duration=12,cues=[dict(start_s=0,text=text)]),True,True)
        self.assertEqual([row['source_text'] for row in u],[text])

    def test_source_speed_cannot_stretch_a_phrase_or_its_internal_pause(self):
        silence=np.zeros(self.rate//2,dtype='<i2')
        natural=np.concatenate([self.samples,silence,self.samples])
        padded=np.concatenate([silence,natural,silence])
        for end in [11.,14.,21.]:
            take,info=natural_take(padded,self.rate,dict(self.shape,end=end),dict(self.unit,end_s=end),None)
            self.assertEqual(info['phrase_tempos'],[1.])
            # Every original speech sample and the whole internal pause survive verbatim.
            self.assertIn(natural.tobytes(),take.tobytes())
            self.assertLess(len(take),len(padded))

    def test_only_continuous_verified_speakers_can_move(self):
        previous=dict(turn=dict(person=2,end=10.))
        current=dict(turn=dict(person=2,end=13.),play_start=10.08,frames=2*self.rate)
        window=joined_window(previous,current,self.unit)
        self.assertAlmostEqual(window['earliest'],9.38)
        self.assertAlmostEqual(window['breath'],.16)
        for prior,unit in [(None,self.unit),({},self.unit),(dict(turn=dict(person=1,end=10.)),self.unit),
                           (dict(turn=dict(person=2,end=9.)),self.unit),(previous,dict(self.unit,speaker_change=True)),
                           (previous,dict(self.unit,source_text='Click the button here.'))]:
            self.assertIsNone(joined_window(prior,current,unit))

    def test_preserve_source_breath_when_rebalancing_a_short_clause(self):
        previous=dict(play_start=0.,frames=3*self.rate,turn=dict(person=2,end=5.))
        current=dict(play_start=5.47,turn=dict(person=2,end=9.))
        self.assertIsNone(joined_window(previous,current,self.unit))
        window=joined_window(previous,current,self.unit,same_sentence=True)
        self.assertAlmostEqual(window['breath'],.55)
        self.assertIsNone(joined_window(dict(previous,frames=5*self.rate),current,self.unit,same_sentence=True))
        self.assertIsNone(joined_window(previous,dict(current,play_start=6.),self.unit,same_sentence=True))

    def test_translation_does_not_fill_a_long_pause_after_a_short_reply(self):
        self.assertIsNone(timing_revision(dict(self.unit,end_s=25.,source_text='I know.'),'我知道。'))
        self.assertIsNone(timing_revision(dict(self.unit,source_text='Maybe we should save that for the next lecture.'),
                                          '那话题咱们留到下一讲再说吧。',1.5))
        self.assertIsNotNone(timing_revision(dict(self.unit,end_s=16.),'他们会带我们去。'))
        self.assertFalse(accept_timing_revision('需要10天。','需要花费20天左右。',12))
        self.assertIsNone(timing_revision(self.unit,'他们会带我们逛遍全城。',2.2))

    def test_shared_time_stops_at_missing_audio_and_speaker_changes(self):
        units=[self.unit]*4
        ready={i:dict(play_start=2.*i,turn=dict(person=1 if i<3 else 2,end=2.*i+1.90),
                      frames=int(1.7*self.rate)) for i in range(4)}
        windows=plan_joins(ready,units,range(4))
        self.assertEqual(set(windows),{1,2})
        for i,window in windows.items():
            self.assertLessEqual(window['earliest'],window['latest'])
            self.assertLessEqual(abs(window['earliest']-ready[i]['play_start']),.70)
        del ready[1]
        self.assertEqual(plan_joins(ready,units,range(4)),{})


if __name__=='__main__':unittest.main()
