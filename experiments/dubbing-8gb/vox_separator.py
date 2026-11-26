"""Run the unchanged CPU separator with overlapping Demucs chunks in parallel."""
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
import os
from pathlib import Path
import sys

from cpu_separator import supervise


class RetainedAudioPool:
    """Keep Demucs' overlap weights and original context for every audible sample."""
    def __init__(self, pool, end_frame):
        self.pool = pool
        self.end_frame = end_frame

    def submit(self, operation, model, chunk, **kwargs):
        if chunk.offset < self.end_frame:
            return self.pool.submit(operation, model, chunk, **kwargs)
        # The caller crops this entire tail before it computes the bed, voice,
        # pitch or speaker. Return its expected shape without running the model.
        batch, channels, frames = chunk.shape
        completed = Future()
        completed.set_result(chunk.tensor.new_zeros((batch, len(model.sources), channels, frames)))
        return completed


def retained_stems(apply, workers, end_frame, model, mix, **options):
    stride = int(model.samplerate * options['segment'] * (1 - options['overlap']))
    if options['split'] and (mix.shape[-1] - 1) // stride * stride >= end_frame:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            return apply(model, mix, pool=RetainedAudioPool(executor, end_frame), **options)
    return apply(model, mix, num_workers=workers, **options)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        del sys.argv[1]
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import scene_separator
        from opening_priority import opening_source, yield_to_first_line

        separate = scene_separator.separate
        apply = scene_separator.apply_model
        workers = 2 if len(os.sched_getaffinity(0)) >= 16 else 0
        def separate_window(request, model, encoder, gpu=False):
            owner = Path(request['source']).parent
            yield_to_first_line(owner, (owner/'stop',), block=int(request['id']))
            end_frame = round((request['trim'] + request['length']) * model.samplerate)
            scene_separator.apply_model = partial(retained_stems, apply, workers, end_frame)
            try:
                with opening_source(owner, request):
                    return separate(request, model, encoder, gpu)
            finally:
                scene_separator.apply_model = apply
        scene_separator.separate = separate_window
        scene_separator.run()
    else:
        sys.exit(supervise([sys.executable, '-u', str(Path(__file__)), '--child', *sys.argv[1:]]))
