"""Read-only CLI presentation for the initial setup wizard.

Only interactive setup uses a temporary terminal screen; the caller owns decisions.
"""
import os
from pathlib import Path
import select
import shutil
import sys
import termios
import tty
import unicodedata
from .route import width_of,paint
from .setup_language import translate


def _safe(value):
    return ''.join('?' if unicodedata.category(c).startswith('C') else c for c in str(value))


def _wrap(value,width):
    text=_safe(value)
    cells=0;line=''
    for char in text:
        size=width_of(char)
        if line and cells+size>width:
            yield line
            line='';cells=0
        line+=char;cells+=size
    if line or not text:yield line


def _menu_key(fd):
    first=os.read(fd,1)
    if first in (b'',b'\x04'):return 'cancel'
    if first in (b'\r',b'\n'):return 'enter'
    if first!=b'\x1b':return None
    if not select.select([fd],[],[],0.10)[0]:return 'cancel'
    second=os.read(fd,1)
    if second not in (b'[',b'O'):return None
    tail=b''
    for _ in range(16):
        if not select.select([fd],[],[],0.10)[0]:return None
        item=os.read(fd,1)
        if not item:return 'cancel'
        tail+=item
        if b'@'<=item<=b'~':break
    return {b'A':'up',b'B':'down'}.get(tail)


class SetupView:
    BLUE='94'
    CYAN='96'
    DIM='2'
    WHITE='1;37'
    GREEN='32'
    AMBER='33'

    def __init__(self,say=print,*,width=None,height=None,color=None,interactive=False):
        self.say=say
        self.interactive=interactive
        self.language='ko'
        self._active=False
        self._fixed_width=width
        self._fixed_height=height
        self._page_rows=0
        self._resize()
        self.color=(sys.stdout.isatty() and os.environ.get('TERM') not in (None,'dumb')
                    and 'NO_COLOR' not in os.environ) if color is None else color

    def tr(self,text):
        return translate(self.language,text)

    def _resize(self):
        size=shutil.get_terminal_size((80,24))
        self.width=max(28,min(132,self._fixed_width or size.columns))
        self.height=max(1,self._fixed_height or size.lines)

    @property
    def roomy(self):
        return self.interactive and self.width>=64 and self.height>=22

    def _emit(self,text=''):
        self.say(text)
        self._page_rows+=1

    def gap(self):
        if self.roomy:self._emit()

    def line(self,value='',*,prefix='  ',continuation='  ',tone=None):
        text=_safe(value)
        # Use the same available width on first and continued lines.
        available=self.width-max(width_of(prefix),width_of(continuation))
        for i,part in enumerate(_wrap(text,max(1,available))):
            before=prefix if i==0 else continuation
            self._emit(before+paint(part,tone,self.color))

    def rule(self):
        self.line('─'*(self.width-4),tone=self.DIM)

    def begin(self):
        if self.interactive and not self._active:
            self._active=True
            self.say('\x1b[?1049h')

    def end(self):
        if self._active:
            self._active=False
            self.say('\x1b[?1049l')

    def header(self,*,menu=False):
        if self.color and self.width>=76 and self.height>=22:
            from .startup import brand_rows
            for row in brand_rows(self.width):self._emit(row)
            self.line('SETUP',tone=self.BLUE)
        else:
            self.line('BLUE SILENCE / v0.1 / SETUP',tone=self.BLUE)
        self.line(self.tr('↑↓ 선택  ·  Enter 확인  ·  Esc 취소' if menu else 'Enter 기본값  ·  quit 취소'),tone=self.DIM)

    def stage(self,n,title,*,menu=False):
        self._resize()
        self._page_rows=1
        if self._active:
            self.say('\x1b[2J\x1b[H')
        else:
            self.say('')
        self.gap()
        self.header(menu=menu)
        self.gap()
        self.rule()
        self.gap()
        self.line(f'{n:02d} / 09   {self.tr(title)}' if n else title,tone=self.WHITE)
        if n:self.line(' '.join('●' if i<n else '◉' if i==n else '○' for i in range(1,10)),tone=self.CYAN)
        self.gap()

    @property
    def can_choose(self):
        return (self._active and sys.stdin.isatty() and sys.stdout.isatty()
                and os.environ.get('TERM') not in (None,'dumb')
                and shutil.get_terminal_size((80,24)).lines>=10)

    def choose(self,step,title,options,default,description=''):
        """A focused, scrollable single-choice menu; only Enter commits a choice."""
        fd=sys.stdin.fileno()
        original=termios.tcgetattr(fd)
        index=next(i for i,(key,_) in enumerate(options) if key==default)
        try:
            tty.setcbreak(fd,termios.TCSANOW)
            while True:
                self.stage(step,title,menu=True)
                if description:self.line(description,tone=self.DIM)
                self._emit()
                # Account for actual wrapped header rows and reserve space for
                # the scroll position and the final terminal row.
                limit=max(1,self.height-self._page_rows-2)
                start=min(max(0,index-limit+1),max(0,len(options)-limit))
                for i in range(start,min(start+limit,len(options))):
                    key,label=options[i]
                    label=_safe(label)
                    if key==default:label+='  · '+self.tr('기본값')
                    # Keep each option to a single display row so the focused
                    # item is always visible even with many installed models.
                    width=max(1,self.width-8)
                    if width_of(label)>width:
                        label=next(_wrap(label,width-1))+'…'
                    self.line(label,prefix='  ❯ ' if i==index else '    ',
                              tone=self.CYAN if i==index else None)
                if len(options)>limit:
                    self.line(f'{index+1} / {len(options)}  ·  '+self.tr('위아래로 이동'),tone=self.DIM)
                sys.stdout.flush()
                key=_menu_key(fd)
                if key=='up':index=(index-1)%len(options)
                elif key=='down':index=(index+1)%len(options)
                elif key=='enter':return options[index][0]
                elif key=='cancel':return None
        finally:
            termios.tcsetattr(fd,termios.TCSANOW,original)

    def default_path(self,label,path):
        self.line(self.tr(label),tone=self.DIM)
        if path:
            self.line(path,prefix='    ',continuation='    ')
        else:self.line(self.tr('미지정'),prefix='    ',tone=self.DIM)

    def prompt(self,label,default=None):
        if self.roomy and self._page_rows+5<self.height:
            self.gap()
            self.rule()
            self.gap()
        hint=f' [{self.tr(str(default))}]' if default is not None else ''
        text=_safe(self.tr(label)+hint+': ')
        if width_of(text)+4>self.width:
            self.line(text,tone=self.WHITE)
            return '  '+paint('❯ ',self.CYAN,self.color)
        return '  '+paint('❯ ',self.CYAN,self.color)+text

    def model(self,index,name,tag=''):
        text=name+('  · '+self.tr(tag) if tag else '')
        self.line(text,prefix=f'  {index:02d}  ',continuation='      ',
                  tone=self.WHITE if tag else None)

    def providers(self):
        self.say('')
        self.line('기타 연결 방식',tone=self.DIM)
        for key,label in (('m','로컬 모델 경로 직접 입력'),
                          ('c','Codex CLI  ·  연결 준비'),
                          ('l','Claude Code  ·  연결 준비'),
                          ('a','API  ·  연결 준비'),
                          ('0','사용 안 함')):
            self.line(label,prefix=f'   {key}  ',continuation='      ')

    def selected(self,label,row):
        backend=row['backend']
        if backend=='local':
            mark='◆';name=Path(row['model']).name;tag='선택됨';tone=self.CYAN
        elif backend=='codex-sol':
            mark='◆';name='Codex · GPT-6.2 Sol · medium';tag='';tone=self.AMBER
        elif backend=='disabled':
            mark='○';name='사용 안 함';tag='';tone=self.DIM
        else:
            mark='○';name={'codex-cli':'Codex CLI','claude-cli':'Claude Code','api':'API'}.get(backend,backend)
            tag='연결 준비';tone=self.AMBER
        self.line(self.tr(label)+'  ·  '+(name if backend=='local' else self.tr(name))+('  ['+self.tr(tag)+']' if tag else ''),
                  prefix='  '+mark+' ',continuation='    ',tone=tone)

    def review(self):
        self.stage(9,'저장 전 확인')
        self.line(self.tr('아래 설정은 아직 적용되지 않았습니다.'),tone=self.DIM)
        self.gap()

    def result(self,*,saved):
        self.end()
        self.say('')
        if saved:
            self.line('✓ '+self.tr('저장 완료 · 모델 연결은 실제 요청 때 검증'),tone=self.GREEN)
        else:
            self.line('× '+self.tr('취소 · 기존 설정 유지'),tone=self.AMBER)
        self.rule()
