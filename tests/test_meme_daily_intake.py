"""Offline site-budget, original-source and editorial integration tests."""
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/meme-intake'))
import bilibili_related
import bilibili_source
import community
import daily_plan
import db
import editorial
import origin
import pipeline


class SiteIntakeTests(unittest.TestCase):
    story = '用户让模型写自动回复，模型回答本人正在休假，自动回复也在休假。'
    video = 'https://www.bilibili.com/video/BV1234567890/'

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        self.root = Path(enter(tempfile.TemporaryDirectory()))
        self.path = self.root / 'pipeline.json'
        self.now = dt.datetime.now(dt.timezone.utc)
        enter(mock.patch.dict(os.environ, {'MEME_INTAKE_DB': str(self.root / 'queue.db')}))
        enter(mock.patch.object(socket.socket, 'connect', side_effect=AssertionError('real network')))
        enter(mock.patch.object(bilibili_related, '_fetch', side_effect=AssertionError('real subprocess')))
        enter(mock.patch.object(pipeline.intake, 'MEMES_DIR', self.root / 'memes'))
        self.command = enter(mock.patch.object(pipeline, 'command', return_value=''))
        self.collect = enter(mock.patch.object(pipeline.intake, 'cmd_run'))
        enter(mock.patch.object(daily_plan, 'discover_archives'))
        enter(mock.patch.object(community, 'discover'))
        self.discover_videos = bilibili_source.discover
        self.bili = enter(mock.patch.object(bilibili_source, 'discover', return_value={}))
        enter(mock.patch.object(pipeline.llm, 'is_configured', return_value=True))
        self.model = enter(mock.patch.object(pipeline.llm, 'MemeLLM')).return_value
        self.model.select.return_value = dict(eligible=True, original_source=True,
            source_type='amusing_incident', evidence_quote='本人正在休假，自动回复也在休假',
            player_action_quote='用户让模型写自动回复', ai_response_quote='模型回答本人正在休假',
            comic_turn='自动回复也跟着休假', reason='替班对象也休假，落点明确')
        self.model.draft.side_effect = lambda row: dict(character=row['character'], title='自动回复也休假',
            summary='替班的也放假了', body='【虚构二创】本人正在休假，自动回复也在休假。',
            kind='original', tags=['休假'])
        self.model.review_report.return_value = dict(approved=True, grounded=True, has_payoff=True,
            character_fit=True, concise=True, not_news_in_costume=True, visual_story=True,
            payoff_quote='本人正在休假，自动回复也在休假', reason='替班与休假的反差明确')

    def release(self, roles):
        entries = [{'id': 'old-' + str(i), 'character': role} for i, role in enumerate(roles)]
        pipeline.save(self.root / 'release-old.json', dict(stage='live', verified_at=self.now.isoformat(), entries=entries))

    def put(self, fp, role='gpt', url=None, age=1, summary=None):
        with db.Store() as store:
            store.add_candidate(dict(fp=fp, character=role, source='fixture', title='测试模型名场面',
                url=url or 'https://www.v2ex.com/t/' + fp, summary=self.story if summary is None else summary,
                meme_score=40, published_at=(self.now - dt.timedelta(days=age)).isoformat(), draft='{}'))

    def prepare(self):
        return pipeline.prepare(SimpleNamespace(prepare_only=True, limit=14), self.path)

    def original(self, url, **kwargs):
        return dict(url=url, version=origin.VERSION, text=self.story, sha256='test',
                    published_at=(self.now - dt.timedelta(days=1)).isoformat())

    def test_cap_stops_every_stage_before_collection_or_writes(self):
        self.release(list(daily_plan.ROSTER)[:8])
        self.assertIsNone(self.prepare())
        self.collect.assert_not_called()
        self.command.assert_not_called()
        self.bili.assert_not_called()
        self.model.select.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text('utf-8'))['diagnostics']['reason'], 'daily_hard_limit')
        self.assertFalse(pipeline.within_limits(self.root, [{'character': 'grok'}]))
        self.assertEqual(json.loads((self.root / 'daily-coverage.json').read_text('utf-8'))['remaining'], 0)

    def test_site_budget_does_not_multiply_by_roles(self):
        for n, expected in enumerate([3, 2, 1, 1, 1, 1, 1, 1, 0, 0]):
            self.assertEqual(daily_plan.batch_limit({'gpt': n}, 14), expected)
        self.release(['gpt', 'gpt', 'kimi'])
        self.put('101', 'gpt')
        self.put('102', 'grok', age=8)
        self.put('103', 'claude')
        self.put('104', 'qwen')
        with mock.patch.object(origin, 'fetch', side_effect=self.original) as fetch:
            result = self.prepare()
        self.assertEqual(len(result['entries']), 1)
        item = result['entries'][0]
        self.assertIn(item['character'], ('claude', 'qwen'))
        fetch.assert_called_once()
        self.model.review_report.assert_called_once()
        self.assertEqual(item['entry']['date'], editorial.source_date((self.now - dt.timedelta(days=1)).isoformat()))
        self.assertTrue(item['entry']['collected_at'].endswith('+00:00'))
        self.assertFalse(pipeline.within_limits(self.root, [{'character': 'gpt'}]))
        self.assertEqual(result['diagnostics']['daily_live_total'], 3)

    def test_recent_index_cannot_refresh_an_old_original_after_goal(self):
        self.release(['gpt', 'kimi', 'claude'])
        self.put('105')
        old = dict(self.original('https://www.v2ex.com/t/105'),
                   published_at=(self.now - dt.timedelta(days=9)).isoformat())
        with mock.patch.object(origin, 'fetch', return_value=old):
            self.assertIsNone(self.prepare())
        self.model.select.assert_not_called()

    def test_no_original_no_self_reference_no_image_only_or_dead_post_before_model(self):
        self.put('1', url='https://example.org/aggregator')
        self.put('2', summary='复述自 https://aiher.ai/gpt/ 上的旧文章')
        self.put('3')
        self.put('4', url='https://news.ycombinator.com/item?id=4')
        with mock.patch.object(community, 'get', side_effect=lambda url, *_:
                [{'id': 3, 'created': 1700000000, 'title': 'GPT player',
                  'content': '<img alt="' + 'made up evidence ' * 10 + '">'}]
                if 'v2ex.com' in url else {'id': 4, 'dead': True}) as get:
            self.assertIsNone(self.prepare())
            self.assertIsNone(self.prepare())
            self.assertEqual(get.call_count, 2)
        self.model.select.assert_not_called()
        with db.Store() as store:
            reasons = [json.loads(store.get(str(n))['draft'])['origin_status'] for n in range(1, 5)]
        self.assertEqual(reasons, ['no_original_link', 'self_reference', 'no_quotable_text', 'original_removed'])

    def test_temporary_failure_can_retry_without_becoming_editorial_rejection(self):
        self.put('5')
        with mock.patch.object(community, 'get', side_effect=TimeoutError('private')) as get:
            self.assertIsNone(self.prepare())
            self.assertIsNone(self.prepare())
            get.assert_called_once()
        with db.Store() as store:
            row = store.get('5')
            card = json.loads(row['draft'])
            self.assertEqual(row['status'], 'pending')
            self.assertEqual(card['origin_status'], 'fetch_failed')
            self.assertNotIn('private', row['draft'])
            self.assertGreater(card['origin_retry_after'], self.now.timestamp())
            store.update_draft('5', json.dumps(dict(card, origin_retry_after=0)))
        with mock.patch.object(origin, 'fetch', side_effect=self.original):
            self.assertEqual(len(self.prepare()['entries']), 1)

    def test_duplicate_across_characters_and_same_batch_cannot_reenter(self):
        self.put('6', 'gpt', self.video)
        self.put('7', 'qwen', self.video.rstrip('/'))
        with mock.patch.object(origin, 'fetch', side_effect=self.original):
            self.assertEqual(len(self.prepare()['entries']), 1)
        self.model.review_report.assert_called_once()

    def test_hn_backlog_and_score_cannot_hide_recent_originals(self):
        for n in range(31):
            self.put(str(n), url='https://news.ycombinator.com/item?id=' + str(n))
        self.put('50', url=self.video)
        with db.Store() as store:
            self.assertEqual(len(store.review_queue('gpt')), 31)
            self.assertEqual(store.pending_counts()['gpt'], 32)
        self.model.select.return_value = {'eligible': False}
        with mock.patch.object(origin, 'fetch', side_effect=self.original) as fetch:
            self.assertIsNone(self.prepare())
            self.assertEqual(fetch.call_args_list[0].args[0], self.video)
            self.assertEqual(fetch.call_count, 2)
        self.model.draft.assert_not_called()
        self.model.review_report.assert_not_called()

    def test_approved_sources_expand_only_external_bv_parents(self):
        records = [{'id': 'ok', 'character': 'gpt', 'entry': {'sources': [{'url': self.video}]}},
                   {'id': 'withdrawn', 'character': 'gpt', 'url': self.video.replace('890/', '891/')},
                   {'id': 'self', 'character': 'gpt', 'url': 'https://aiher.ai/gpt/'}]
        pipeline.save(self.root / 'release-a.json', dict(stage='live', verified_at=self.now.isoformat(),
            entries=records, withdrawn_ids=['withdrawn']))
        pipeline.save(self.path, dict(stage='pr', entries=[
            {'id': 'draft', 'character': 'gpt', 'url': self.video.replace('890/', '892/')}]))
        self.assertEqual([r['url'] for r in bilibili_source.verified_seeds(self.root)], [self.video])

    def test_bv_exact_text_excludes_generated_scope_and_empty_description_labels(self):
        with mock.patch.object(community, 'get', return_value={'code': 0, 'data': {
                'bvid': 'BV1234567890', 'title': self.story, 'owner': {'name': 'GPT creator'},
                'pubdate': 1700000000, 'desc': ''}}):
            evidence = bilibili_source.evidence(self.video, strict=True)
        row = dict(summary=evidence['text'], quote_fields=evidence['quote_fields'])
        self.assertTrue(editorial.selection_passes(self.model.select.return_value, row))
        self.assertFalse(editorial.selection_passes(dict(self.model.select.return_value,
            evidence_quote='【原投稿简介为空】'), row))

    def test_related_parents_cannot_requeue_published_or_self_posted_material(self):
        pipeline.save(self.root / 'release-good.json', dict(stage='live', verified_at=self.now.isoformat(),
            entries=[{'id': 'published', 'character': 'gpt', 'url': self.video}]))
        seeds = json.loads((Path(bilibili_source.__file__).parent / 'bilibili-seeds.json').read_text('utf-8'))
        child = self.video.replace('890/', '892/')
        leads = [
            dict(character='gpt', url=self.video, title='Already live'),
            dict(character='gpt', url=self.video.replace('890/', '891/'), title='转发 AI萌娘梗百科 的稿子'),
            dict(character='gpt', url=child, title='Unverified recommendation')]
        raw = {'code': 0, 'data': {'bvid': 'BV1234567892', 'title': 'GPT 玩家原始视频标题',
                                   'owner': {'name': 'GPT creator'}, 'pubdate': 1700000000, 'desc': self.story}}
        with db.Store() as store, mock.patch.object(bilibili_related, 'discover', return_value=leads) as related, \
                mock.patch.object(community, 'get', return_value=raw) as get:
            for i, seed in enumerate(seeds):
                store.add_candidate(dict(seed, fp='old' + str(i), source='fixture'))
            self.discover_videos(store, self.root, {})
            self.assertEqual(related.call_args.args[0][0]['url'], self.video)
            self.assertEqual(store.list(min_score=40)[0]['title'], raw['data']['title'])
            self.assertEqual([r['url'] for r in store.list(min_score=40)], [child])
            self.discover_videos(store, self.root, {})
            get.assert_called_once()

    def test_hard_limit_rechecked_before_resuming_a_ready_pull_request(self):
        self.release(list(daily_plan.ROSTER)[:8])
        receipt = {'stage': 'pr', 'commit': 'unchanged', 'pr': 'local-test',
                   'entries': [{'character': 'gpt'}]}
        self.command.return_value = json.dumps({'headRefOid': 'unchanged', 'state': 'OPEN',
            'statusCheckRollup': [{'name': 'Content validation', 'conclusion': 'SUCCESS'}]})
        pipeline.advance(receipt, self.path)
        self.command.assert_called_once()
        self.assertEqual(self.command.call_args.args[:3], ('gh', 'pr', 'view'))
        self.assertEqual(receipt['stage'], 'pr')


if __name__ == '__main__':
    unittest.main()
