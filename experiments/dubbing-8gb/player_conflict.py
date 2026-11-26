"""Identify the Windows player observed terminating this edition's native host."""
from pathlib import PureWindowsPath

import psutil


CONFLICT_MESSAGE = '深造播放器（SZPlayer）正在运行，会中断本机配音。请先正常退出深造播放器，再开启中文配音。'


def szplayer_running():
    for process in psutil.process_iter(['name']):
        if (process.info['name'] or '').casefold() != 'mainplayer.exe':
            continue
        try:
            image = PureWindowsPath(process.exe())
        except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
            continue
        if image.parent.name.casefold() == 'szplayer':
            return True
    return False
