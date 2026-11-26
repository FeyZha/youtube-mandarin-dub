"""A loopback companion for the on-page Ego Lite extension."""
import argparse
import base64
import json
import math
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import local_player as app
from dub_queue import put
from master_switch import MasterSwitch


PORT = 17863
HOST = f'127.0.0.1:{PORT}'
HOME_URL = 'http://' + HOST
EXT_ORIGIN = 'chrome-extension://mfhemhnjomhmndhcmofnnhkmmmbmdeaf'
EXT_DIR = app.ROOT / 'YouTube中文配音扩展'
EGOS = [Path(os.environ[key]) / 'Citro Labs/ego lite/Application/ego.exe'
        for key in ('ProgramFiles', 'LOCALAPPDATA') if key in os.environ]


def open_ego(url):
    exe = next((p for p in EGOS if p.is_file()), None)
    if not exe:
        raise ValueError('找不到 Ego Lite，请先打开 Ego Lite 并访问 ' + HOME_URL)
    subprocess.Popen([str(exe), url], creationflags=subprocess.CREATE_NO_WINDOW)


def valid_meta(data, video):
    if (data.get('video') != video or data.get('live') is not False
            or not isinstance(data.get('duration'), (int, float))
            or not math.isfinite(data['duration']) or data['duration'] <= 0
            or not isinstance(data.get('title'), str)
            or not isinstance(data.get('languages'), list)
            or not all(isinstance(lang, str) for lang in data['languages'])):
        raise ValueError('请在带英文字幕的 YouTube 录播视频上开启配音。')
    return {k: data[k] for k in ('video', 'title', 'duration', 'languages', 'live')}


def valid_cues(rows):
    if not isinstance(rows, list) or not rows or any(
            not isinstance(r, dict) or not isinstance(r.get('start_s'), (int, float))
            or not math.isfinite(r['start_s']) or r['start_s'] < 0
            or (r.get('text') is not None and not isinstance(r['text'], str)) for r in rows):
        raise ValueError('这个视频的字幕格式无法读取。')
    return [dict(start_s=row['start_s'], text=row.get('text')) for row in rows]


class Companion:
    def __init__(self):
        self.master = MasterSwitch(page_captions=True)
        self.master.origin = EXT_ORIGIN
        self.last_use = time.monotonic()
        self.quitting = False
        self.rows = 0
        self.owner = None
        self.last_pulse = 0.

    def end_video(self):
        if self.owner:
            self.master.end_video()
        else:
            self.master.disable()

    def handle(self, action, data):
        master = self.master
        self.last_use = time.monotonic()
        if action in ('/warm/on','/warm/pulse','/warm/off'):
            owner = data.get('owner')
            if not isinstance(owner,str) or not re.fullmatch(r'[0-9a-f]{32}', owner):
                raise ValueError('无效的插件连接。')
            if action == '/warm/on':
                master.refresh()
                if self.owner not in (None,owner) or master.phase=='stopping':
                    raise ValueError('上一次预热连接正在使用或退出，请稍后重试。')
                self.owner = owner
                master.enable()
            elif self.owner != owner:
                raise ValueError('配音开关已关闭。')
            elif action == '/warm/off':
                self.owner = None
                master.disable()
            self.last_pulse = time.monotonic()
            return master.state()
        if action == '/begin':
            video = data['video']
            if not app.ID.fullmatch(video):
                raise ValueError('无效的视频链接。')
            master.refresh()
            if master.phase == 'stopping':
                raise ValueError('上一次配音正在关闭，请稍等几秒再点。')
            if 'owner' in data and (not self.owner or self.owner != data['owner']):
                raise ValueError('请先在插件中开启中文配音。')
            master.enable()
            result = master.select('https://www.youtube.com/watch?v=' + video, float(data['position']))
            if data.get('pageOpening') is True and self.owner and data.get('owner') == self.owner and master.session.start == 0:
                master.session.opening_deadline = time.monotonic() + 150
            self.rows = 0
            return result
        session = master.session
        if action=='/source-intent':
            video=data.get('video')
            if not self.owner or data.get('owner')!=self.owner or master.phase not in ('ready','warming'):
                raise ValueError('配音尚未开启')
            if not isinstance(video,str) or not app.ID.fullmatch(video):raise ValueError('无效的视频链接。')
            if session and session.video==video:return {}
            from scene import OpeningLookup,scene_folder
            previous=master.early_lookup
            if previous and previous.matches(video):return {}
            if previous:previous.stop.set();master.early_lookup=None
            scenes=app.OUTPUT/'scenes'
            if not (scene_folder(scenes,video,master.engine=='index')/'0.json').is_file():
                master.early_lookup=OpeningLookup(video)
            return {}
        if not session or data.get('job') != session.job or session.stop.is_set():
            raise ValueError(master.error or '这次配音已结束。')
        if action == '/end':
            self.end_video()
        elif action == '/page-audio':
            stream = getattr(session.scene, 'page_pcm', None)
            if (stream is None or data.get('video') != session.video or session.start >= 8
                    or type(data.get('offset')) is not int or data['offset'] < 0):
                raise ValueError('网页原声分段无效')
            if data.get('end') is True:
                return stream.finish(data['offset'])
            if not isinstance(data.get('data'),str) or not 0 < len(data['data']) <= 262144:
                raise ValueError('网页原声分段无效')
            return stream.offer(data['offset'],base64.b64decode(data['data'],validate=True))
        elif action == '/opening':
            if data.get('video')!=session.video or session.start>=8 or not isinstance(data.get('data'),str) or len(data['data'])>1_398_104:
                raise ValueError('原声开头无效')
            packet=base64.b64decode(data['data'],validate=True)
            if not 32<=len(packet)<=1024*1024 or not packet.startswith(b'\x1a\x45\xdf\xa3'):
                raise ValueError('原声开头格式无效')
            dest=session.base/'browser-opening.webm'
            last_block = getattr(session.scene, 'last_page_block', 2)
            if session.scene and last_block not in session.scene.blocks and (not dest.exists() or len(packet)>dest.stat().st_size):
                tmp=dest.with_suffix('.part')
                tmp.write_bytes(packet)
                tmp.replace(dest)
        elif action == '/meta':
            put(session.base/'caption-stream-meta.json', valid_meta(data['meta'], session.video))
        elif action == '/prefix':
            if data['offset'] == self.rows:
                cues = valid_cues(data['batch'])
                with (session.base/'caption-stream.ndjson').open('a', encoding='utf8') as out:
                    out.write(json.dumps(dict(video=session.video, epoch=time.time(), offset=self.rows, cues=cues))+'\n')
                self.rows += len(cues)
        elif action == '/captions':
            captured = data['capture']
            meta = valid_meta(captured, session.video)
            put(session.base/'captions.json', {**meta, 'cues': valid_cues(captured['cues'])})
        else:
            raise ValueError('未知操作。')
        return {}

    def refresh(self):
        with self.master.lock:
            if self.master.phase=='stopping':
                self.last_use=time.monotonic()
            self.master.refresh()
            if self.owner:
                if time.monotonic()-self.last_pulse>30:
                    self.owner=None
                    self.master.disable()
                else:
                    self.last_use=time.monotonic()
            session = self.master.session
            if session:
                if session.stop.is_set() or time.monotonic() > max(session.last_seen + 35, session.opening_deadline):
                    self.end_video()
                else:
                    self.last_use = time.monotonic()


def run(open_page=True, plugin_host=False):
    app_state = Companion()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data):
            page = isinstance(data, bytes)
            body = data if page else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8' if page else 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, BrokenPipeError):
                pass

        def do_GET(self):
            if self.headers.get('Host') != HOST:
                return self.send_error(403)
            if self.path == '/':
                app_state.last_use = time.monotonic()
                return self.reply(200, (app.HERE/'ego_setup.html').read_bytes())
            if self.path == '/status':
                with app_state.master.lock:
                    return self.reply(200, dict(app='youtube-ego-dub', warm_control=1, phase=app_state.master.phase,
                                                kept_warm=bool(app_state.owner),directory=str(EXT_DIR)))
            self.send_error(404)

        def do_POST(self):
            local = self.path in ('/extensions', '/quit')
            if self.headers.get('Host') != HOST or self.headers.get('Origin') != (HOME_URL if local else EXT_ORIGIN):
                return self.send_error(403)
            try:
                size = int(self.headers.get('Content-Length', 0))
                limit={'/opening':1_410_000,'/captions':8_000_000,'/prefix':8_000_000,
                       '/page-audio':263168}.get(self.path,8192)
                if not 0 < size <= limit:
                    return self.send_error(413)
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError('无效请求。')
                with app_state.master.lock:
                    if self.path == '/extensions':
                        open_ego('chrome://extensions/')
                        result = {}
                    elif self.path == '/quit':
                        app_state.quitting = True
                        result = {}
                    else:
                        result = app_state.handle(self.path, data)
                    self.reply(200, result)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                self.reply(400, dict(error=str(exc)))

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False
        def server_bind(self):
            if os.name == 'nt':
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    try:
        server = Server(('127.0.0.1', PORT), Handler)
    except OSError:
        try:
            with urllib.request.urlopen(HOME_URL+'/status', timeout=2) as response:
                existing = json.load(response).get('app') == 'youtube-ego-dub'
        except (OSError, ValueError):
            existing = False
        if not existing:
            raise SystemExit('本机播放器端口已被其他程序占用。')
        if open_page:
            open_ego(HOME_URL)
        return
    server.timeout = .35
    print('Ego Lite 中文配音  ' + HOME_URL, flush=True)
    try:
        if open_page:
            open_ego(HOME_URL)
        while not app_state.quitting:
            if not app_state.owner and not app_state.master.session and app_state.master.phase in ('off','error'):
                if time.monotonic()-app_state.last_use > (8 if plugin_host else 30*60):
                    break
            server.handle_request()
            app_state.refresh()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        with app_state.master.lock:
            app_state.master.disable()
        while app_state.master.phase == 'stopping':
            time.sleep(.15)
            app_state.refresh()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--plugin-host', action='store_true')
    args=parser.parse_args()
    run(not args.no_browser,args.plugin_host)
