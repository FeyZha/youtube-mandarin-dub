"""Gently clean periodic Mandarin speech without resynthesizing its pitch or consonants."""
import numpy as np
from scipy.signal import butter, resample_poly, sosfiltfilt


def voice_periods(frames, rate):
    """Find periodic frames using normalized autocorrelation of the low band."""
    n = frames.shape[1]
    values = frames-frames.mean(axis=1, keepdims=True)
    spectrum = np.fft.rfft(values, n=2*n, axis=1)
    corr = np.fft.irfft(abs(spectrum)**2, n=2*n, axis=1)
    sums = np.pad(np.cumsum(values**2,axis=1),((0,0),(1,0)))
    lags = np.arange(int(rate/420), int(rate/73)+1)
    norm = np.sqrt(np.maximum(1e-14, sums[:,n-lags]*(sums[:,n,None]-sums[:,lags])))
    scores = corr[:,lags]/norm
    peaks = np.zeros_like(scores,dtype=bool)
    peaks[:,1:-1] = (scores[:,1:-1] >= scores[:,:-2]) & (scores[:,1:-1] > scores[:,2:])
    best = np.max(np.where(peaks,scores,0),axis=1)
    chosen = np.argmax(peaks & (scores >= np.maximum(.55,.94*best[:,None])),axis=1)
    return rate/lags[chosen], np.where(chosen>0,scores[np.arange(len(scores)),chosen],0)


def smooth_cycles(samples, rate, pitches, confidence, hop):
    """Average adjacent cycles in the low register only while the pitch is stable."""
    periods = rate/pitches
    previous = np.r_[periods[0], periods[:-1]]
    following = np.r_[periods[1:], periods[-1]]
    jump = np.maximum(abs(np.log2(periods/previous)), abs(np.log2(periods/following)))
    strength = .55*confidence*np.clip((.20-jump)/.16, 0., 1.)
    pos = np.arange(len(samples))
    centers = np.arange(len(periods))*hop
    delay = np.interp(pos, centers, periods)
    # Extending this average through the consonant band muffles the voice again.
    low = sosfiltfilt(butter(3, [140, 1400], fs=rate, btype='bandpass', output='sos'), samples)
    adjacent = .5*(np.interp(pos-delay, pos, low)+np.interp(pos+delay, pos, low))
    return samples+np.interp(pos, centers, strength)*(adjacent-low)


def clean_voice(pcm, rate=24000):
    if len(pcm) < .16*rate or not np.any(pcm):
        return pcm, {}
    # A 42.7 ms window retains resolved harmonics of a low voice. Overlap-add
    # changes the magnitude only, keeping the model's timing and original phase.
    size, hop = 1024, 256
    samples = pcm.astype('float32')/32768.
    padded = np.pad(samples, (size//2, size//2+(-len(samples))%hop))
    frame = np.lib.stride_tricks.sliding_window_view(padded,size)[::hop]
    low = resample_poly(padded, 1, 4)
    low_frame = np.lib.stride_tricks.sliding_window_view(low,size//4)[::hop//4]
    window = np.sqrt(np.hanning(size+1)[:-1])
    hz = np.fft.rfftfreq(size,1/rate)
    pitches, score = voice_periods(low_frame,rate/4)
    level = np.sqrt(np.mean(frame**2,axis=1))
    periodic = np.clip((score-.54)/.30,0.,1.) * np.clip(level/.012,0.,1.)
    if not np.any(periodic>.3):
        return pcm, {}
    presence = np.exp(-.5*(np.log2(np.maximum(hz,1)/2300)/.56)**2)
    low_mid = np.exp(-.5*(np.log2(np.maximum(hz,1)/320)/.75)**2)
    # Keep fricatives out of the presence adjustment and the harmonic mask.
    voiced_band = np.clip((4100-hz)/1300,0.,1.)
    presence *= voiced_band
    restored = np.zeros(len(padded))
    boosted = []
    for begin in range(0,len(frame),96):
        part = slice(begin,begin+96)
        spectrum = np.fft.rfft(frame[part]*window,axis=1)
        power = abs(spectrum)**2
        body = power[:,(hz>=150)&(hz<700)].sum(axis=1)
        detail = power[:,(hz>=1500)&(hz<3800)].sum(axis=1)
        balance = 10*np.log10((body+1e-9)/(detail+1e-9))
        boost = np.clip((balance-5.)*.32,0.,4.5)*periodic[part]
        f0 = pitches[part,None]
        distance = abs(hz-np.rint(hz/f0)*f0)
        # Preserve each resolved harmonic plus its neighbours. Reduce diffuse
        # energy between partials only on periodic, non-sibilant vowels.
        between = np.clip((distance-rate/size)/np.maximum(.28*f0,1.),0.,1.)
        cut = (3.5*between*periodic[part,None]*voiced_band
               *np.clip((hz-160)/300,0.,1.))
        db = boost[:,None]*(presence-.42*low_mid)-cut
        diff = np.fft.irfft(spectrum*np.expm1(db*np.log(10)/20),axis=1)*window
        for i, delta in enumerate(diff,begin):
            restored[i*hop:i*hop+size] += delta
        boosted.extend(boost.tolist())
    out = samples+restored[size//2:size//2+len(samples)]/2.
    out = smooth_cycles(out, rate, pitches, periodic, hop)
    # A/B at equal electrical level. Reserve headroom for the stereo bed.
    gain = min(np.sqrt(np.sum(samples**2)/max(np.sum(out**2),1e-12)),
               .98/max(np.max(abs(out)),1e-6))
    result = np.rint(np.clip(out*gain,-1.,.99996)*32768).astype('<i2')
    return result, dict(periodic_fraction=round(float(np.mean(periodic>.3)),3),
                        presence_gain_p90_db=round(float(np.percentile(boosted,90)),2))
