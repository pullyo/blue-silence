import re
import unittest
from ownerchef.visual.startup import render,cells

class StartupTests(unittest.TestCase):
    def plain(self, rows):
        return [re.sub(r'\x1b\[[0-9;]+m','',x) for x in rows]

    def test_bounds_at_compact_and_full_sizes(self):
        for w,h in ((76,22),(84,24),(100,30),(160,40)):
            rows=render(w,h,'ko',None,None,['hwpx-edit'],0)
            self.assertEqual(len(rows),h-2)
            self.assertTrue(all(cells(r)<w for r in self.plain(rows)))

    def test_no_model_and_explicit_legacy_chat_have_distinct_guidance(self):
        for language, optional, configured in (('ko','자연어 대화는 선택 사항','자연어로 작업을 요청'),
                                                ('en','Natural-language chat is optional','Ask for work in natural language')):
            with self.subTest(language=language):
                rows=' '.join(self.plain(render(120,30,language,None,None,[],0)))
                self.assertIn(optional,rows)
                self.assertIn('/help',rows)
                cfg={'models':{'chat':{'backend':'local','model':'/fixture/Saku'}}}
                rows=' '.join(self.plain(render(120,30,language,cfg,None,[],0)))
                self.assertIn(configured,rows)
                self.assertNotIn(optional,rows)

    def test_actual_metadata_and_no_secrets(self):
        cfg={'models':{'chat':{'backend':'local','model':'/private/Saku-35B','python':'/private/secret-python'},'code':{'backend':'api-pending','env':'SECRET_KEY'}},'workspace':{'root':'/private/source','output':'/private/copy'},'project_policy':'approved-copy'}
        text='\n'.join(self.plain(render(100,30,'ko',cfg,None,['hwpx-edit','registered-test'],1)))
        for item in ('Saku-35B','source','copy','registered-test','등록 1','승인된 사본'):
            self.assertIn(item,text)
        for item in ('/private/','SECRET_KEY','secret-python'):
            self.assertNotIn(item,text)

    def test_long_names_are_bounded_and_controls_escaped(self):
        cfg={'models':{'chat':{'backend':'local','model':'/tmp/'+('한국어'*80)+'\x1b[2J'}},'workspace':None,'project_policy':'plan-only'}
        rows=self.plain(render(76,22,'ko',cfg,None,['test-'*50+'\x1b[2J'],1))
        self.assertTrue(all(cells(r)<76 for r in rows));self.assertNotIn('\x1b',''.join(rows));self.assertIn('…',''.join(rows))

    def test_pixel_wordmark_is_drawn_next_to_mascot(self):
        from ownerchef.visual.mascot import starlight_rows
        from ownerchef.visual.wordmark import dense_render
        raw=render(100,30,'ko',None,None,['hwpx-edit'],0)
        prefixes=['  '+row+'   ' for row in starlight_rows()]
        self.assertTrue(all(row.startswith(prefix) for row,prefix in zip(raw[:4],prefixes)))
        expected=dense_render(81)
        self.assertEqual(tuple(raw[i][len(prefixes[i]):] for i in range(3)),expected)
        self.assertIn('BLUE SILENCE', ''.join(self.plain(raw)))

    def test_wordmark_uses_only_solid_background_cells(self):
        from ownerchef.visual.wordmark import render
        for width in (56,80,100):
            rows=render(width,compact=True)
            self.assertEqual(len(rows),5)
            for row in rows:
                self.assertTrue(re.fullmatch(r'(?: |\x1b\[48;2;[0-9;]+m +\x1b\[0m)+',row))
                self.assertLessEqual(cells(self.plain([row])[0]),width)

    def test_wordmark_glyphs_are_not_disconnected(self):
        from ownerchef.visual.wordmark import GLYPHS
        for name, rows in GLYPHS.items():
            pixels={(x,y) for y,row in enumerate(rows) for x,v in enumerate(row) if v=='1'}
            seen=set()
            stack=[next(iter(pixels))]
            while stack:
                x,y=stack.pop()
                if (x,y) in seen or (x,y) not in pixels:
                    continue
                seen.add((x,y))
                stack.extend(((x-1,y),(x+1,y),(x,y-1),(x,y+1)))
            self.assertEqual(seen,pixels,name)

    def test_sections_share_unframed_columns_and_footer(self):
        rows=self.plain(render(100,30,'ko',None,None,['hwpx-edit'],0))
        self.assertFalse(any(r.startswith('  ╭') for r in rows))
        self.assertTrue(any('시작하기' in r and '세션 상태' in r for r in rows))
        self.assertIn('입력',rows[-2])
        self.assertIn('/help',rows[-1])

    def test_header_contains_only_brand_and_version_text(self):
        rows=self.plain(render(100,30,'ko',None,None,['hwpx-edit'],0))
        header='\n'.join(rows[:4])
        self.assertIn('BLUE SILENCE  /  v0.1',header)
        self.assertNotIn('AGENT CONTROL PLANE',header)
        self.assertNotIn('병렬 작업',header)
        self.assertNotIn('자연어로',header)

    def test_header_is_unframed_and_compact(self):
        rows=self.plain(render(100,30,'ko',None,None,['hwpx-edit'],0))
        self.assertFalse(any('│' in r or '╭' in r for r in rows[:4]))
        for row in rows[:4]:
            self.assertTrue(all(c in ' ▀▄█' for c in row[2:12]))
        self.assertIn('PROJECT',rows[4])
