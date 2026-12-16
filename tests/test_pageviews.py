import concurrent.futures
import contextlib
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from unittest.mock import patch
from http.server import ThreadingHTTPServer

spec = importlib.util.spec_from_file_location('pageviews', Path(__file__).resolve().parents[1]/'services/pageviews.py')
pv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pv)


class PageviewsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root/'site/claude').mkdir(parents=True)
        (self.root/'site/index.html').write_text('home')
        (self.root/'site/claude/index.html').write_text('character')
        self.db = self.root/'stats.sqlite3'
        self.store = pv.Store(self.db,self.root/'site')

    def tearDown(self):
        self.tmp.cleanup()

    def test_real_counts_dedup_restart_and_online_restore(self):
        event = str(uuid.uuid4())
        self.assertEqual(self.store.record('/',event)['total'],1)
        self.assertEqual(self.store.record('/',event)['total'],1)
        with self.assertRaises(ValueError):
            self.store.record('/claude/',event)
        self.assertEqual(self.store.record('/claude/',str(uuid.uuid4()))['page'],1)
        restored = self.root/'restored.sqlite3'
        with self.store.connect() as src, contextlib.closing(sqlite3.connect(restored)) as dst:
            src.backup(dst)
        self.assertEqual(pv.Store(restored,self.root/'site').read('/'),self.store.read('/'))
        self.assertEqual(pv.Store(self.db,self.root/'site').read('/')['total'],2)

    def test_beijing_day_and_concurrent_updates(self):
        stamp = dt.datetime(2026,10,22,15,59,59,tzinfo=dt.timezone.utc).timestamp()
        self.store.record('/',str(uuid.uuid4()),stamp)
        result = self.store.record('/',str(uuid.uuid4()),stamp+2)
        self.assertEqual((result['total'],result['today'],result['day']),(2,1,'2026-10-23'))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _:self.store.record('/claude/',str(uuid.uuid4())),range(32)))
        self.assertEqual(self.store.read('/claude/')['page'],32)

    def test_only_existing_canonical_routes(self):
        for path in ['/', '/claude/']:
            self.assertTrue(self.store.valid_path(path))
        for path in ['/missing/','/../','//','/claude/?q=a','/claude/#meme','/INDEX.HTML',None]:
            self.assertFalse(self.store.valid_path(path))

    def test_event_capacity_expiry_and_persistent_aggregates(self):
        with patch.object(pv,'MAX_EVENTS',1):
            self.store.record('/',str(uuid.uuid4()),100000)
            with self.assertRaises(OverflowError):
                self.store.record('/',str(uuid.uuid4()),100001)
            self.assertEqual(self.store.record('/',str(uuid.uuid4()),200000)['total'],2)

    def daily(self):
        with self.store.connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute('SELECT * FROM reading_daily ORDER BY day')]

    def test_concurrent_reading_snapshots_are_idempotent_and_private(self):
        session = str(uuid.uuid4())
        day = dt.datetime.now(pv.TZ).date().isoformat()
        snapshots = [list(pv.FUNNEL), ['fresh_seen'], ['shared'], ['copied'], [],
                     ['history_available', 'returning_7d']]
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda flags: self.store.record_reading(session, day, flags), snapshots * 3))
        reopened = pv.Store(self.db, self.root/'site')
        reopened.record_reading(session, day, list(pv.METRICS))
        self.assertEqual(self.daily(), [dict(day=day, **dict.fromkeys(pv.COLUMNS, 1))])
        self.assertEqual(reopened.read('/')['total'], 0)
        with self.store.connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM reading_seen').fetchone()
            self.assertEqual(row.keys(), ['day', 'token', 'mask'])
            self.assertEqual(len(row['token']), 32)
            self.assertNotIn(session.encode(), row['token'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM events').fetchone()[0], 0)

    def test_reading_capacity_midnight_and_expired_retries(self):
        stamp = dt.datetime(2026, 10, 22, 15, 59, 59, tzinfo=dt.timezone.utc).timestamp()
        session = str(uuid.uuid4())
        with patch.object(pv, 'MAX_EVENTS', 1):
            self.store.record_reading(session, '2026-10-22', [], stamp)
            with self.assertRaises(OverflowError):
                self.store.record_reading(str(uuid.uuid4()), '2026-10-22', [], stamp)
            self.store.record_reading(session, '2026-10-22', ['fresh_seen'], stamp)
            self.store.record_reading(session, '2026-10-23', ['copied'], stamp + 2)
            with self.assertRaises(ValueError):
                self.store.record_reading(session, '2026-10-22', list(pv.FUNNEL), stamp + 2)
        self.assertEqual([(r['day'], r['sessions'], r['fresh_seen'], r['share_success'])
                          for r in self.daily()], [('2026-10-22', 1, 1, 0), ('2026-10-23', 1, 0, 1)])
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT day FROM reading_seen').fetchall(), [('2026-10-23',)])

    def test_invalid_or_impossible_snapshots(self):
        day = dt.datetime.now(pv.TZ).date().isoformat()
        session = str(uuid.uuid4())
        for flags in [None, 'fresh_seen', [1], [{}], ['unexpected'], ['fresh_seen'] * 2,
                      ['fresh_clicked'], ['fresh_seen', 'fresh_opened'], ['second_opened'],
                      ['returning_7d'], ['share_success'], list(pv.METRICS) * 2]:
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.store.record_reading(session, day, flags)
        for invalid in [None, 'a' * 36, 'not-a-session', str(uuid.uuid1())]:
            with self.assertRaises(ValueError):
                self.store.record_reading(invalid, day, [])
        self.assertEqual(self.daily(), [])

    def test_http_validation_readonly_and_failure(self):
        server = ThreadingHTTPServer(('127.0.0.1',0),pv.Handler)
        server.store = self.store
        thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        url = 'http://127.0.0.1:'+str(server.server_port)+'/api/stats'
        def request(data=None, origin=pv.ORIGIN, content='application/json', suffix='', **headers):
            req = urllib.request.Request(url+suffix,data=data,headers={
                'Origin':origin,'Content-Type':content,'User-Agent':'Browser Test', **headers})
            try:
                with urllib.request.urlopen(req,timeout=3) as response:
                    return response.status,json.load(response)
            except urllib.error.HTTPError as error:
                with error:
                    return error.code,json.load(error)
        try:
            payload = json.dumps({'path':'/','event':str(uuid.uuid4())}).encode()
            self.assertEqual(request(suffix='?path=%2F')[1]['total'],0)
            self.assertEqual(request(payload)[1]['total'],1)
            self.assertEqual(request(payload)[1]['total'],1)
            self.assertEqual(request(payload,origin='https://evil.invalid')[0],403)
            self.assertEqual(request(payload,content='text/plain')[0],415)
            self.assertEqual(request(b'x'*1025)[0],413)
            self.assertEqual(request(b'[]')[0],400)
            self.assertEqual(request(suffix='?path=%2Fmissing%2F')[0],400)
            snapshot = dict(session=str(uuid.uuid4()), day=dt.datetime.now(pv.TZ).date().isoformat(),
                            metrics=['fresh_seen', 'fresh_clicked'])
            reading = json.dumps(snapshot).encode()
            for headers in [{'User-Agent':'Googlebot'}, {'User-Agent':'HeadlessChrome/131'},
                            {'DNT':'1'}, {'Sec-GPC':'1'}]:
                self.assertEqual(request(reading, **headers)[0], 403)
                self.assertEqual(request(payload, **headers)[0], 403)
            self.assertEqual(request(reading, origin='https://elsewhere.invalid')[0], 403)
            self.assertEqual(request(reading, suffix='?stats=off')[0], 400)
            self.assertEqual(request(json.dumps(dict(snapshot, path='/')).encode())[0], 400)
            self.assertEqual(request(json.dumps(dict(snapshot, metrics=['second_opened'])).encode())[0], 400)
            self.assertEqual(self.daily(), [])
            self.assertEqual(request(reading), (200, {'ok':True}))
            self.assertEqual(request(reading), (200, {'ok':True}))
            self.assertEqual(self.daily()[0]['fresh_clicked'], 1)
            self.assertEqual(self.daily()[0]['fresh_opened'], 0)
            public = request(suffix='?path=%2F')[1]
            self.assertEqual(public['total'], 1)
            self.assertEqual(set(public), {'total', 'today', 'page', 'started_at', 'day'})
            with self.store.connect() as db:
                db.execute('DROP TABLE counts')
            self.assertEqual(request(suffix='?path=%2F')[0],503)
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__ == '__main__':
    unittest.main()
