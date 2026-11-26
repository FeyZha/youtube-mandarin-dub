"""Process-local Windows entry point for the isolated profile."""
import hashlib
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'scripts/youtube_player'))
import local_player as app
import scene
from browser_profile import PROFILE, SUFFIX

SERVICE = '/srv/ai/services/speech-project-8gb'+SUFFIX
WORKERS = ('cpu_translate.py', 'cpu_separator.py', 'worker.py', 'lite_words.py',
           'lite_captions.py', 'lite_cast.py', 'lite_evidence.py', 'lite_asr.py', 'spoken_dialogue.py', 'spoken_mandarin.py',
           'lite_delivery.py','lite_clarity.py')
production_revision = app.revision
production_segment = app.segment
if PROFILE != 'index':
    WORKERS += ('cosy_worker.py','cosy_reference.py','voice_candidates.py')
if PROFILE == 'vox':
    WORKERS += ('vox_separator.py', 'opening_priority.py')


class VoxSession(app.Session):
    def opening_buffer(self,units):
        # A resumed page can already play its cached line while the model warms.
        if self.start>.035:
            return []
        return super().opening_buffer(units)[:2]


def worker_command(engine, base):
    if engine != 'index':
        raise ValueError('未选择轻量版配音引擎')
    if PROFILE != 'index':
        venv = {'vox':'speech-voxcpm2', 'cosy':'speech-cosy3'}[PROFILE]
        return ['wsl','-d','Ubuntu-AI','--exec',f'/srv/ai/venvs/{venv}/bin/python','-u',
                f'{SERVICE}/cosy_worker.py',scene.linux(base),scene.linux(ROOT),PROFILE]
    return ['wsl', '-d', 'Ubuntu-AI', '--exec', '/srv/ai/venvs/speech-tts28/bin/python', '-u',
            f'{SERVICE}/worker.py', scene.linux(base), scene.linux(ROOT)]


def configure():
    import windows_audio
    from lite_output import LiteSpeaker
    from lite_captions import segment, split_directions
    from lite_separator_host import LiteSeparator, VoxScene, vox_scene_folder
    # Keep cached speech valid across changes to the experimental translation or voice profile.
    fingerprint = hashlib.sha256()
    if PROFILE == 'vox':
        fingerprint.update(b'VoxCPM2-CPU-codec-BF16-10')
    for filename in (*WORKERS, 'reference_cpu.patch', 'lite_separator_host.py', 'lite_output.py'):
        fingerprint.update((HERE / filename).read_bytes())
    # These specific builds accept the same completed takes. Preserve their
    # caches; later changes still get a new key unless separately verified.
    stamp = fingerprint.hexdigest()[:16]
    stamp = {'441912c1f2191cb1':'1f6bb98b003e3e39',
             '3908f0fc7eb9f1ce':'a7899e47675ff845',
             'b15088929e7d766c':'f1f51c45623df7f5',
             '03fc06151d109c62':'1f6bb98b003e3e39',
             'f131847842235e5a':'a7899e47675ff845',
             'deabe09ffc798128':'f1f51c45623df7f5',
             'e3943e1d54869372':'1f6bb98b003e3e39',
             'b91d3ce28a8a475d':'1f6bb98b003e3e39'}.get(stamp, stamp)
    def revision(*args, **kwargs):
        return production_revision(*args, **kwargs) + '-' + stamp
    app.revision = revision
    app.segment = partial(segment, production_segment)
    app.split_directions = split_directions
    app.ego_engine = lambda: 'index'
    app.worker_command = worker_command
    windows_audio.Speaker = LiteSpeaker
    app.OUTPUT = ROOT / 'runs/dubbing-8gb-player'
    if PROFILE != 'index':
        import ego_companion
        from master_switch import MasterSwitch
        class CandidateSwitch(MasterSwitch):
            model_owner_pipe = PROFILE == 'vox'
            def __init__(self,session_factory=VoxSession if PROFILE=='vox' else app.Session,**kwargs):
                super().__init__(session_factory,**kwargs)
                self.next_conflict_check=0.
            def enable(self):
                if PROFILE=='vox' and self.phase in ('off','error'):
                    from player_conflict import CONFLICT_MESSAGE, szplayer_running
                    if szplayer_running():
                        raise ValueError(CONFLICT_MESSAGE)
                super().enable()
            def refresh(self):
                if PROFILE=='vox' and self.phase in ('ready','warming') and time.monotonic()>=self.next_conflict_check:
                    from player_conflict import CONFLICT_MESSAGE, szplayer_running
                    self.next_conflict_check=time.monotonic()+3
                    if szplayer_running():
                        self.disable(CONFLICT_MESSAGE)
                        return
                super().refresh()
            def state(self):
                return dict(super().state(), model={'vox':'VoxCPM2','cosy':'CosyVoice 3 0.5B'}[PROFILE])
        ego_companion.MasterSwitch = CandidateSwitch
        app.OUTPUT = ROOT / f'runs/dubbing-8gb{SUFFIX}-player'
    separator = 'vox_separator.py' if PROFILE == 'vox' else 'cpu_separator.py'
    scene.WORKER = f'{SERVICE}/{separator}'
    scene.Separator = LiteSeparator
    if PROFILE == 'vox':
        scene.Scene = VoxScene
        scene.scene_folder = vox_scene_folder
