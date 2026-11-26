"""Cancel the previous video's CPU separation when the viewer switches videos."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from page_pcm import PagePcm

from scene import Scene, Separator, scene_folder


def vox_scene_folder(scenes, video, keep_vocals):
    original = scene_folder(scenes, video, keep_vocals)
    if not keep_vocals:
        return original
    # Old sessions keep their exact file boundaries and speaker evidence.
    if not original.parent.name.endswith('-opening-cue') or any(original.glob('[0-9]*.json')):
        return original
    version = original.parent.name.removesuffix('-opening-cue')
    return scenes/(version+'-phrase-opening-cue')/video


class VoxScene(Scene):
    page_source_end = 49.25
    page_decode_seconds = 50

    def __init__(self,*args,**kwargs):
        self.page_pcm = PagePcm()
        self.pending_range = None
        super().__init__(*args,**kwargs)

    def prepare(self):
        try:
            super().prepare()
        finally:
            self.page_pcm.close()
            (self.session.base/'fallback-window.wav').unlink(missing_ok=True)

    @property
    def last_page_block(self):
        return self.layout.index(48.-.001)

    def opening_units(self):
        if self.layout.cue_blocks:
            deadline=time.monotonic()+.45
            while not self.session.units and time.monotonic()<deadline and not self.session.stop.wait(.025):
                pass
        return self.session.units

    def separate(self, index):
        units=self.session.units
        if index and self.session.start==0 and units and units[0]['start_s']<3:
            first=units[0]
            last_needed=self.layout.index(max(first['start_s'],first['end_s']-.001))
            if index==last_needed+1 and self.position<=first['end_s'] and 0 not in self.session.ready:
                # A ready first source can start TTS just after the separator
                # checks its priority marker. Let the renderer claim the CPU.
                marker=self.session.base/'first-voice-priority.json'
                until=time.monotonic()+.8
                while not marker.exists() and 0 not in self.session.ready and time.monotonic()<until:
                    if self.session.stop.wait(.025):
                        return
        return super().separate(index)

    def source_window(self, index, left, right, temp, attempt):
        if right > self.page_source_end or self.pending_range is not None:
            # Both readers can supply the exact window. A slow remote read must
            # never hold an already buffered, verified page track behind it.
            requested=(index,left,right,attempt)
            fallback=temp.with_name('fallback-window.wav')
            failure=None
            while not self.session.stop.is_set():
                if self.page_pcm.window(left,min(right,self.duration),temp):
                    with self.session.lock:
                        self.session.events.append(dict(event='rolling_page_window',index=index,epoch=time.time()))
                    return
                if failure is not None:
                    if time.monotonic()>=until or not self.page_pcm.near_window(left):
                        raise failure
                    self.session.stop.wait(.08)
                    continue
                if self.pending_range is not None:
                    previous,future=self.pending_range
                    if future.done():
                        self.pending_range=None
                        if previous==requested:
                            try:
                                future.result()
                            except (ValueError,TimeoutError) as exc:
                                failure=exc
                                until=time.monotonic()+8
                                continue
                            if fallback.exists():fallback.replace(temp)
                            return
                        fallback.unlink(missing_ok=True)
                if self.pending_range is None:
                    if self.source_pool is None:
                        self.source_pool=ThreadPoolExecutor(max_workers=1)
                    self.pending_range=(requested,self.source_pool.submit(super().source_window,index,left,right,fallback,attempt))
                self.session.stop.wait(.05)
            raise InterruptedError()
        # A failed first lookup used to make the next lookup block the page
        # reader. The watch player can receive its first audio during that retry.
        if attempt and right <= self.page_source_end and self.source_pool and self.remote_start is None and self.stream is None:
            def retry():
                self.stream = self.resolve()
                self.duration = float(self.stream['duration'])
                if left < self.duration:
                    probe = temp.with_suffix('.retry.wav')
                    try:
                        self.decode_window(left, min(right, self.duration), probe)
                    finally:
                        probe.unlink(missing_ok=True)
            self.remote_start = self.source_pool.submit(retry)
        return super().source_window(index, left, right, temp, attempt)


class LiteSeparator(Separator):
    def __init__(self, root):
        self.pipe_lock = threading.Lock()
        super().__init__(root)

    def _send(self, command):
        with self.pipe_lock:
            if self.process.stdin.closed:
                return False
            self.process.stdin.write((json.dumps(command) + '\n').encode())
            self.process.stdin.flush()
            return True

    def separate(self, request, marker, stop):
        with self.lock:
            if stop.is_set() or marker.exists() or not self._send(request):
                return
            deadline = time.monotonic() + 65
            error = marker.parent / (request['token'] + '.error')
            while not marker.exists():
                if stop.is_set() or time.monotonic() >= deadline:
                    self._send(dict(cancel=request['token'], id=request['id']))
                    if stop.is_set():
                        return
                    raise ValueError('原声分离超时')
                if error.is_file():
                    raise ValueError(error.read_text('utf8'))
                if self.process.poll() is not None:
                    raise ValueError('原声分离失败')
                stop.wait(.08)

    def close(self):
        with self.pipe_lock:
            super().close()
