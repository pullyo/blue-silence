"""Split console: local silent video and the existing trusted task controller."""
import curses
from collections import deque
import os
from pathlib import Path
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import unicodedata

from .. import console
from . import ui

W, H, FPS = 48, 36, 12
DEFAULT = Path.home()/".local/share/owner-chef/bad-apple.mp4"

def layout(cols, rows):
    return min(W+4, cols//2) if cols >= 78 and rows >= 18 else 0

def frame_rows(data, width=W, height=H):
    if height % 2 or len(data) != width * height:
        raise ValueError("invalid monochrome frame")
    marks = " ▄▀█"
    return ["".join(marks[2*(data[y*width+x]>=128)+(data[(y+1)*width+x]>=128)]
                    for x in range(width)) for y in range(0,height,2)]

class Video:
    width, height = W, H

    def __init__(self, file):
        self.file = Path(file).expanduser()
        self.process = None
        self.latest = None
        self.label = "Ready"

    def start(self):
        self.stop()
        self.latest = None
        ffmpeg = shutil.which("ffmpeg") or next((str(x) for x in
            (Path("/opt/homebrew/bin/ffmpeg"),Path("/usr/local/bin/ffmpeg")) if x.is_file()),None)
        if not ffmpeg:
            self.label = "FFmpeg not found"; return
        if not self.file.is_file() or self.file.suffix.lower() not in {".mp4",".m4v",".mov"}:
            self.label = "Local MP4 not found"; return
        try:
            proc = subprocess.Popen([ffmpeg,"-nostdin","-hide_banner","-loglevel","error",
                "-protocol_whitelist","file,pipe","-re","-f","mov","-i",str(self.file.resolve()),
                "-map","0:v:0","-an","-sn","-dn","-vf",f"fps={FPS},scale={self.width}:{self.height}:flags=area,format=gray",
                "-pix_fmt","gray","-f","rawvideo","pipe:1"],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        except OSError:
            self.label = "Could not open video"; return
        self.process = proc
        self.label = "Loading..."
        threading.Thread(target=self.decode,args=(proc,),daemon=True).start()

    def make_frame(self, data):
        return frame_rows(data,self.width,self.height)

    def decode(self, proc):
        n=0
        size=self.width*self.height
        try:
            with proc.stdout as pipe:
                while self.process is proc:
                    data=pipe.read(size)
                    if len(data)!=size: break
                    n+=1
                    if self.process is not proc: break
                    self.latest=self.make_frame(data)
                    sec=n//FPS
                    self.label=f"{sec//60:02}:{sec%60:02}  /  MUTED"
        finally:
            code=proc.wait()
            if self.process is proc:
                self.label="Ended  /  /video to replay" if code==0 and n else "Video could not be decoded"

    def stop(self):
        proc=self.process
        self.process=None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=.7)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.label="Stopped  /  /video to play"

def width(text):
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)

def trim(text, limit, left=False):
    out=[]
    used=0
    for ch in (reversed(text) if left else text):
        n=width(ch)
        if used+n>limit: break
        used+=n
        out.append(ch)
    return "".join(reversed(out) if left else out)

class BufferedBoard(console.ConsoleBoard):
    def __init__(self, events):
        self.events=events
        self.color=False

    def line(self, text=""):
        self.events.put(text)

    progress=line

def screen(stdscr, state, video_path):
    stdscr.timeout(75)
    stdscr.keypad(True)
    try:
        curses.curs_set(1)
    except curses.error:
        pass
    video=Video(video_path)
    video.start()
    logs=deque(["/demo 모의 작업   /status 최근 작업","/video 재생   /stop 정지   /exit 종료"],maxlen=200)
    events=queue.Queue()
    board=BufferedBoard(events)
    entry=""
    job=None
    history=[]
    position=0
    def submit(command,arg):
        if command=="/demo":
            console.demo(state,board)
        else:
            ui.action(state,board,command[1:],arg)
    def add(y,x,s,attr=0):
        rows,cols=stdscr.getmaxyx()
        if 0<=y<rows and 0<=x<cols-1:
            try:
                stdscr.addstr(y,x,trim(s,cols-x-1),attr)
            except curses.error:
                pass
    try:
        while True:
            while True:
                try: logs.append(events.get_nowait())
                except queue.Empty: break
            rows,cols=stdscr.getmaxyx()
            left=layout(cols,rows)
            stdscr.erase()
            if left:
                for y in range(rows-1): add(y,left,"│",curses.A_DIM)
                add(1,2,"BAD APPLE!!",curses.A_BOLD)
                add(2,2,trim(video.label,left-3),curses.A_DIM)
                image=video.latest or []
                # Preserve center geometry on smaller wide terminals.
                nh=min(max(0,rows-5),len(image))
                nw=min(W,left-4)
                source_top=max(0,(len(image)-nh)//2)
                source_x=(W-nw)//2
                for y,line in enumerate(image[source_top:source_top+nh],4):
                    add(y,2,line[source_x:source_x+nw])
            x=left+2
            add(1,x,"BLUE SILENCE",curses.A_BOLD)
            if not left: add(2,x,"창을 넓히면 왼쪽에 영상이 표시돼요.",curses.A_DIM)
            for i,line in enumerate(list(logs)[-max(1,rows-6):],3):
                add(i,x,line)
            prefix="blusil ❯ "
            tail=trim(entry,max(0,cols-x-width(prefix)-2),left=True)
            add(rows-2,x,prefix+tail,curses.A_BOLD)
            try:
                stdscr.move(rows-2,min(cols-1,x+width(prefix+tail)))
            except curses.error:
                pass
            stdscr.refresh()
            try:
                key=stdscr.get_wch()
            except curses.error:
                continue
            if key in ("\n","\r",curses.KEY_ENTER):
                raw,entry=entry.strip(),""
                if not raw: continue
                history=(history+[raw])[-80:]; position=len(history)
                logs.append(prefix+ui.visible(raw))
                try: cmd,*args=shlex.split(raw)
                except ValueError:
                    logs.append("따옴표를 닫았는지 확인해 주세요.");continue
                if cmd in {"/video","/stop"} and not args:
                    (video.start if cmd=="/video" else video.stop)()
                    continue
                rule=console.COMMANDS.get(cmd)
                if not rule or not rule[2]<=len(args)<=rule[3]:
                    logs.append("사용 가능한 명령은 /help에 있어요.");continue
                if cmd=="/exit":
                    if job and job.is_alive():
                        logs.append("작업이 끝난 후 종료해 주세요.");continue
                    return 0
                if cmd=="/help":
                    logs.extend(f"{name}{data[0]}  {data[1]}" for name,data in console.COMMANDS.items())
                    logs.extend(["/video 처음부터 영상 재생","/stop 영상 정지"])
                    continue
                if job and job.is_alive():
                    logs.append("현재 작업이 끝날 때까지 기다려 주세요.");continue
                job=threading.Thread(target=submit,args=(cmd,args[0] if args else None),daemon=True)
                job.start()
            elif key in (curses.KEY_BACKSPACE,"\b","\x7f"):
                entry=entry[:-1]
            elif key==curses.KEY_UP and history:
                position=max(0,position-1);entry=history[position]
            elif key==curses.KEY_DOWN and history:
                position=min(len(history),position+1);entry=history[position] if position<len(history) else ""
            elif key=="\x04" and not entry and not (job and job.is_alive()):
                return 0
            elif isinstance(key,str) and key.isprintable() and len(entry)<4096:
                entry+=key
    finally:
        video.stop()

def main(state,video):
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM") in (None,"dumb"):
        print("split 모드는 인터랙티브 터미널에서 실행해 주세요.")
        return 2
    return curses.wrapper(screen,state,video or DEFAULT)
