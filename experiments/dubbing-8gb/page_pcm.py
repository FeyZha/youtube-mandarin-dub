"""Decode the player's verified WebM once and retain a bounded window of stereo PCM."""
from collections import deque
import queue
import subprocess
import threading
import wave


class PagePcm:
    rate = 44100
    bytes_per_second = rate * 4

    def __init__(self):
        self.lock = threading.Lock()
        self.queue = queue.Queue(maxsize=8)
        self.closed = threading.Event()
        self.chunks = deque()
        self.end = self.offset = 0
        self.process = None
        self.eof = False

    def offer(self, offset, packet):
        # Companion requests are serialized by the master switch.
        if self.closed.is_set() or self.eof:
            return dict(stopped=True)
        if offset != self.offset:
            return dict(offset=self.offset)
        if self.process is None:
            if not packet.startswith(b'\x1a\x45\xdf\xa3'):
                return dict(stopped=True)
            self.process = subprocess.Popen([
                'ffmpeg','-hide_banner','-loglevel','error','-nostdin','-protocol_whitelist','pipe',
                '-analyzeduration','0','-probesize','32768','-f','matroska','-i','pipe:0',
                '-map','0:a:0','-ac','2','-ar',str(self.rate),'-flush_packets','1','-f','s16le','pipe:1'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            threading.Thread(target=self._drain,daemon=True).start()
            threading.Thread(target=self._feed,daemon=True).start()
        try:
            self.queue.put_nowait(packet)
            self.offset += len(packet)
        except queue.Full:
            pass
        return dict(offset=self.offset)

    def finish(self,offset):
        if self.closed.is_set() or self.eof or self.process is None:
            return dict(stopped=True)
        if offset==self.offset:
            try:
                self.queue.put_nowait(None)
                self.eof=True
            except queue.Full:
                pass
        return dict(stopped=self.eof,offset=self.offset)

    def _feed(self):
        try:
            with self.process.stdin as pipe:
                while not self.closed.is_set():
                    try:
                        data = self.queue.get(timeout=.25)
                    except queue.Empty:
                        continue
                    if data is None:break
                    pipe.write(data)
                    pipe.flush()
        except (OSError,ValueError):
            pass
        finally:
            self.closed.set()

    def _drain(self):
        try:
            with self.process.stdout as pipe:
                while chunk := pipe.read1(65536):
                    with self.lock:
                        self.chunks.append((self.end,chunk))
                        self.end += len(chunk)
                        oldest = self.end - 150*self.bytes_per_second
                        while self.chunks and self.chunks[0][0]+len(self.chunks[0][1]) <= oldest:
                            self.chunks.popleft()
        except (ValueError,OSError):
            pass
        finally:
            self.closed.set()

    def window(self, left, right, dest):
        start, end = (round(t*self.rate)*4 for t in (left,right))
        with self.lock:
            if not self.chunks or self.chunks[0][0]>start or self.end<end or start>=end:
                return False
            parts=[data[max(0,start-at):end-at] for at,data in self.chunks if at<end and at+len(data)>start]
        with wave.open(str(dest),'wb') as out:
            out.setparams((2,2,self.rate,0,'NONE','not compressed'))
            out.writeframes(b''.join(parts))
        return True

    def near_window(self,left):
        with self.lock:
            return (not self.closed.is_set() and bool(self.chunks)
                    and self.chunks[0][0] <= left*self.bytes_per_second
                    and left <= self.end/self.bytes_per_second+24)

    def close(self):
        self.closed.set()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
