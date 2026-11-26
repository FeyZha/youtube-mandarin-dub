"""Map playback time to separated source files, including existing 16-second caches."""
import math
import os
from bisect import bisect_right
from tempfile import NamedTemporaryFile


class SceneLayout:
    def __init__(self,folder):
        self.split=folder.parent.name.endswith('-opening8')
        self.adaptive=folder.parent.name.endswith('-opening-cue')
        self.cue_blocks=folder.parent.name.endswith('-phrase-opening-cue')
        self.plan=folder/'opening-seconds'
        self.boundaries=(0,5,10,16,24,32)
        self.first=5
        if self.adaptive and self.plan.is_file():
            self._read_plan()

    def _read_plan(self):
        values=tuple(map(int,self.plan.read_text('ascii').split()))
        if self.cue_blocks:
            self.boundaries=(0,*values)
        self.first=values[0]

    @staticmethod
    def _phrase_ends(units):
        ends=sorted({u['end_s'] for u in units if 0 < u['end_s'] <= 32})
        # Let the title card play while the first spoken scene is separated.
        intro=bool(units) and min(u.get('start_s',0) for u in units)>=3
        result=[2] if intro else []
        start=result[-1] if result else 0
        while start < 32:
            low,high=(3,7) if start==0 else (3,9)
            target=next((math.ceil(end+.1) for end in ends if end>start),start+5 if not start else start+8)
            start=min(32,max(start+low,min(target,start+high)))
            if 32-start < 3:
                start=32
            result.append(start)
        return result

    def fix_opening(self,units):
        """Publish one immutable boundary before writing any blocks, even across sessions."""
        if not self.plan.exists():
            if self.cue_blocks:
                value=' '.join(map(str,self._phrase_ends(units)))
            else:
                value=str(min(7,max(3,math.ceil(units[0]['end_s']+1))) if units else 5)
            with NamedTemporaryFile(dir=self.plan.parent,delete=False) as tmp:
                tmp.write(value.encode('ascii'))
            try:
                os.link(tmp.name,self.plan)
            except FileExistsError:
                pass
            finally:
                os.unlink(tmp.name)
        self._read_plan()

    def index(self,seconds):
        seconds=max(0.,seconds)
        if self.cue_blocks:
            if seconds < 32:return bisect_right(self.boundaries,seconds)-1
            return len(self.boundaries)-1+int((seconds-32)//16)
        if self.adaptive:
            if seconds<self.first:return 0
            if seconds<10:return 1
            if seconds<16:return 2
            return 2+int(seconds//16)
        if self.split and seconds<16:return int(seconds//8)
        return int(seconds//16)+int(self.split)

    def start(self,index):
        if self.cue_blocks:
            if index < len(self.boundaries):return self.boundaries[index]
            return 32+(index-len(self.boundaries)+1)*16
        if self.adaptive:return (0,self.first,10)[index] if index<3 else (index-2)*16
        if self.split:return min(index,2)*8+max(0,index-2)*16
        return index*16

    def covering(self,left,right):
        if right<=left:return range(0)
        return range(self.index(left),self.index(math.nextafter(right,-math.inf))+1)
