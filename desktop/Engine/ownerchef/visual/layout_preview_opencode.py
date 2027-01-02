from ownerchef.visual import mascot
import re
import pathlib
W,H=100,25
B=(19,22,29); SURF=(32,38,49); ACC=(111,177,246); TEXT=(230,235,243); MUT=(147,158,177); DIM=(104,119,143); GREEN=(124,200,162)
def s(t,fg=TEXT,bg=None,bold=False):
 p=['1'] if bold else []
 p+=['38','2',*map(str,fg)]
 if bg:p+=['48','2',*map(str,bg)]
 return '\x1b['+';'.join(p)+'m'+t+'\x1b[0m'
def plain(t):return re.sub(r'\x1b\[[0-9;]*m','',t)
def center(t): return ' '*max(0,(W-len(plain(t)))//2)+t
L=11; C=78
def lane(t):return ' '*L+t
def composer(t='',fg=TEXT,bold=False):
 assert len(t)<=C-3
 return lane(s('▊',ACC,SURF)+s('  '+t+' '*(C-3-len(t)),fg,SURF,bold))
def composer_mixed(parts):
 n=sum(len(t) for t,_,_ in parts)
 return lane(s('▊',ACC,SURF)+s('  ',TEXT,SURF)+''.join(s(t,f,SURF,b) for t,f,b in parts)+s(' '*(C-3-n),TEXT,SURF))
head=s('Blue SILENCE',ACC,bold=True)+'  '+s('v0.1',DIM)
rows=['  '+head,'','']
sprite=mascot.terminal_rows(compact=True,state='idle')
rows.extend(center(r) for r in sprite)
rows += [center(s('Your work. Scoped and verified.',TEXT,bold=True)),
         center(s('Plan, delegate, and verify without losing control.',MUT)),
         '',
         lane(s('GET STARTED',DIM,bold=True)),
         lane(s('/setup',ACC)+'  '+s('Connect a model',MUT)+'       '+s('/demo',ACC)+'  '+s('Try a verified run',MUT)),
         '',
         composer(''),
         composer('Ask anything, or describe a task...',MUT),
         composer(''),
         composer_mixed([('Plan',ACC,True),('  /  ',DIM,False),('No model selected',MUT,False),('     ',MUT,False),('Read-only',GREEN,False)]),
         '',
         lane(s('Enter',TEXT,bold=True)+' send   '+s('Ctrl+P',TEXT,bold=True)+' commands   '+s('/setup',TEXT,bold=True)+' configure'),
         '',
         '',
         '',
         '  '+s('●',GREEN)+' '+s('Ready',MUT)+' '* (W-25)+s('Plan only',ACC)]
rows=rows[:H]
assert all(len(plain(a))<=W for a in rows)
out=pathlib.Path('/tmp/blusil-layout-preview-20261229/start-opencode-reference.ansi')
out.write_text('\n'.join(rows)+'\n')
if __name__=='__main__': print('\n'.join(rows))
