"""Exercise the actual setup screen using a POSIX pseudoterminal."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

from ownerchef.setup_wizard import load_settings


class SetupMenuPTYTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name).resolve()
        self.state=root/'state'
        models=root/'models'
        for name in ('Saku-27B-4bit','Saku-35B-4bit','Gemma-26B',*(f'Z-Model-{i:02d}' for i in range(12))):
            model=models/name
            model.mkdir(parents=True)
            (model/'config.json').write_text('{}')
            (model/'tokenizer_config.json').write_text('{}')
            (model/'weights.safetensors').write_bytes(b'fixture')
        self.gemma=str(models/'Gemma-26B')
        self.future=str(models/'Saku-35B-4bit')
        legacy={'python':sys.executable,'model':self.gemma}
        self.master,slave=pty.openpty()
        self.addCleanup(os.close,self.master)
        fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',18,76,0,0))
        self.proc=subprocess.Popen([sys.executable,'-B','-c',
            'from ownerchef.setup_wizard import run_wizard;import sys,json;run_wizard(sys.argv[1],legacy=json.loads(sys.argv[2]))',
            str(self.state),json.dumps(legacy)],stdin=slave,stdout=slave,stderr=slave,
            env=dict(os.environ,TERM='xterm-256color',NO_COLOR='1'))
        os.close(slave)
        self.addCleanup(self.stop)
        self.buf=bytearray()
        self.wait_for('❯ 모델 폴더')
        self.send(b'\n')
        self.wait_for('❯ Python 경로')
        self.send(b'\n')

    def stop(self):
        if self.proc.poll() is None:self.proc.kill()
        self.proc.wait(timeout=5)

    def send(self,data):
        self.buf.clear()
        os.write(self.master,data)

    def wait_for(self,s):
        deadline=time.monotonic()+5
        target=s.encode()
        while target not in self.buf and time.monotonic()<deadline:
            if select.select([self.master],[],[],0.1)[0]:
                try:self.buf.extend(os.read(self.master,65536))
                except OSError as exc:
                    if exc.errno==errno.EIO:break
                    raise
        self.assertIn(target,self.buf,self.buf.decode('utf-8','replace')[-1500:])

    def test_arrow_selects_role_and_policy_then_explicit_save(self):
        self.wait_for('↑↓ 선택')
        self.send(b'\x1b[B')
        self.wait_for('❯ Saku-27B-4bit')
        self.send(b'\x1b[B')
        self.wait_for('❯ Saku-35B-4bit')
        self.send(b'\r')
        for step in ('04 / 09','05 / 09','06 / 09'):
            self.wait_for(step)
            self.wait_for('↑↓ 선택')
            self.send(b'\r')
        self.wait_for('❯ Git 프로젝트 경로')
        self.send(b'\n')
        self.wait_for('08 / 09')
        self.wait_for('↑↓ 선택')
        self.send(b'\x1b[B')
        self.wait_for('❯ 계획만')
        self.send(b'\r')
        self.wait_for('❯ 설정을 저장하려면 YES')
        self.assertFalse(self.state.exists())
        self.send(b'YES\n')
        self.wait_for('저장 완료')
        self.assertEqual(self.proc.wait(timeout=5),0)
        cfg=load_settings(self.state)
        self.assertEqual(cfg['models']['chat']['model'],self.future)
        self.assertEqual(cfg['project_policy'],'plan-only')

    def test_escape_cancels_and_restores_without_saving(self):
        self.wait_for('↑↓ 선택')
        self.send(b'\x1b')
        self.wait_for('기존 설정 유지')
        self.assertIn(b'\x1b[?1049l',self.buf)
        self.assertEqual(self.proc.wait(timeout=5),0)
        self.assertFalse(self.state.exists())

    def test_scroll_keeps_the_selected_option_visible(self):
        self.wait_for('↑↓ 선택')
        self.send(b'\r')
        self.wait_for('04 / 09')
        self.wait_for('↑↓ 선택')
        for i in range(12):
            self.send(b'\x1b[B')
            self.wait_for(f'{i+2} / 21')
        self.assertIn('❯ Z-Model-09'.encode(),self.buf)
        self.send(b'\x1b')
        self.wait_for('기존 설정 유지')
        self.assertFalse(self.state.exists())
