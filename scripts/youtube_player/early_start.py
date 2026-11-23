"""Prepare the two local model readers and Breeze's first decode without captions."""
import os
from pathlib import Path
import time


def prefetch_weights(checkpoint):
    # These are advisory reads of shared weights, never private model copies.
    requested = 0
    for shard in sorted(Path(checkpoint).rglob('*.safetensors')):
        with shard.open('rb') as file:
            try:
                os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_WILLNEED)
            except OSError:
                continue
            requested += shard.stat().st_size
    return requested


def prepare_first_decode(torch, runtime, seed):
    seed(42)
    started = time.time()
    with torch.inference_mode():
        # The reference-voice template uses a single conditional branch.
        runtime._ensure_graphs(1, 1.)
        codec = runtime._codec()
        torch.cuda.synchronize(runtime.device)
        graphs_ready = time.time()
        key = 'startup-codec'
        codec.open_request(key, reset=True, is_first_decode=True)
        try:
            codes = torch.zeros((1, runtime.model.config.num_codebooks, runtime.codec_chunk_frames),
                                dtype=torch.long, device=runtime.device)
            codec.decode_request_chunk(key, codes, reset=True)
            torch.cuda.synchronize(runtime.device)
        finally:
            codec.close_request(key)
    return dict(started=started, graphs_and_codec_ready=graphs_ready, finished=time.time())


if __name__=='__main__':
    import sys
    from native_worker import run
    run(Path(sys.argv[1]))
