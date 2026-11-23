"""Native streaming backends shared by the local dubbing benchmarks."""
from pathlib import Path
import sys


def load_engine(engine,mode,refs,default_emotion=None):
    import numpy as np
    import torch
    models=Path('/srv/ai/models')
    if engine=='index':
        sys.path.insert(0,'/srv/ai/services/indextts25')
        from indextts.infer_v2_5 import IndexTTS2
        ckpt=models/'IndexTTS-2.5'
        model=IndexTTS2(cfg_path=str(ckpt/'config.yaml'),model_dir=str(ckpt),use_bf16=True,device='cuda',
            use_cuda_kernel=False,use_deepspeed=False,use_accel=False,use_torch_compile=mode=='compile',use_qwen_emo=False)
        rate=22050
        def chunks(text,person,i,small=False,emotion=None,emotion_strength=.8,duration_factor=1.,speaker_prompt=None):
            for tensor in model.infer(spk_audio_prompt=str(speaker_prompt or refs[person][0]),text=text,output_path=None,lang='zh',
                    emo_audio_prompt=str(emotion if emotion is not None else default_emotion(i)),emo_alpha=emotion_strength,use_random=False,
                    stream_return=True,interval_silence=0,duration_factor=duration_factor,max_text_tokens_per_segment=10 if small else 120,
                    num_beams=3 if mode=='base' else 1,verbose=False):
                # At interval_silence=0 the SDK emits its list of already
                # delivered segment tensors in the separator slot.
                if isinstance(tensor,list):continue
                if tensor.numel():yield tensor.reshape(-1).numpy().astype('float32')/32767.
    else:
        raise ValueError('This release uses IndexTTS-2.5')
    return model,rate,chunks
