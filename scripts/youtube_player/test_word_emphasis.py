"""Regressions for meaning-preserving focus apart from the original word order."""
import unittest

import numpy as np

from word_emphasis import choose_focus,render_focus
from word_links import alignment_prompts,personal_pronoun


class FocusTests(unittest.TestCase):
    def test_english_contractions_share_the_speech_clock_token_indices(self):
        positions=[(i,en) for i,en,_ in alignment_prompts("We're doing a podcast.","我们在录播客。")]
        self.assertEqual(positions,[(0,"We're"),(2,"doing"),(4,"podcast")])

    def test_singular_pronoun_after_a_plural(self):
        self.assertEqual(personal_pronoun('me','我们走吧，我开车。'),('我',5))
        self.assertEqual(personal_pronoun('me','我们走吧。'),())
        self.assertEqual(personal_pronoun('me','我说过，我会去。'),())

    def test_reordered_focus_follows_the_prominent_source_word(self):
        target='这是我唯一的机会。'
        links=[dict(word_start=0,en='only',zh='唯一',char_start=3),
               dict(word_start=1,en='me',zh='我',char_start=2)]
        for a,b,expected in [(4.,0.,'唯一'),(0.,4.,'我')]:
            records=[dict(i=0,en='only',score=a),dict(i=1,en='me',score=b)]
            self.assertEqual(choose_focus(records,links,target)['zh'],expected)
        self.assertIsNone(choose_focus([dict(i=0,en='only',score=0.),dict(i=1,en='me',score=.5)],links,target))

    def test_missing_target_timing_leaves_the_whole_turn_intact(self):
        pcm=np.arange(9000,dtype='<i2')
        after,info=render_focus(pcm,24000,'只有我。',dict(char_start=2,zh='我',en='me',score=4),[])
        self.assertIsNone(info)
        np.testing.assert_array_equal(after,pcm)


if __name__=='__main__':unittest.main()
