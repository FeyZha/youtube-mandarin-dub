"""Keep a source speaker's Mandarin reference across turns, seeks and replays."""
import json
import math
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path

import numpy as np
from scene_layout import SceneLayout


def observation(windows):
    if not windows:return None
    vectors=np.asarray([window['embedding'] for _,window in windows],dtype=np.float64)
    weights=np.asarray([overlap for overlap,_ in windows])
    # A subtitle edge can contain the tail of the previous speaker. Give the
    # most representative overlapping window priority over that tail.
    similarities=vectors@vectors.T
    center=int(np.argmax(similarities@weights))
    keep=similarities[center]>=.38
    vector=weights[keep]@vectors[keep]
    norm=np.linalg.norm(vector)
    if not math.isfinite(norm) or norm<1e-8:return None
    pitches=[w['pitch'] for ok,(_,w) in zip(keep,windows) if ok]
    return vector/norm,float(np.median(pitches)),float(weights[keep].sum())


@lru_cache(maxsize=1)
def register_anchors():
    path=Path(__file__).resolve().parents[2]/'voice-templates/scene-zh/registers.json'
    bank=json.loads(path.read_text('utf8'))
    return np.array(bank['m']['embedding'])-np.array(bank['w']['embedding'])


def choose_reference(pitch,vector,used):
    # In the range where speaking pitches overlap, also compare the original
    # English timbre against lower and higher English reference recordings.
    low=pitch<150
    if 145<=pitch<=190:
        margin=float(vector@register_anchors())
        if abs(margin)>.045:low=margin>0
    order=('zh-first','zh-low-01','zh-mimo-m') if low else ('zh-mimo-w','zh-mid-03','zh-high-04')
    return min(order,key=used.count)


def assign(folder,unit,windows):
    return bind(folder,unit,observation(windows))


def supported_sample(folder,start,end,vector,pitch):
    # Match short turns against several nearby, longer samples of the same voice.
    # Collect evidence around a seek as well as earlier in chronological playback.
    neighbors=[]
    layout=SceneLayout(folder)
    for block in range(max(0,layout.index(start)-1),layout.index(end)+2):
        path=folder/f'{block}.json'
        if not path.is_file():continue
        for row in json.loads(path.read_text('utf8'))['voices']:
            v=np.asarray(row['embedding'])
            score=float(vector@v)
            if score>=.32:neighbors.append((score,v,row['pitch']))
    if neighbors:
        strongest=sorted(neighbors,key=lambda x:x[0],reverse=True)[:8]
        weights=[s*s for s,_,_ in strongest]
        context=np.average([v for _,v,_ in strongest],axis=0,weights=weights)
        vector=vector+context/max(1e-8,np.linalg.norm(context))
        vector=vector/max(1e-8,np.linalg.norm(vector))
        if len(strongest)>=3:
            pitch=.45*pitch+.55*np.percentile([p for _,_,p in strongest],25)
    return vector,float(pitch),end-start


def bind(folder,unit,sample,*,aligned=False):
    start,end=(round(unit[key]*1000) for key in ('start_s','end_s'))
    database='voice-cast-index-2.sqlite3' if aligned else 'voice-cast-031.sqlite3'
    with closing(sqlite3.connect(folder/database,timeout=10)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY,voice TEXT NOT NULL,anchor BLOB,center BLOB,n INTEGER,pitch REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS lines(start INTEGER,end INTEGER,person INTEGER REFERENCES people,PRIMARY KEY(start,end))')
        found=db.execute('SELECT people.id,voice FROM lines JOIN people ON person=people.id WHERE start=? AND end=?',(start,end)).fetchone()
        if found:return found['id'],found['voice']
        people=list(db.execute('SELECT * FROM people ORDER BY id'))
        neighbor=db.execute('SELECT person FROM lines WHERE end BETWEEN ? AND ? ORDER BY end DESC LIMIT 1',(start-3200,start+80)).fetchone()
        nearby=neighbor['person'] if neighbor else None
        if not sample:
            # No reliable original speech; avoid creating an identity from music.
            person=next((p for p in people if p['id']==nearby),None)
            if person is None and len(people)==1:person=people[0]
            if person is None:
                person=db.execute('SELECT people.id,voice FROM lines JOIN people ON person=people.id WHERE start BETWEEN ? AND ? ORDER BY start LIMIT 1',(end-80,end+3200)).fetchone()
            if person is None:return None,'zh-first'
            db.execute('INSERT INTO lines VALUES(?,?,?)',(start,end,person['id']))
            return person['id'],person['voice']
        vector,pitch,seconds=sample
        def similarity(person):
            anchor=np.frombuffer(person['anchor'],dtype='<f8')
            center=np.frombuffer(person['center'],dtype='<f8')
            return max(float(vector@anchor),float(vector@center))
        def rank(person):
            score=similarity(person)
            if aligned:
                score-=.018*min(7,abs(12*math.log2(pitch/person['pitch'])))
            return score
        best=max(people,key=rank,default=None)
        score=similarity(best) if best else 0.
        runner=max((rank(p) for p in people if p is not best),default=0.)
        # A clean, short turn has fewer phonemes than a long enrollment. A separated
        # best match in a compatible register can reclaim its voice after an interruption.
        compatible=best and len(people)>1 and abs(12*math.log2(pitch/best['pitch']))<=3
        separated=aligned and best and score>=(.29 if compatible else .35) and rank(best)-runner>=.04 and abs(12*math.log2(pitch/best['pitch']))<=6
        if best and (separated or score>=.43 or (score>=.30 and best['id']==nearby and abs(12*math.log2(pitch/best['pitch']))<6)):
            person,voice=best['id'],best['voice']
            if score>=.48 and seconds>=1.:
                n=min(best['n'],12)
                center=n*np.frombuffer(best['center'],dtype='<f8')+vector
                center/=np.linalg.norm(center)
                db.execute('UPDATE people SET center=?,n=? WHERE id=?',(center.astype('<f8').tobytes(),n+1,person))
        elif seconds<.65 and nearby:
            person=nearby
            voice=next(p['voice'] for p in people if p['id']==person)
        else:
            used=[p['voice'] for p in people]
            if aligned:
                order=('zh-first','zh-low-01','zh-mimo-m') if pitch<155 else ('zh-mid-03','zh-high-04','zh-mimo-w')
                voice=min(order,key=used.count)
            else:voice=choose_reference(pitch,vector,used)
            buf=vector.astype('<f8').tobytes()
            person=db.execute('INSERT INTO people(voice,anchor,center,n,pitch) VALUES(?,?,?,1,?)',
                              (voice,buf,buf,pitch)).lastrowid
        db.execute('INSERT INTO lines VALUES(?,?,?)',(start,end,person))
        return person,voice
