"""Map playback time to separated source files, including existing 16-second caches."""
import math
import os
from tempfile import NamedTemporaryFile


class SceneLayout:
    def __init__(self,folder):
        self.split=folder.parent.name.endswith('-opening8')
        self.adaptive=folder.parent.name.endswith('-opening-cue')
        self.plan=folder/'opening-seconds'
        self.first=int(self.plan.read_text('ascii')) if self.adaptive and self.plan.is_file() else 5

    def fix_opening(self,units):
        """Publish one immutable boundary before writing any blocks, even across sessions."""
        if not self.plan.exists():
            seconds=min(7,max(3,math.ceil(units[0]['end_s']+1))) if units else 5
            with NamedTemporaryFile(dir=self.plan.parent,delete=False) as tmp:
                tmp.write(str(seconds).encode('ascii'))
            try:
                os.link(tmp.name,self.plan)
            except FileExistsError:
                pass
            finally:
                os.unlink(tmp.name)
        self.first=int(self.plan.read_text('ascii'))

    def index(self,seconds):
        seconds=max(0.,seconds)
        if self.adaptive:
            if seconds<self.first:return 0
            if seconds<10:return 1
            if seconds<16:return 2
            return 2+int(seconds//16)
        if self.split and seconds<16:return int(seconds//8)
        return int(seconds//16)+int(self.split)

    def start(self,index):
        if self.adaptive:return (0,self.first,10)[index] if index<3 else (index-2)*16
        if self.split:return min(index,2)*8+max(0,index-2)*16
        return index*16

    def covering(self,left,right):
        if right<=left:return range(0)
        return range(self.index(left),self.index(math.nextafter(right,-math.inf))+1)
