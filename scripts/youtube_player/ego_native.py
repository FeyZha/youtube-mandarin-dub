"""Browser-owned lifetime for the local warm switch. Stdout carries framed JSON only."""
import json
import os
import re
from pathlib import Path
from queue import Empty, Queue
import struct
import subprocess
import sys
from threading import Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

from ego_companion import EXT_ORIGIN, HOME_URL

HERE = Path(__file__).resolve().parent
HOST_NAME = 'local.youtube_dub'
http = build_opener(ProxyHandler({}))


def register():
    import winreg
    folder = HERE.parents[1]/'.local/ego-native'
    folder.mkdir(parents=True,exist_ok=True)
    manifest = folder/(HOST_NAME+'.json')
    manifest.write_text(json.dumps(dict(name=HOST_NAME,description='YouTube 中文配音',
        path=str(HERE/'ego_native.cmd'),type='stdio',allowed_origins=[EXT_ORIGIN+'/'])),encoding='utf8')
    registry = 'Software\\Google\\Chrome\\NativeMessagingHosts\\'+HOST_NAME
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,registry) as key:
        winreg.SetValueEx(key,'',0,winreg.REG_SZ,str(manifest))


def request(path, data=None):
    body=json.dumps(data).encode() if data is not None else None
    req=Request(HOME_URL+path,data=body,headers={'Origin':EXT_ORIGIN})
    try:
        with http.open(req,timeout=3) as response:
            return json.load(response)
    except HTTPError as exc:
        try: detail=json.load(exc).get('error')
        except ValueError: detail=None
        raise RuntimeError(detail or '本机配音请求失败。') from exc


def companion():
    try:
        state=request('/status')
    except (URLError,TimeoutError):
        subprocess.Popen([sys.executable,'-X','utf8',str(HERE/'ego_companion.py'),'--plugin-host','--no-browser'],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(50):
            time.sleep(.1)
            try:
                state=request('/status')
                break
            except (URLError,TimeoutError):
                continue
        else:
            raise RuntimeError('本机配音程序启动失败。')
    if state.get('app')!='youtube-ego-dub' or state.get('warm_control')!=1:
        raise RuntimeError('请先退出旧版本的本机配音程序，再打开插件。')


def read_message():
    def take(size):
        data=bytearray()
        while len(data)<size:
            chunk=os.read(0,size-len(data))
            if not chunk:break
            data.extend(chunk)
        return bytes(data)
    head=take(4)
    if len(head)!=4:return None
    size=struct.unpack('<I',head)[0]
    if not 0<size<=1024:return None
    return json.loads(take(size))


def receive(queue):
    try:
        while True:
            data=read_message()
            if data is None or data.get('action')=='off':break
    finally:
        queue.put('off')


def send(state):
    body=json.dumps(state,ensure_ascii=False).encode()
    sys.stdout.buffer.write(struct.pack('<I',len(body))+body)
    sys.stdout.buffer.flush()


def control(*, resume_owner=False):
    import msvcrt
    for fd in (0,1):msvcrt.setmode(fd,os.O_BINARY)
    if resume_owner:
        first=read_message()
        if not first or first.get('action')!='on' or not re.fullmatch(r'[0-9a-f]{32}',str(first.get('owner',''))):
            raise ValueError('本次配音连接无效，请重新开启。')
        owner={'owner':first['owner']}
    else:
        owner={'owner':uuid4().hex}
    messages=Queue()
    Thread(target=receive,args=(messages,),daemon=True).start()
    acquired=False
    handoff=False
    try:
        companion()
        state=request('/warm/on',owner)
        acquired=True
        previous=None
        missed=0
        while True:
            if state!=previous:
                send({**state,**owner})
                previous=state
            if state['phase'] in ('error','off') or (state['phase']=='stopping' and state.get('error')):
                raise RuntimeError(state.get('error') or '本机预热已经停止。')
            try:
                messages.get(timeout=.4 if missed else 1. if state['phase']=='warming' else 4.)
                break
            except Empty:
                try:
                    state=request('/warm/pulse',owner)
                    missed=0
                except (OSError, URLError):
                    missed+=1
                    if not resume_owner or missed>=3:
                        handoff=resume_owner
                        raise
    finally:
        if acquired and not handoff:
            state=request('/warm/off',owner)
            while state['phase']=='stopping':
                time.sleep(.2)
                state=request('/status')
    send({'phase':'off'})


if __name__=='__main__':
    if sys.argv[1:]==['--register']:
        register()
    else:
        try:control()
        except Exception as exc:
            try:send(dict(phase='error',error=str(exc)))
            except OSError:pass
