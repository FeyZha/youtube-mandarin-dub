"""Keep the pitch of Mandarin syllables while changing local durations within a fixed turn."""
import ctypes as c
from ctypes.util import find_library
from functools import lru_cache

import numpy as np

UINT=c.c_uint
STATE=c.c_void_p
CHANNEL=c.POINTER(c.c_float)
CHANNELS=c.POINTER(CHANNEL)


@lru_cache(maxsize=1)
def library():
    name=find_library('rubberband')
    if not name:raise OSError('Rubber Band unavailable')
    lib=c.CDLL(name)
    signatures={
        'new':(STATE,[UINT,UINT,c.c_int,c.c_double,c.c_double]),
        'delete':(None,[STATE]),
        'set_expected_input_duration':(None,[STATE,UINT]),
        'set_max_process_size':(None,[STATE,UINT]),
        'set_key_frame_map':(None,[STATE,UINT,c.POINTER(UINT),c.POINTER(UINT)]),
        'study':(None,[STATE,CHANNELS,UINT,c.c_int]),
        'process':(None,[STATE,CHANNELS,UINT,c.c_int]),
        'available':(c.c_int,[STATE]),
        'retrieve':(UINT,[STATE,CHANNELS,UINT])}
    for key,(result,args) in signatures.items():
        f=getattr(lib,'rubberband_'+key)
        f.restype=result
        f.argtypes=args
    return lib


def channels(samples):
    return (CHANNEL*1)(samples.ctypes.data_as(CHANNEL))


def timewarp(pcm,rate,anchors):
    lib=library()
    data=np.ascontiguousarray(pcm,dtype=np.float32)/32768
    total=len(data)
    points=[(0,0),*((a,b) for a,b in anchors if 0<a<total and 0<b<total),(total,total)]
    source,dest=zip(*points)
    if min(np.diff(source))<=0 or min(np.diff(dest))<=0:raise ValueError('non-monotonic time map')
    state=lib.rubberband_new(rate,1,0x00010010,1.,1.)
    if not state:raise RuntimeError('time stretcher initialization failed')
    try:
        block=1024
        lib.rubberband_set_expected_input_duration(state,total)
        lib.rubberband_set_max_process_size(state,block)
        array=UINT*len(points)
        lib.rubberband_set_key_frame_map(state,len(points),array(*source),array(*dest))
        output=[]
        for phase in ('study','process'):
            run=getattr(lib,'rubberband_'+phase)
            for at in range(0,total,block):
                part=data[at:at+block]
                run(state,channels(part),len(part),at+len(part)==total)
                if phase=='process':
                    while (count:=lib.rubberband_available(state))>0:
                        chunk=np.empty(count,dtype='float32')
                        read=lib.rubberband_retrieve(state,channels(chunk),count)
                        if not read:raise RuntimeError('time stretcher stalled')
                        output.append(chunk[:read])
    finally:
        lib.rubberband_delete(state)
    wave=np.concatenate(output) if output else np.empty(0)
    if abs(len(wave)-total)>rate*.025 or not len(wave) or not np.isfinite(wave).all():
        raise ValueError('unreliable time stretch')
    return np.pad(wave,(0,max(0,total-len(wave))))[:total].astype('float64')*32768
