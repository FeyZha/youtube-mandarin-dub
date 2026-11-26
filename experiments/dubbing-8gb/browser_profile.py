"""Resolve the shipped Lite extension and register its per-user native host."""
import base64
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ADDON = ROOT / 'YouTube中文配音扩展'
PROFILE, SUFFIX, PORT = 'vox', '-vox', 18388
HOST = 'local.youtube_dub_8gb_vox_session'
manifest = json.loads((ADDON / 'manifest.json').read_bytes())
digest = hashlib.sha256(base64.b64decode(manifest['key'])).hexdigest()
ORIGIN = 'chrome-extension://' + ''.join(chr(ord('a')+int(c,16)) for c in digest[:32])


def register():
    import winreg
    folder = ROOT / '.local' / 'lite'
    folder.mkdir(parents=True, exist_ok=True)
    config = folder / (HOST+'.json')
    config.write_text(json.dumps(dict(name=HOST, description='YouTube Mandarin Dub Lite',
        path=str(HERE/'native-vox-session.cmd'), type='stdio', allowed_origins=[ORIGIN+'/'])), 'utf8')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, 'Software\\Google\\Chrome\\NativeMessagingHosts\\'+HOST) as key:
        winreg.SetValueEx(key, '', 0, winreg.REG_SZ, str(config))
    print('轻量版已登记。请在 Ego Lite 扩展页选择“加载未打包的扩展程序”，然后选择此目录：')
    print(ADDON)


if __name__ == '__main__':
    register()
