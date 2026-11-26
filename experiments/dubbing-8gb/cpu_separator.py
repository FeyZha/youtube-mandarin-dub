"""Supervise the CPU separator so switching videos can interrupt an active inference."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys


def stop_child(child):
    if child is None:
        return
    if child.poll() is None:
        child.kill()
    child.wait()
    child.stdin.close()


def supervise(command):
    def start_child():
        return subprocess.Popen(command, stdin=subprocess.PIPE, env=dict(os.environ, CUDA_VISIBLE_DEVICES=''))

    child = start_child()
    active = None
    pending = b''
    try:
        while True:
            if child is not None and child.poll() is not None:
                return child.returncode
            if not select.select([sys.stdin], [], [], .15)[0]:
                continue
            data = os.read(sys.stdin.fileno(), 8192)
            if not data:
                return 0
            # Read whole commands even when a cancel and the new video arrive
            # in the same pipe packet, or a UTF-8 path straddles two reads.
            *lines, pending = (pending + data).split(b'\n')
            for line in lines:
                message = json.loads(line)
                if 'cancel' in message:
                    if active and (message['cancel'], message['id']) == (active['token'], active['id']):
                        folder = Path(active['folder'])
                        if not (folder / (active['id'] + '.json')).is_file():
                            stop_child(child)
                            child = None
                            # The upstream worker publishes completed blocks by rename.
                            # Discard only the interrupted request's private scratch files.
                            for suffix in ('.wav', '.json', '.error'):
                                (folder / (active['token'] + suffix)).unlink(missing_ok=True)
                        active = None
                    continue
                if child is None:
                    child = start_child()
                child.stdin.write(line + b'\n')
                child.stdin.flush()
                active = message
    finally:
        stop_child(child)

if __name__ == '__main__':
    sys.exit(supervise([sys.executable, '-u', '/srv/ai/services/speech-project/scene_separator.py', *sys.argv[1:]]))
