"""Local, explicitly enabled model and caption-reader lifetime."""
import json
import subprocess
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import local_player as app
from dub_queue import put


class MasterSwitch:
    model_owner_pipe = False
    def __init__(self, session_factory=app.Session, *, page_captions=False):
        self.make_session=session_factory
        self.page_captions=page_captions
        self.origin=None
        self.phase='off'
        self.error=''
        self.root=self.models=self.reader=self.session=None
        self.separator=None
        self.early_lookup=None
        self.engine='native'
        self.watches=[]
        self.last_heartbeat=0
        self.lock=threading.RLock()

    def enable(self):
        if self.phase not in ('off','error'):
            return
        self.error=''
        self.root=app.OUTPUT/'switches'/uuid.uuid4().hex
        self.root.mkdir(parents=True)
        self.engine=app.ego_engine() if self.page_captions else 'native'
        put(self.root/'switch.json',dict(enabled=time.time(),scene=self.page_captions,engine=self.engine))
        (self.root/'heartbeat').touch()
        self.phase='warming'
        try:
            with (self.root/'model.log').open('wb') as log:
                command=app.worker_command(self.engine,self.root)
                if self.model_owner_pipe:
                    command=[*command,'--owner-pipe']
                self.models=subprocess.Popen(command,stdin=subprocess.PIPE if self.model_owner_pipe else None,stdout=log,stderr=subprocess.STDOUT,
                                             creationflags=subprocess.CREATE_NO_WINDOW)
            if self.page_captions:
                from scene import Separator
                self.separator=Separator(self.root)
            else:
                with (self.root/'reader.log').open('wb') as log:
                    self.reader=subprocess.Popen(['node',str(app.HERE/'warm_reader.mjs'),str(self.root)],stdin=subprocess.PIPE,
                        encoding='utf8',stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            self.disable('启动失败，请检查 WSL 和本机 Chrome。')

    def end_video(self):
        if self.session:
            with self.session.lock:
                self.session.stop.set()
                (self.session.base/'stop').touch()
                if self.session.speaker:
                    self.session.speaker.command(float('inf'),None,None,0,1,0)
            self.session=None

    def disable(self,error=''):
        if self.phase=='off' and not error:
            return
        self.error=error
        if self.early_lookup:self.early_lookup.stop.set();self.early_lookup=None
        self.end_video()
        if not self.root:
            self.phase='off'
            return
        (self.root/'stop').touch()
        if self.model_owner_pipe and self.models and self.models.stdin and not self.models.stdin.closed:
            self.models.stdin.close()
        if self.separator:self.separator.close()
        if self.reader and not self.reader.stdin.closed:
            try:self.reader.stdin.close()
            except OSError:pass
        self.phase='stopping'
        self.refresh()

    def refresh(self):
        if self.early_lookup and not self.early_lookup.matches(self.early_lookup.video):
            self.early_lookup.stop.set()
            self.early_lookup=None
        self.watches=[t for t in self.watches if t.is_alive()]
        if self.phase=='stopping':
            processes=(self.reader,self.models,self.separator.process if self.separator else None)
            if all(not p or p.poll() is not None for p in processes) and not self.watches:
                put(self.root/'closed.json',dict(epoch=time.time(),error=self.error))
                self.reader=self.models=self.separator=None
                self.phase='error' if self.error else 'off'
            return
        if self.phase not in ('warming','ready'):
            return
        processes=(self.models,self.separator.process if self.separator else None) if self.page_captions else (self.reader,self.models)
        if any(p is None or p.poll() is not None for p in processes) or (self.root/'stop').exists():
            self.disable('本机模型未能就绪，可能正在被其他程序使用。请稍后重新开启配音。')
            return
        if time.monotonic()-self.last_heartbeat>4:
            (self.root/'heartbeat').touch()
            self.last_heartbeat=time.monotonic()
        markers=['ready.json','translator-ready.json']
        markers.append('scene-ready.json' if self.page_captions else 'reader-ready.json')
        if self.phase=='warming' and all((self.root/name).is_file() for name in markers):
            self.phase='ready'
            put(self.root/'switch-ready.json',dict(epoch=time.time()))

    def select(self,url,position=None):
        self.refresh()
        if self.phase!='ready' and not (self.page_captions and self.phase=='warming'):
            raise ValueError('请先打开总开关，等到提示就绪再选视频。')
        video,start=app.parse_url(url)
        if position is not None:
            if not app.math.isfinite(position) or position < 0:
                raise ValueError('播放位置无效。')
            start=position
        self.end_video()
        session=self.make_session(video,start,None,self.engine,warm_root=self.root)
        session.controls_origin=self.origin
        if self.page_captions:
            from scene import Scene
            lookup,self.early_lookup=self.early_lookup,None
            if lookup and not lookup.matches(video):
                lookup.stop.set()
                lookup=None
            session.scene=Scene(session,self.separator,lookup)
        self.session=session
        session.worker=self.models
        put(self.root/'active.json',dict(job=session.job))
        opened=threading.Event()
        address=[]
        def listening(url):
            address.append(url)
            opened.set()
        def watch():
            try:app.serve(session,0,False,listening)
            finally:opened.set()
        thread=threading.Thread(target=watch)
        self.watches.append(thread)
        thread.start()
        try:
            if not self.page_captions:
                self.reader.stdin.write(json.dumps(dict(video=video,job=session.job))+'\n')
                self.reader.stdin.flush()
            if not opened.wait(5) or not address:
                raise ValueError('本机观看页未能打开。')
        except (OSError,ValueError):
            self.end_video()
            raise
        return {'watch':address[0],'job':session.job,'video':video,'start':start}

    def state(self):
        self.refresh()
        return dict(phase=self.phase,error=self.error,model='IndexTTS-2.5' if self.engine=='index' else 'Breeze-TTS-2')
