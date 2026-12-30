import re
import unittest
from ownerchef.visual import mascot, startup, wordmark
from test_logo import start_pty

def plain(rows):
    return [re.sub(r'\x1b\[[0-9;]+m','',x) for x in rows]

class DialogueCLITests(unittest.TestCase):
    def test_round_starlight_sprite_matches_approved_A(self):
        rows=mascot.starlight_pixels('idle')
        self.assertEqual(tuple(len(r) for r in rows),(10,)*8)
        self.assertEqual(rows[0],'..orrrro..')
        self.assertEqual(rows[7],'..orrroo..')
        self.assertEqual(rows[4][3], 'e')
        self.assertEqual(rows[4][6], 'e')
        self.assertEqual(rows[2][5],'s')
        self.assertEqual(mascot.starlight_pixels('working')[2][5],'a')
        self.assertEqual(mascot.starlight_pixels('verified')[2][5],'g')
        self.assertEqual(len(mascot.starlight_rows('idle')),4)

    def test_compact_wordmark_three_rows_and_bound(self):
        for w in (40,60,90):
            rows=wordmark.dense_render(w)
            self.assertEqual(len(rows),3)
            self.assertTrue(all(startup.cells(x)<=w for x in plain(rows)))

    def test_dense_start_uses_approved_layout_and_actual_metadata(self):
        for w,h in ((76,21),(92,21),(100,30),(160,40)):
            cfg={'models':{'chat':{'backend':'local','model':'/private/Saku'}},'workspace':{'root':'/private/source','output':'/private/copy'},'project_policy':'approved-copy'}
            rows=plain(startup.render(w,h,'ko',cfg,None,['hwpx-edit','registered'],1))
            body='\n'.join(rows)
            self.assertEqual(len(rows),h-2)
            self.assertTrue(all(startup.cells(r)<w for r in rows))
            for s in ('BLUE SILENCE','v0.1','세션 상태','시작하기','Saku','source','copy','등록 1','/inspect','입력'):
                self.assertIn(s,body)
            self.assertNotIn('╭',body)
            self.assertNotIn('/private/',body)
            self.assertNotIn('최근 작업 없음',body)
            self.assertIn('/help',rows[-1])
            raw=startup.render(w,h,'ko',cfg,None,['hwpx-edit','registered'],1)
            self.assertIn('48;2;25;34;47',raw[-2])

    def test_actual_work_state_never_claims_verification_early(self):
        args=dict(width=92,cards={'storage':'작업 중','screen':'대기'},goal='줄바꿈 수정',stage='작업',verification='대기',final=None,tick=1)
        rows=startup.work_rows(**args); body='\n'.join(plain(rows))
        self.assertEqual(len(rows),8)
        self.assertIn('저장 로직 [작업 중]',body)
        self.assertIn('미검수',body)
        self.assertIn('증거: 아직 없음',body)
        self.assertNotIn('✓ 완료',body)
        self.assertNotIn('검수 통과',body)
        self.assertNotIn('38;2;173;251;220', ''.join(rows))
        args.update(stage='검수',verification='검수 통과',final='검수 통과')
        rows=startup.work_rows(**args); body='\n'.join(plain(rows))
        self.assertIn('✓ 완료',body)
        self.assertIn('검수 통과',body)
        self.assertIn('173;251;220', ''.join(rows))

    def test_unreceipted_verified_label_does_not_light_mint(self):
        from ownerchef.visual.loading import LoadingMotion
        from unittest.mock import patch
        motion=LoadingMotion()
        motion.active=True
        motion.verification="검사 중"
        with patch.object(motion,"_draw"):
            motion.finish({"status":"VERIFIED","verification":None})
        self.assertNotEqual(motion.final,"검수 통과")
        self.assertNotEqual(motion.verification,"검수 통과")

    def test_work_rows_bound_and_sanitize(self):
        for width in (76,92,119):
            data=startup.work_rows(width,{"bad\x1b[2J":"작업 중"},"가"*200+"\x1b[2J","작업","대기",None)
            self.assertTrue(all(startup.cells(r)<width for r in plain(data)))
            self.assertNotIn("\x1b[2J","".join(plain(data)))

    def test_real_pty_draws_dense_and_returns_to_prompt(self):
        raw=start_pty(columns=92, rows=21,banner='',commands=b'/demo\n/inspect\n/exit\n')
        self.assertIn('세션 상태'.encode(),raw)
        self.assertIn('증거: 아직 없음'.encode(),raw)
        self.assertIn(b'VERIFIED',raw)
        self.assertIn(b'\x1b[r',raw)
        self.assertIn(b'fixture-ready/v1', raw)
        # Commands pasted while the demo runs are deferred by the same reader.
        # Verify a non-deferred command cycle also presents a new prompt.
        raw=start_pty(columns=92, rows=21,banner='',commands=b'/help\n/exit\n')
        self.assertGreaterEqual(raw.count('blusil ❯'.encode()),2)


    def test_english_dense_home_matches_korean_geometry_and_brand(self):
        cfg={'models':{'chat':{'backend':'local','model':'/private/Saku'}},'workspace':{'root':'/private/source','output':'/private/copy'},'project_policy':'approved-copy'}
        for w,h in ((76,21),(92,21),(100,30),(160,40)):
            with self.subTest(w=w,h=h):
                raw=startup.render(w,h,'en',cfg,None,['hwpx-edit','registered'],1)
                ko=startup.render(w,h,'ko',cfg,None,['hwpx-edit','registered'],1)
                rows=plain(raw); body='\n'.join(rows)
                self.assertEqual(raw[:4],ko[:4])
                self.assertEqual(len(rows),h-2)
                self.assertTrue(all(startup.cells(r)<w for r in rows))
                for label in ('What shall we work on?', 'Start here', 'Session status',
                              'Approved copy','1 registered','Saku','source','copy','/setup','/inspect','Input'):
                    self.assertIn(label,body)
                self.assertNotRegex(body,r'[가-힣]')
                self.assertNotIn('/private/',body)
                self.assertNotIn('╭',body)
                self.assertIn('48;2;25;34;47',raw[-2])
                self.assertIn('/help',rows[-1])

    def test_english_real_pty_uses_dense_layout_and_prompt(self):
        output=start_pty(columns=92,rows=21,banner='',language='en',commands=b'/exit\n')
        before=output.split('blusil ❯'.encode(),1)[0]
        self.assertTrue(before.startswith(b'\x1b[2J\x1b[H'),before[:120])
        self.assertIn(b'Session status',before)
        self.assertIn(b'Start here',before)
        self.assertIn(b'Not set',before)
        self.assertIn(b'48;2;25;34;47',before)
        self.assertEqual(before.count(b'\r\n'),20)
        self.assertNotRegex(before.decode(),r'[가-힣]')
        self.assertIn(b'/exit',output)

    def test_english_fallback_modes_and_other_locales_remain_legacy(self):
        for options in ({'columns':55},{'rows':12},{'reduced':True},{'no_color':True}):
            with self.subTest(options=options):
                out=start_pty(banner='',language='en',**options)
                before=out.split('blusil ❯'.encode(),1)[0]
                self.assertIn(b'BLUE SILENCE',before)
                self.assertNotIn(b'Session status',before)
                self.assertNotIn(b'\x1b[2J\x1b[H',before)
                if options.get('no_color'):
                    self.assertNotRegex(before.decode(),r'\x1b\[[0-9;]+m')
        for language in ('ja','zh-TW','fr'):
            args=(92,21,language,None,None,['hwpx-edit'],0)
            self.assertEqual(startup.render(*args),startup._legacy_render(*args))
