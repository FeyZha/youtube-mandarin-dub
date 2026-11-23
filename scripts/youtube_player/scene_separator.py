"""Separate source windows in Ubuntu-AI; accelerate the opening under the Index GPU lease."""
from fractions import Fraction
import json
import os
from pathlib import Path
import select
import sys
import time
import math

import numpy as np
import soundfile as sf
import torch
from demucs import pretrained
from demucs.apply import apply_model
from demucs.htdemucs import HTDemucs
from numpy._core.multiarray import scalar
from scipy.signal import correlate, find_peaks
sys.path.insert(0,'/srv/ai/services/speech-sources/fireredtts3-official')
from fireredtts3.campp.campp import CamppEmbedding


def voice_frames(wave, rate):
    # 50 ms Hann windows at 40 ms intervals. Record energy and periodicity separately
    # so unvoiced consonants can contribute to timing without voting on the voice.
    mono = wave.mean(axis=1)[::4]
    sr = rate / 4
    width, hop = round(.05 * sr), round(.04 * sr)
    result = []
    for start in range(0, len(mono), hop):
        frame = mono[start:start+width]
        rms = float(np.sqrt(np.mean(frame**2)))
        pitch = 0
        if len(frame)==width and rms>.004:
            x = (frame-frame.mean())*np.hanning(width)
            corr = correlate(x,x,method='fft')[width-1:]
            corr /= max(1e-10,corr[0])
            peaks, _ = find_peaks(corr)
            peaks = peaks[(peaks>=sr/360)&(peaks<=sr/72)]
            if len(peaks):
                good = peaks[corr[peaks]>=max(.46,.89*corr[peaks].max())]
                if len(good): pitch = round(sr/good[0],1)
        result.append([round(start/sr,3),round(rms,5),pitch])
    return result


def voices_for_block(encoder,bank,vocals,sr,frames,previous):
    windows=[]
    for left in np.arange(0,len(vocals)/sr,2.5):
        right=min(len(vocals)/sr,left+2.5)
        voiced=[p for t,r,p in frames if left<=t<right and p and r>.007]
        if len(voiced)<8 or right-left<.65:continue
        pitch=float(np.median(voiced))
        mono=vocals[round(left*sr):round(right*sr)].mean(1)
        with torch.inference_mode():
            emb=encoder(torch.from_numpy(mono.copy())[None],sr).numpy().reshape(-1)
        emb=emb/max(1e-10,np.linalg.norm(emb))
        nearby=previous+windows
        match=max(nearby,key=lambda r:np.dot(r['embedding'],emb),default=None)
        if match and np.dot(match['embedding'],emb)>.48 and abs(12*math.log2(match['pitch']/pitch))<6:
            name=match['voice']
        else:
            # The mid register of the bank is especially useful for a speaker
            # whose pitch crosses the typical male/female overlap.
            band=('zh-low-01','zh-low-02') if pitch<147 else ('zh-mid-03','zh-high-04')
            options=[r for r in bank if r['id'] in band]
            choice=max(options,key=lambda r:np.dot(emb,r['embedding'])-.032*abs(12*math.log2(pitch/r['pitch']['median_hz'])))
            name=choice['id']
        windows.append(dict(start=round(left,3),end=round(right,3),pitch=pitch,voice=name,embedding=np.round(emb,5).tolist()))
    return windows


def opening_gpu(model):
    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0]<3*1024**3:
        return False
    # Keep the full-precision separator and prime its kernels during model warmup.
    torch.backends.cudnn.allow_tf32=False
    with torch.inference_mode():
        probe=apply_model(model,torch.zeros(1,2,round(5.5*model.samplerate)),device='cuda',
                          shifts=0,split=False,segment=7,overlap=.25)
        if not probe.isfinite().all():return False
    return True


def run():
    if os.environ.get('WSL_DISTRO_NAME')!='Ubuntu-AI':
        raise RuntimeError('Ubuntu-AI only')
    torch.set_num_threads(6)
    torch.set_num_interop_threads(1)
    with torch.serialization.safe_globals([HTDemucs,Fraction,(scalar,'numpy.core.multiarray.scalar'),np.dtype,np.dtypes.Float32DType,np.dtypes.Float64DType]):
        model = pretrained.get_model('htdemucs',repo=Path('/srv/ai/models/demucs-htdemucs')).eval()
    encoder=CamppEmbedding('/srv/ai/models/FireRedTTS3/campp/campplus_voxceleb.bin').eval()
    def handle(line,gpu):
        q=json.loads(line)
        try:
            separate(q,model,encoder,gpu)
        except Exception as exc:
            (Path(q['folder'])/(q['token']+'.error')).write_text(type(exc).__name__,encoding='utf8')

    gpu=False
    if len(sys.argv)>1:
        ready=Path(sys.argv[1])
        root=ready.parent
        switch=root/'switch.json'
        if switch.exists() and json.loads(switch.read_text('utf8')).get('engine')=='index':
            # A different project's lease may still be active. Service any early
            # requests on CPU until this switch's TTS and translator own the GPU.
            while not ((root/'ready.json').is_file() and (root/'translator-ready.json').is_file()):
                if (root/'stop').exists():return
                if select.select([sys.stdin],[],[],.15)[0]:
                    line=sys.stdin.readline()
                    if not line:return
                    handle(line,False)
            if (root/'stop').exists():return
            try:
                gpu=opening_gpu(model)
            except RuntimeError as exc:
                print(f'Opening separator using CPU: {exc}',file=sys.stderr,flush=True)
            finally:
                model.cpu()
                if torch.cuda.is_initialized():torch.cuda.empty_cache()
        tmp=ready.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(pid=os.getpid(),epoch=time.time(),device='cuda-opening' if gpu else 'cpu')),'utf8')
        tmp.replace(ready)
    for line in sys.stdin:handle(line,gpu)


def separate(q,model,encoder,gpu=False):
    folder = Path(q['folder'])
    started = time.monotonic()
    data, sr = sf.read(q['source'],always_2d=True,dtype='float32')
    if sr!=model.samplerate or data.shape[1]!=2 or not len(data):
        raise ValueError('原声音频格式错误')
    mix = torch.from_numpy(data.T.copy())
    mean, scale = mix.mean(0).mean(), mix.mean(0).std().clamp_min(1e-6)
    left, right = round(q['trim']*sr), round((q['trim']+q['length'])*sr)
    # At 25% overlap the second pass first contributes at 5.25 s. If all
    # retained samples end before then, its entire contribution is discarded.
    split=len(data)>7*sr or right>5.25*sr
    device='cpu'
    samples=((mix-mean)/scale)[None]
    def vocals(device):
        with torch.inference_mode():
            stems=apply_model(model,samples,device=device,shifts=0,split=split,segment=7,overlap=.25)[0]
        return (stems[model.sources.index('vocals')]*scale+mean).T.cpu().numpy()
    voice=None
    peak=0
    if gpu and q['id'] in ('0','1') and q.get('keep_vocals') and len(data)<=8*sr:
        try:
            if torch.cuda.mem_get_info()[0]>=3*1024**3:
                torch.cuda.reset_peak_memory_stats()
                voice=vocals('cuda')
                device='cuda'
                peak=round(torch.cuda.max_memory_allocated()/2**20)
        except RuntimeError as exc:
            print(f'Opening separator retrying on CPU: {exc}',file=sys.stderr,flush=True)
        finally:
            model.cpu()
            torch.cuda.empty_cache()
    if voice is None:voice=vocals('cpu')
    bed = (data-voice)[left:right]
    if not len(bed) or not np.isfinite(bed).all():raise ValueError('未取得场景声音')
    folder.mkdir(parents=True,exist_ok=True)
    temp = folder/(q['token']+'.wav')
    sf.write(temp,bed,sr,subtype='PCM_16')
    temp.replace(folder/(q['id']+'.wav'))
    if q.get('keep_vocals'):
        # The JSON marker is published only after both synchronized tracks exist.
        sf.write(temp,voice[left:right].mean(axis=1),sr,subtype='PCM_16')
        temp.replace(folder/(q['id']+'.vocals.wav'))
    frames=voice_frames(voice[left:right],sr)
    previous=[]
    for neighbor in (int(q['id'])-1,int(q['id'])+1):
        prior=folder/(str(neighbor)+'.json')
        if prior.exists():previous.extend(json.loads(prior.read_text('utf8'))['voices'])
    bank=json.loads(Path(q['bank']).read_text('utf8'))['templates']
    voices=voices_for_block(encoder,bank,voice[left:right],sr,frames,previous)
    payload = dict(start=q['start'],duration=len(bed)/sr,rate=sr,frames=frames,voices=voices,device=device,cuda_peak_mib=peak,
                   background_rms=float(np.sqrt(np.mean(bed**2))),wall_s=time.monotonic()-started)
    marker = folder/(q['token']+'.json')
    marker.write_text(json.dumps(payload),encoding='utf8')
    marker.replace(folder/(q['id']+'.json'))


if __name__=='__main__':
    run()
