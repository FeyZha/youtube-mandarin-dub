"""Keep a failed English alignment retryable when more original audio arrives."""
from collections import OrderedDict
from concurrent.futures import TimeoutError as FutureTimeout
from itertools import islice
from pathlib import Path
import os
import subprocess
import shutil
import tempfile
import threading
import time
import wave

import numpy as np

from dub_queue import candidates, put, read
import speech_words
from scene_layout import SceneLayout
from speech_words import WordClock as BaseWordClock, locate, tokens


def repair_named_window(folder, unit):
    """Place a missed short interruption between unique, adjacent spoken phrases."""
    start, end = unit['start_s'], unit['end_s']
    if not unit.get('speaker_label') or not (0 < end-start <= 1.5 and 1 <= len(tokens(unit['source_text'])) <= 2):
        return None
    before, after = tokens(unit.get('before', ''))[-4:], tokens(unit.get('after', ''))[:4]
    if len(before) < 4 or len(after) < 4:
        return None
    rows = []
    for i in SceneLayout(folder).covering(start - 4, end + 4):
        path = folder / f'{i}.words-v1.json'
        if path.is_file():
            rows.extend(row for row in read(path) if row[1] >= start - 4 and row[0] <= end + 4)
    if locate(rows, unit):
        return None
    words = [(part, a, b) for a, b, text in rows for part in tokens(text)]
    sequence = [word for word, _, _ in words]
    phrase = before + after
    hits = [n for n in range(len(sequence)-len(phrase)+1) if sequence[n:n+len(phrase)] == phrase]
    if len(hits) != 1:
        return None
    boundary = hits[0] + len(before)
    left, right = words[boundary-1][2], words[boundary][1]
    if .12 <= right-left <= .75 and abs((left+right-start-end)/2) <= 3:
        return left, right
    return None


class WordClock(BaseWordClock):
    def __init__(self, device='cpu', *, realtime=False):
        super().__init__(device)
        self.empty_attempts = OrderedDict()
        self.realtime = realtime
        self.emphasis = None

    def start(self):
        if self.process is None and self.realtime:
            self.process = subprocess.Popen(['/srv/ai/venvs/speech-asr/bin/python','-u',
                str(Path(__file__).with_name('lite_asr.py')),self.device,str(Path(speech_words.__file__).parent)],
                env=dict(os.environ, CUDA_VISIBLE_DEVICES=''), text=True, encoding='utf8',
                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        else:
            super().start()

    def ahead(self, folder, job, request, index, stops):
        """The translator schedules English recognition independently of audio rendering."""
        key = (folder, job, stops)
        if self.upcoming == key:
            self.schedule['priority']=(request['units'],index)
            return
        self.cancel.set()
        if self.future:
            self.future.cancel()
        self.cancel = threading.Event()
        self.upcoming = key
        self.schedule={'priority':(request['units'],index)}
        self.future = self.pool.submit(self._fill, folder, job, request, stops, self.cancel,self.schedule)

    def _fill(self, folder, job, request, stops, cancel, schedule):
        cursor=(job.parent if request.get('preview') else job)/'cursor.json'
        cache=Path(request['cache_dir']) if request.get('cache_dir') else None
        ready=set()
        while not cancel.is_set() and not any(p.exists() for p in stops):
            layout=SceneLayout(folder)
            units,index=schedule['priority']
            position=read(cursor)['position'] if cursor.exists() else units[index]['start_s']
            pending=islice((j for j in candidates(units,position,35) if cache is None or
                            not (cache/f'{j}.json').exists()),8)
            order=list(pending)
            order=order[:1]+[index]+order[1:]
            indices=dict.fromkeys(i for j in order for i in
                                  layout.covering(units[j]['start_s'],units[j]['end_s']))
            for i in indices:
                if i in ready:
                    continue
                path = folder / f'{i}.words-v1.json'
                if path.is_file() and read(path):
                    ready.add(i)
                    continue
                context = self._context(folder, i)
                if not context[1]:
                    continue
                rows = self._english(folder, i, context)
                if rows and self._context(folder, i)[1] == context[1] and not any(p.exists() for p in stops):
                    put(path, rows)
                    ready.add(i)
                if rows or cancel.is_set():
                    break
            cancel.wait(.12)

    def prefetch(self, folder, unit, stop_files):
        if not self.realtime:
            super().prefetch(folder, unit, stop_files)

    def mandarin(self,path,text):
        if not self.realtime:
            return super().mandarin(path,text)
        if self.emphasis and not self.emphasis.done():
            return []
        # The renderer releases its WAV when we return. Give the aligner its
        # own copy and let an unusually slow optional emphasis pass finish off-thread.
        with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.wav',delete=False) as temp:
            copy=Path(temp.name)
            with path.open('rb') as src:
                shutil.copyfileobj(src,temp)
        def align():
            try:
                return super(WordClock,self).mandarin(copy,text)
            finally:
                copy.unlink(missing_ok=True)
        self.emphasis=self.pool.submit(align)
        self.emphasis.add_done_callback(lambda future: copy.unlink(missing_ok=True) if future.cancelled() else None)
        try:
            return self.emphasis.result(timeout=.55)
        except FutureTimeout:
            return []

    def _english(self, folder, i, context):
        # The caller holds the recognizer lock. A new left/core/right WAV changes
        # this key immediately. Briefly remember silence so adjacent cues do not
        # all make the same CPU request while the same audio is in place.
        key = (folder, i, context)
        if self.empty_attempts.get(key, 0) > time.monotonic():
            return None
        rows = super()._english(folder, i, context)
        if rows == [] and (context[0] or context[2]) and self._has_signal(folder / f'{i}.vocals.wav'):
            # Whisper can transcribe only the previous sentence in the padded
            # request. Try the audible block alone, preserving its time origin.
            rows = super()._english(folder, i, (None, context[1], None))
        if rows == []:
            self.empty_attempts[key] = time.monotonic() + 5
            self.empty_attempts.move_to_end(key)
            if len(self.empty_attempts) > 32:
                self.empty_attempts.popitem(last=False)
            return None
        self.empty_attempts.pop(key, None)
        return rows

    @staticmethod
    def _has_signal(path):
        with wave.open(str(path), 'rb') as wav:
            while pcm := wav.readframes(2048):
                samples = np.frombuffer(pcm, dtype='<i2').astype('float32')
                if np.mean(samples * samples) > 32 ** 2:
                    return True
        return False

    def _discard_old_empty(self, folder, indices):
        # Earlier versions persisted [] in the same format used for successful
        # transcripts. Only migrate those entries, under the normal writer lock.
        with self.lock:
            for i in indices:
                path = folder / f'{i}.words-v1.json'
                try:
                    if path.stat().st_size == 2 and path.read_bytes() == b'[]':
                        path.unlink()
                except FileNotFoundError:
                    pass

    def _prepare(self, folder, unit, stops, cancel):
        indices = SceneLayout(folder).covering(unit['start_s'], unit['end_s'])[:2]
        self._discard_old_empty(folder, indices)
        super()._prepare(folder, unit, stops, cancel)

    def timing(self, folder, unit):
        if unit.get('timing_source') == 'speaker_gap':
            self.used = []
            return None
        indices = SceneLayout(folder).covering(unit['start_s'] - 4, unit['end_s'] + 4)
        if self.realtime:
            self.used = []
            rows = []
            for i in indices:
                path = folder / f'{i}.words-v1.json'
                if path.is_file():
                    rows.extend(read(path))
            match = locate(rows, unit)
            if match:
                onset = min((a for a,b,_ in rows if b > match[1]+.025 and
                             match[0] <= a <= match[1]+2.5), default=None)
                return *match, onset
            return None
        self._discard_old_empty(folder, indices)
        return super().timing(folder, unit)
