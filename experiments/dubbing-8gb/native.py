import subprocess
import sys
import time
from urllib.error import URLError

from browser_profile import HERE, ORIGIN, PORT, ROOT, PROFILE
sys.path.insert(0, str(ROOT / 'scripts/youtube_player'))
import ego_native as native


def start(command=None,addon=None):
    if PROFILE=='vox':
        from player_conflict import CONFLICT_MESSAGE, szplayer_running
        if szplayer_running():
            raise RuntimeError(CONFLICT_MESSAGE)
    try:
        state = native.request('/status')
    except (URLError, TimeoutError):
        subprocess.Popen(command or [sys.executable, '-X', 'utf8', str(HERE/'companion.py')],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(80):
            time.sleep(.1)
            try:
                state = native.request('/status')
                break
            except (URLError, TimeoutError):
                continue
        else:
            raise RuntimeError('轻量版未能启动')
    from browser_profile import ADDON
    if state.get('directory') != str(addon or ADDON):
        raise RuntimeError('轻量版端口已占用')


if __name__ == '__main__':
    native.HOME_URL = f'http://127.0.0.1:{PORT}'
    native.EXT_ORIGIN = ORIGIN
    native.companion = start
    try:
        native.control(resume_owner=PROFILE=='vox' and '--resume' in sys.argv)
    except Exception as exc:
        native.send(dict(phase='error',error=str(exc),retryable=isinstance(exc,(OSError,URLError))))
