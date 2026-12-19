"""Video-only terminal mode; each pixel is a filled terminal background cell."""
from itertools import groupby
import os
from pathlib import Path
import select
import shutil
import sys
import termios
import tty

from .split import DEFAULT, Video

SW, SH = 160, 120
BG = ("\x1b[48;5;16m","\x1b[48;5;231m")

class FullVideo(Video):
    width, height = SW, SH

    def make_frame(self, data):
        return data

def sample(data, cols, rows, fit):
    # In common terminal fonts a cell is close to twice as tall as it is wide.
    sx, sy = cols/SW, (rows*2)/SH
    scale = min(sx,sy) if fit else max(sx,sy)
    xs = [int((x+.5-cols/2)/scale+SW/2) if abs(x+.5-cols/2)<SW*scale/2 else -1
          for x in range(cols)]
    ys = [int((2*y+1-rows)/scale+SH/2) if abs(2*y+1-rows)<SH*scale/2 else -1
          for y in range(rows)]
    return [bytes(data[y*SW+x] if 0<=x<SW else 0 for x in xs) if 0<=y<SH else bytes(cols) for y in ys]

def paint(rows):
    text=[]
    for y,row in enumerate(rows,1):
        text.append(f"\x1b[{y};1H")
        for color, run in groupby(row,lambda level:level>=128):
            text.append(BG[color])
            text.append(" "*sum(1 for _ in run))
    return "".join(text)

def main(file=None,fit=False):
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM") in (None,"dumb"):
        print("video 모드는 인터랙티브 터미널에서 실행해 주세요.")
        return 2
    v=FullVideo(Path(file).expanduser() if file else DEFAULT)
    v.start()
    if v.process is None:
        print(v.label)
        return 2
    fd=sys.stdin.fileno()
    old=termios.tcgetattr(fd)
    last=None
    pw=ph=0
    result=0
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[48;5;16m\x1b[2J")
        sys.stdout.flush()
        while True:
            if select.select([fd],[],[],.04)[0] and os.read(fd,1) in {b"q",b"Q",b"\x1b",b"",b"\x04"}:
                break
            cols,rows=shutil.get_terminal_size()
            current=v.latest
            if current is not None and (current is not last or (cols,rows)!=(pw,ph)):
                sys.stdout.write(paint(sample(current,cols,rows,fit)))
                sys.stdout.flush()
                last,pw,ph=current,cols,rows
            if v.process.poll() is not None:
                result=0 if last is not None and v.process.returncode==0 else 2
                break
    except KeyboardInterrupt:
        result=130
    finally:
        try:
            v.stop()
        finally:
            termios.tcsetattr(fd,termios.TCSADRAIN,old)
            sys.stdout.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
    if result==2:
        print("영상을 읽지 못했어요.")
    return result
