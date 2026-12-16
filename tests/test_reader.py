"""Public reading contract shared by the build, the website and the intake check."""
import html
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from xml.etree import ElementTree

from tools import build, reader


class ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        (cls.root / 'content/memes').mkdir(parents=True)
        shutil.copytree(build.ROOT / 'site', cls.root / 'site')
        sample = json.loads((build.ROOT / 'examples/new-meme.json').read_text('utf-8'))
        cls.rows = []
        for i, name in enumerate(('gpt', 'deepseek', 'claude', 'claude')):
            row = dict(sample, character=name, id='indexed-story-' + str(i), date=f'2020-03-{10-i:02}',
                       title=f'第 {i} 篇 <标题>', summary='甲 & 乙 "</script>"', tags=['A+B', '古早故事'],
                       sources=[{'url': 'https://example.com/story?a=1&b=2', 'title': '甲 & 乙'}])
            if i:
                row['collected_at'] = f'2026-03-17T{16+i:02}:00:00Z'
            (cls.root / 'content/memes' / (row['id'] + '.json')).write_text(
                json.dumps(row, ensure_ascii=False), 'utf-8')
            cls.rows.append(row)
        (cls.root / 'content/collected.json').write_text('{"indexed-story-0":"2026-03-18T00:30+08:00"}', 'utf-8')
        cls.out = build.build(cls.root)
        cls.home = (cls.out / 'index.html').read_text('utf-8')

    def test_collection_date_precedes_source_date_and_cover_varies_characters(self):
        feed = self.home.split('data-fresh-feed', 1)[1].split('</section>', 1)[0]
        self.assertEqual(re.findall('data-story-id="([^"]+)"', feed),
                         ['indexed-story-3', 'indexed-story-1', 'indexed-story-0'])
        self.assertLess(self.home.index('data-fresh-feed'), self.home.index('class="character-strip"'))
        self.assertIn('03.18 收录', feed)
        self.assertIn('&lt;标题&gt;', feed)
        self.assertNotIn('"</script>"', feed)
        archive = (self.out / 'stories/index.html').read_text('utf-8')
        self.assertEqual(archive.count('class="index-day"'), 1)
        self.assertLess(archive.index('indexed-story-3'), archive.index('indexed-story-2'))
        self.assertIn('data-date="2026-03-18"', archive)
        self.assertIn('data-range="week"', archive)

    def test_legacy_anchor_public_verifier_and_standalone_page_agree(self):
        row = self.rows[-1]
        role = (self.out / 'claude/index.html').read_text('utf-8')
        self.assertIn(build.card(row), role)
        self.assertLess(role.index('id="indexed-story-3"'), role.index('id="indexed-story-2"'))
        self.assertIn('href="/stories/indexed-story-3/"', self.home)
        self.assertIn('href="/stories/indexed-story-3/"', role)
        page = (self.out / 'stories/indexed-story-3/index.html').read_text('utf-8')
        self.assertIn('href="/claude/#indexed-story-3"', page)
        self.assertIn('2026-03-18 收录', page)
        self.assertIn('原帖 2020-03-07', page)
        self.assertIn('href="https://example.com/story?a=1&amp;b=2"', page)
        self.assertIn('href="/?q=A%2BB"', page)
        self.assertIn('原创日常 · 虚构二创', page)
        self.assertEqual(page.count('rel="canonical"'), 1)
        self.assertIn('property="og:url" content="https://aiher.ai/stories/indexed-story-3/"', page)
        self.assertIn('property="og:title" content="' + html.escape(row['title']) + '"', page)
        self.assertIn('data-copy', page)
        choices = re.findall('data-story-id="([^"]+)"', page)
        self.assertEqual(len(set(choices)), 2)
        self.assertNotIn('indexed-story-3', choices)
        self.assertNotIn('"</script>"', page)

    def test_sitemap_and_count(self):
        tree = ElementTree.parse(self.out / 'sitemap.xml')
        urls = [node.text for node in tree.findall('.//{*}loc')]
        self.assertEqual(len(urls), len(set(urls)))
        for row in self.rows:
            self.assertIn(build.SITE_ORIGIN + reader.route(row), urls)
        self.assertIn(build.SITE_ORIGIN + '/stories/', urls)
        self.assertEqual(self.home, (self.out / 'meme/index.html').read_text('utf-8'))
        self.assertNotIn('pageviews.js', (self.out / 'cafe/index.html').read_text('utf-8'))

    def test_bad_clock_is_not_assumed_to_be_local_time(self):
        with self.assertRaises(ValueError):
            build.validate(dict(self.rows[0], collected_at='2026-03-17T21:00:00'))
        self.assertNotIn('收录', reader.dateline(self.rows[0], {}))

    def test_only_existing_rows_can_receive_an_archived_date(self):
        rows = build.entries()
        stamps = reader.collection(build.ROOT)
        self.assertTrue(stamps)
        self.assertTrue(all(stamp.tzinfo for stamp in stamps.values()))
        self.assertEqual(set(row['id'] for row in reader.ordered(rows, stamps)), {r['id'] for r in rows})


if __name__ == '__main__':
    unittest.main()
