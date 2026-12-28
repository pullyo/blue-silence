import errno
import fcntl
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import tempfile
import termios
import time
import unittest

from ownerchef.setup_wizard import load_settings


class FirstLaunchLanguageTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state=Path(temp.name)/'state'
        self.cli=Path(__file__).resolve().parents[1]/'blusil'

    def start(self, *args):
        self.master,slave=pty.openpty()
        fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack('HHHH',26,88,0,0))
        env=dict(os.environ,TERM='xterm-256color',NO_COLOR='1',OWNER_CHEF_NO_MOTION='1')
        env.pop('OWNER_CHEF_BANNER',None)
        self.proc=subprocess.Popen([str(self.cli),'--state',str(self.state),*args],
                                   stdin=slave,stdout=slave,stderr=slave,env=env)
        os.close(slave)
        self.addCleanup(os.close,self.master)
        proc=self.proc
        def stop():
            if proc.poll() is None:proc.kill()
            proc.wait(timeout=5)
        self.addCleanup(stop)
        self.buf=bytearray()

    def wait(self,text):
        t=text.encode()
        deadline=time.monotonic()+5
        while t not in self.buf and time.monotonic()<deadline:
            if select.select([self.master],[],[],.1)[0]:
                try:self.buf.extend(os.read(self.master,65536))
                except OSError as e:
                    if e.errno==errno.EIO:break
                    raise
        self.assertIn(t,self.buf,self.buf.decode('utf-8','replace')[-1500:])

    def send(self,data):
        self.buf.clear();os.write(self.master,data)

    def test_first_launch_english_and_relaunch_preserve_choice(self):
        self.start()
        self.wait('Select your language')
        self.wait('❯ English')
        self.assertFalse(self.state.exists())
        self.send(b'\r')
        self.wait('❯ Model folder');self.send(b'\n')
        self.wait('❯ Python path');self.send(b'\n')
        for step in ('03 / 09','04 / 09','05 / 09','06 / 09'):
            self.wait(step);self.wait('Enter select');self.send(b'\r')
        self.wait('❯ Git project path');self.send(b'\n')
        self.wait('08 / 09');self.wait('Enter select');self.send(b'\r')
        self.wait('❯ Type YES to save')
        self.assertFalse(self.state.exists())
        self.send(b'YES\n')
        self.wait('blusil ❯')
        self.assertEqual(load_settings(self.state)['language'],'en')
        self.assertIn(b'Ask for work in natural language',self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)
        self.start()
        self.wait('blusil ❯')
        self.assertNotIn(b'Select your language',self.buf)
        self.assertIn(b'Ask for work in natural language',self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)

    def test_cancel_language_does_not_save_or_launch_console(self):
        self.start('setup')
        self.wait('Select your language')
        self.wait('English')
        self.send(b'\x1b')
        self.assertEqual(self.proc.wait(timeout=5),0)
        self.assertFalse(self.state.exists())

    def test_korean_can_be_selected_and_quit_is_non_mutating(self):
        self.start('setup')
        self.wait('❯ English')
        self.wait('한국어 (Korean)')
        self.send(b'\x1b[B')
        self.wait('❯ 한국어 (Korean)')
        self.send(b'\r')
        self.wait('01 / 09')
        self.wait('❯ 모델 폴더')
        self.send(b'quit\n')
        self.wait('기존 설정 유지')
        self.assertEqual(self.proc.wait(timeout=5),0)
        self.assertFalse(self.state.exists())

    def test_japanese_select_save_and_relaunch(self):
        self.start()
        self.wait('Select your language')
        self.wait('日本語 (Japanese)')
        self.assertNotIn(b'Simplified',self.buf)
        self.send(b'\x1b[B')
        self.wait('❯ 한국어 (Korean)')
        self.send(b'\x1b[B')
        self.wait('❯ 日本語 (Japanese)')
        self.send(b'\r')
        self.wait('❯ モデルフォルダー');self.send(b'\n')
        self.wait('❯ Python パス');self.send(b'\n')
        for step in ('03 / 09','04 / 09','05 / 09','06 / 09'):
            self.wait(step);self.wait('Enter 決定');self.send(b'\r')
        self.wait('❯ Git プロジェクトのパス');self.send(b'\n')
        self.wait('08 / 09');self.wait('Enter 決定');self.send(b'\r')
        self.wait('❯ 保存するには YES と入力')
        self.assertFalse(self.state.exists())
        self.send(b'YES\n');self.wait('blusil ❯')
        self.assertEqual(load_settings(self.state)['language'],'ja')
        self.assertIn('自然な言葉で作業を依頼してください。'.encode(),self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)
        self.start();self.wait('blusil ❯')
        self.assertNotIn(b'Select your language',self.buf)
        self.assertIn('自然な言葉で作業を依頼してください。'.encode(),self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)

    def test_language_catalogs_cover_the_same_ui_messages(self):
        from ownerchef.visual.setup_language import EN, JA, ZH_TW, ES, FR, PT_BR, LANGUAGE_OPTIONS, translate
        self.assertEqual(set(EN),set(JA))
        self.assertEqual(set(EN),set(ZH_TW))
        for catalog in (ES,FR,PT_BR):self.assertEqual(set(EN),set(catalog))
        self.assertEqual([code for code,_ in LANGUAGE_OPTIONS],['en','ko','ja','zh-TW','es','fr','pt-BR'])
        self.assertEqual(translate('ja','모델 폴더'),'モデルフォルダー')
        self.assertEqual(translate('ko','모델 폴더'),'모델 폴더')

    def test_taiwan_traditional_selection_save_and_relaunch(self):
        self.start()
        self.wait('Select your language')
        self.wait('繁體中文 (Taiwan)')
        self.assertNotIn(b'Simplified',self.buf)
        self.send(b'\x1b[B');self.wait('❯ 한국어 (Korean)')
        self.send(b'\x1b[B');self.wait('❯ 日本語 (Japanese)')
        self.send(b'\x1b[B');self.wait('❯ 繁體中文 (Taiwan)')
        self.send(b'\r')
        self.wait('❯ 模型資料夾');self.send(b'\n')
        self.wait('❯ Python 路徑');self.send(b'\n')
        for step in ('03 / 09','04 / 09','05 / 09','06 / 09'):
            self.wait(step);self.wait('Enter 確認');self.send(b'\r')
        self.wait('❯ Git 專案路徑');self.send(b'\n')
        self.wait('08 / 09');self.wait('Enter 確認');self.send(b'\r')
        self.wait('❯ 輸入 YES 儲存')
        self.assertFalse(self.state.exists())
        self.send(b'YES\n');self.wait('blusil ❯')
        self.assertEqual(load_settings(self.state)['language'],'zh-TW')
        self.assertIn('請用自然語言提出工作需求。'.encode(),self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)
        self.start();self.wait('blusil ❯')
        self.assertNotIn(b'Select your language',self.buf)
        self.assertIn('請用自然語言提出工作需求。'.encode(),self.buf)
        self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)

    def test_new_latin_languages_can_be_saved_and_reopened(self):
        variants=(
            ('es','Español (Spanish)','Carpeta de modelos','Ruta de Python','Enter seleccionar','Ruta del proyecto Git','Escriba YES para guardar','Solicite trabajo en lenguaje natural.'),
            ('fr','Français (French)','Dossier des modèles','Chemin Python','Entrée valider','Chemin du projet Git','Saisissez YES pour enregistrer','Demandez un travail en langage naturel.'),
            ('pt-BR','Português (Brazil)','Pasta de modelos','Caminho do Python','Enter selecionar','Caminho do projeto Git','Digite YES para salvar','Solicite tarefas em linguagem natural.'),
        )
        for index,(code,label,folder,python,enter,project,save,welcome) in enumerate(variants,4):
            with self.subTest(language=code):
                self.state=self.state.parent/('state-'+code)
                self.start();self.wait('Português (Brazil)')
                for name in ('한국어 (Korean)','日本語 (Japanese)','繁體中文 (Taiwan)','Español (Spanish)','Français (French)','Português (Brazil)')[:index]:
                    self.send(b'\x1b[B');self.wait('❯ '+name)
                self.send(b'\r')
                self.wait('❯ '+folder);self.send(b'\n')
                self.wait('❯ '+python);self.send(b'\n')
                for step in ('03 / 09','04 / 09','05 / 09','06 / 09'):
                    self.wait(step);self.wait(enter);self.send(b'\r')
                self.wait('❯ '+project);self.send(b'\n')
                self.wait('08 / 09');self.wait(enter);self.send(b'\r')
                self.wait('❯ '+save);self.assertFalse(self.state.exists())
                self.send(b'YES\n');self.wait('blusil ❯')
                self.assertEqual(load_settings(self.state)['language'],code)
                self.assertIn(welcome.encode(),self.buf)
                self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)
                self.start();self.wait('blusil ❯')
                self.assertIn(welcome.encode(),self.buf)
                self.assertNotIn(b'Select your language',self.buf)
                self.send(b'/exit\n');self.assertEqual(self.proc.wait(timeout=5),0)
