import unittest
from ownerchef.visual.setup import SetupView
from ownerchef.visual.route import width_of


class SetupVisualTests(unittest.TestCase):
    def test_sections_follow_actual_step_and_no_fake_completion(self):
        lines=[]
        v=SetupView(lines.append,width=80,color=False)
        v.header()
        v.stage(1,'실행 환경')
        v.stage(2,'작업별 모델')
        v.model(1,'Saku-27B-4bit','대화 추천')
        v.selected('기본 대화',{'backend':'local','model':'/tmp/Saku-27B-4bit'})
        v.selected('코딩',{'backend':'codex-cli','status':'pending-adapter'})
        v.review()
        v.result(saved=False)
        s='\n'.join(lines)
        self.assertIn('BLUE SILENCE',s)
        self.assertIn('01 / 09',s)
        self.assertIn('02 / 09',s)
        self.assertIn('대화 추천',s)
        self.assertIn('연결 준비',s)
        self.assertIn('취소',s)
        self.assertNotIn('\x1b',s)
        self.assertNotIn('검증 완료',s)

    def test_compact_layout_wraps_without_losing_long_model_path(self):
        lines=[]
        v=SetupView(lines.append,width=36,color=False)
        v.header()
        v.stage(2,'작업별 모델 설정')
        name='gemma-4-26B-A4B-it-QAT-MLX-4bit-very-long-name'
        v.model(5,name,'전문 추천')
        path='/Volumes/Samsung 970 EVO Plus/another/long/dir/model'
        v.default_path('모델 폴더',path)
        v.selected('코딩·프로젝트',{'backend':'local','model':path})
        self.assertTrue(all(width_of(line)<=36 for line in lines),lines)
        text=''.join(line.strip() for line in lines)
        self.assertIn(name,text)
        self.assertIn('/Volumes/Samsung970EVOPlus/another/long/dir/model',text.replace(' ',''))

    def test_color_only_uses_fixed_escape_styles_not_untrusted_controls(self):
        lines=[]
        v=SetupView(lines.append,width=80,color=True)
        v.header()
        v.model(1,'name\x1b[2Junsafe','대화 추천')
        s='\n'.join(lines)
        self.assertIn('\x1b[',s)
        self.assertNotIn('\x1b[2J',s)
        self.assertIn('unsafe',s)

    def test_roomy_terminal_separates_heading_body_and_prompt(self):
        lines=[]
        view=SetupView(lines.append,width=120,height=30,color=False,interactive=True)
        view.begin()
        view.stage(1,'로컬 모델 폴더')
        view.default_path('기본 검색 위치','/tmp/Models')
        prompt=view.prompt('모델 폴더','Enter=추천값')
        title=next(i for i,line in enumerate(lines) if '01 / 09' in line)
        body=next(i for i,line in enumerate(lines) if '기본 검색 위치' in line)
        self.assertIn('',lines[title+1:body])
        self.assertIn('',lines[body+1:])
        self.assertGreaterEqual(max(map(width_of,lines)),116)
        self.assertEqual(prompt.strip(),'❯ 모델 폴더 [Enter=추천값]:')
        self.assertLess(len(lines)+1,30)
        view.end()

    def test_short_terminal_keeps_compact_spacing(self):
        lines=[]
        view=SetupView(lines.append,width=76,height=14,color=False,interactive=True)
        view.begin();view.stage(1,'로컬 모델 폴더')
        view.default_path('기본 검색 위치','/tmp/Models')
        view.prompt('모델 폴더','Enter=추천값')
        self.assertLessEqual(len(lines)+1,14)
        view.end()
