"""Native, local-only alternatives for an isolated low-memory speech trial."""
from pathlib import Path
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
import hashlib
import subprocess
import sys
from threading import get_ident

import numpy as np
import torch


@contextmanager
def defer_linear_init():
    """Avoid filling CPU weights with random numbers immediately before loading them."""
    linear=torch.nn.Linear
    initialize=linear.reset_parameters
    owner=get_ident()
    pending=set()
    handles=[]
    def defer(layer):
        if type(layer) is not linear or get_ident()!=owner:
            return initialize(layer)
        def loading(module,state,prefix,*_):
            keys=('weight',) if module.bias is None else ('weight','bias')
            if any(prefix+key not in state for key in keys):
                initialize(module)
            pending.discard(module)
        pending.add(layer)
        handles.append(layer.register_load_state_dict_pre_hook(loading))
    linear.reset_parameters=defer
    try:
        yield
    finally:
        linear.reset_parameters=initialize
        for handle in handles:
            handle.remove()
        for layer in pending:
            initialize(layer)


def reuse_vox_reference(core):
    build = core.build_prompt_cache

    references = OrderedDict()

    def cached(prompt_text=None, prompt_wav_path=None, reference_wav_path=None, trim_silence_vad=False):
        if prompt_text is None and prompt_wav_path is None and reference_wav_path:
            path = Path(reference_wav_path)
            # Cue filenames vary. Verify the actual audio before reusing a voice.
            key = (hashlib.sha256(path.read_bytes()).digest(), trim_silence_vad)
            if key not in references:
                references[key] = build(reference_wav_path=str(path), trim_silence_vad=trim_silence_vad)
                if len(references) > 8:
                    references.popitem(last=False)
            references.move_to_end(key)
            return references[key]
        return build(prompt_text, prompt_wav_path, reference_wav_path, trim_silence_vad)

    core.build_prompt_cache = cached


def replay_fixed_step(operation, *, preserve_layout=False):
    graph = signature = buffers = output = None
    disabled = False

    def replay(*args, **settings):
        nonlocal graph, signature, buffers, output, disabled
        shape = (tuple((a.shape, a.dtype, a.device, a.stride() if preserve_layout else None) for a in args), settings)
        if disabled or (graph is not None and shape != signature):
            return operation(*args, **settings)
        if graph is None:
            try:
                buffers = tuple(a.clone(memory_format=torch.preserve_format) if preserve_layout else
                                a.contiguous().clone() for a in args)
                if preserve_layout and any(a.stride()!=b.stride() for a,b in zip(args,buffers)):
                    disabled = True
                    return operation(*args, **settings)
                stream = torch.cuda.Stream(device=args[0].device)
                stream.wait_stream(torch.cuda.current_stream())
                with torch.cuda.stream(stream):
                    operation(*buffers, **settings)
                torch.cuda.current_stream().wait_stream(stream)
                captured = torch.cuda.CUDAGraph()
                with torch.cuda.graph(captured, stream=stream):
                    output = operation(*buffers, **settings)
                graph, signature = captured, shape
            except RuntimeError as error:
                disabled = True
                buffers = output = None
                print(f'VoxCPM2 CUDA graph unavailable for {operation.__name__}: {error}', file=sys.stderr, flush=True)
                return operation(*args, **settings)
        for dest, src in zip(buffers, args):
            dest.copy_(src)
        graph.replay()
        # The caller retains past patches while the graph reuses its output.
        return output.clone()

    return replay


def accelerate_vox(core):
    reuse_vox_reference(core)
    # The diffusion model returns a transposed patch. Its BF16 projection
    # depends on that layout. Keep both the layout and the multi-patch prefill.
    encode = core.feat_encoder.forward
    encode_patch = replay_fixed_step(encode, preserve_layout=True)
    def encode_features(features):
        return encode_patch(features) if features.size(1) == 1 else encode(features)
    core.feat_encoder.forward = encode_features
    # The solver receives fresh noise sampled outside the graph. LM steps write
    # the new token at a tensor-specified position in the model's fixed KV cache.
    solver = replay_fixed_step(core.feat_decoder.solve_euler)
    def solve(x, t_span, mu, cond, cfg_value=1., use_cfg_zero_star=True):
        return solver(x, t_span, mu, cond, cfg_value=cfg_value, use_cfg_zero_star=use_cfg_zero_star)
    core.feat_decoder.solve_euler = solve
    for net in (core.base_lm, core.residual_lm):
        net.forward_step = replay_fixed_step(net.forward_step)


def vox_staged_layers(layer_bytes, free_bytes, total_bytes):
    # Size the working set like an 8 GiB card even on a larger test GPU.
    # Include the original host-staged profile, varying browser usage and
    # playback headroom before reserving more memory for BF16 weights.
    available = min(total_bytes, 8 * 2**30) - (total_bytes - free_bytes)
    extra = max(0, int(available - 4.50 * 2**30)) // layer_bytes
    # Keeping everything resident also removes the shared one-layer buffer.
    return 0 if extra >= 11 else 12 - extra


def vox_memory_budget(layer_bytes):
    free,total = torch.cuda.mem_get_info()
    # CUDA's WSL budget omits part of the Windows desktop allocation. Query
    # the same physical device, including DWM, before admitting extra layers.
    uuid = str(torch.cuda.get_device_properties(torch.cuda.current_device()).uuid)
    try:
        used_mib = int(subprocess.check_output(['nvidia-smi','-i','GPU-'+uuid.removeprefix('GPU-'),
            '--query-gpu=memory.used','--format=csv,noheader,nounits'],text=True,timeout=3).strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 12
    return vox_staged_layers(layer_bytes,min(free,total-used_mib*2**20),total)


class StagedVoxLayer(torch.nn.Module):
    """Keep this layer's original weights in RAM and compute on the shared CUDA buffer."""
    def __init__(self, layer, workspace):
        super().__init__()
        self.layer = layer
        self.workspace = workspace
        params = tuple(layer.parameters())
        if any(p.dtype != workspace.dtype for p in params):
            raise ValueError('VoxCPM2 layer precision changed')
        self.weights = torch.cat([p.detach().flatten() for p in params]).pin_memory()
        if self.weights.numel() != workspace.numel():
            raise ValueError('VoxCPM2 layer size changed')
        offset = 0
        for param in params:
            size = param.numel()
            param.data = workspace.narrow(0,offset,size).view(param.shape)
            offset += size

    def forward(self,*args,**kwargs):
        # The copy and the subsequent layer operations share the current CUDA stream.
        self.workspace.copy_(self.weights,non_blocking=True)
        return self.layer(*args,**kwargs)

    def forward_step(self,*args,**kwargs):
        self.workspace.copy_(self.weights,non_blocking=True)
        return self.layer.forward_step(*args,**kwargs)


class CandidateVoice:
    def __init__(self, engine, project=None):
        self.engine = engine
        self.prompts = {}
        if engine == 'cosy':
            sys.path.insert(0,str((project or Path(__file__).resolve().parents[2])/'scripts'))
            from dubbing_benchmark_models import load_engine
            self.model,self.rate,_ = load_engine('cosy','base',{})
        elif engine in ('vox','vox-split','vox-lite','vox-staged','vox-fast'):
            from voxcpm import VoxCPM
            split = engine != 'vox'
            with defer_linear_init() if engine=='vox-fast' else nullcontext():
                self.model = VoxCPM.from_pretrained('/srv/ai/models/VoxCPM2', device='cpu' if split else 'cuda',
                    local_files_only=True, load_denoiser=False,optimize=False)
            core = self.model.tts_model
            if split:
                # Reference encoding and waveform decoding use the original FP32 codec
                # on CPU. The speech generator keeps its native BF16 weights on CUDA.
                if engine in ('vox-staged', 'vox-fast'):
                    layers = core.base_lm.layers
                    size = sum(p.numel() for p in layers[0].parameters())
                    first_weight = next(layers[0].parameters())
                    staged_layers = 8
                    if engine == 'vox-fast':
                        staged_layers = vox_memory_budget(size * first_weight.element_size())
                        print(f'VoxCPM2 staged layers: {staged_layers}', flush=True)
                    if staged_layers:
                        workspace = torch.empty(size,dtype=first_weight.dtype,device='cuda')
                        for i in range(staged_layers):
                            layers[i] = StagedVoxLayer(layers[i],workspace)
                if engine in ('vox-lite','vox-staged','vox-fast'):
                    # Prefill looks up only the subtitle's tokens from a 287 MiB table.
                    embedding = core.base_lm.embed_tokens
                    core.base_lm.embed_tokens = torch.nn.Identity()
                for name, module in core.named_children():
                    if name != 'audio_vae':
                        module.to('cuda')
                if engine in ('vox-lite','vox-staged','vox-fast'):
                    lookup = embedding.forward
                    def embed_on_cpu(tokens):
                        return lookup(tokens.cpu()).to(tokens.device)
                    embedding.forward = embed_on_cpu
                    core.base_lm.embed_tokens = embedding
                core.device = core.config.device = 'cuda'
                for net in (core.base_lm,core.residual_lm):
                    net.setup_cache(1,1024,'cuda',torch.bfloat16)
                encode,decode = core.audio_vae.encode,core.audio_vae.decode
                core.audio_vae.encode = lambda audio,sr: encode(audio.cpu(),sr)
                core.audio_vae.decode = lambda latent: decode(latent.cpu())
                if engine == 'vox-fast':
                    accelerate_vox(core)
            self.rate = core.sample_rate
        else:
            raise ValueError(engine)

    @torch.inference_mode()
    def render(self, text, reference, transcript, key):
        if self.engine.startswith('vox'):
            return np.asarray(self.model.generate(text=text, reference_wav_path=str(reference),
                cfg_value=2., inference_timesteps=10, max_len=240, normalize=any(char.isdigit() for char in text),
                denoise=False, retry_badcase=False), dtype=np.float32).reshape(-1)
        prefix = 'You are a helpful assistant.<|endofprompt|>'
        if any(char.isdigit() for char in text):
            text = self.model.frontend.text_normalize(text,split=False)
        if key not in self.prompts:
            if len(self.prompts) >= 8:
                self.prompts.pop(next(iter(self.prompts)))
            self.model.add_zero_shot_spk(prefix+transcript, str(reference), key)
            self.prompts[key] = self.model.frontend.spk2info.pop(key)
        # The native cross-language path pops fields from the supplied dictionary.
        # Share the tensors and give each turn a private mapping.
        slot = 'current'
        self.model.frontend.spk2info[slot] = dict(self.prompts[key])
        if transcript:
            generated = self.model.inference_zero_shot(text,'','',zero_shot_spk_id=slot,
                                                      stream=False,text_frontend=False)
        else:
            generated = self.model.inference_cross_lingual(prefix+text,'',zero_shot_spk_id=slot,
                                                          stream=False,text_frontend=False)
        return np.concatenate([part['tts_speech'].detach().cpu().float().numpy().reshape(-1)
                               for part in generated])
