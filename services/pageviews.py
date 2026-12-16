"""First-party pageviews and daily reading totals over a local Unix socket.

Operators can query SELECT * FROM reading_daily ORDER BY day DESC LIMIT 30
with sqlite3 -readonly. Columns count sessions, including share_success (the
union of copied and shared). The public API never exposes reading totals.
"""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import socketserver
import sqlite3
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

TZ = dt.timezone(dt.timedelta(hours=8))
ORIGIN = 'https://aiher.ai'
EVENT = re.compile(r'^[a-f0-9-]{36}$')
PATH = re.compile(r'^/(?:[a-z0-9-]+/)*$')
MAX_EVENTS = 50000
SESSION = re.compile(r'[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}')
CRAWLER = re.compile(r'bot|spider|crawler|slurp|headless|lighthouse|playwright|puppeteer|'
                     r'phantomjs|selenium|curl/|wget/|python-requests|python-urllib', re.I)
FUNNEL = ('fresh_seen', 'fresh_clicked', 'fresh_opened', 'second_opened')
METRICS = ('history_available', 'returning_7d', *FUNNEL, 'copied', 'shared')
# Only append to this tuple. Each index is a bit position in today's dedup table.
COLUMNS = ('sessions', *METRICS, 'share_success')


def beijing_day(stamp):
    return dt.datetime.fromtimestamp(stamp, TZ).date().isoformat()


def reading_mask(metrics):
    """Snapshots may arrive out of order, but must contain all preceding steps."""
    if (not isinstance(metrics, list) or len(metrics) > len(METRICS)
            or any(key not in METRICS for key in metrics) or len(set(metrics)) != len(metrics)):
        raise ValueError('Invalid metrics')
    for steps in (FUNNEL, ('history_available', 'returning_7d')):
        if any(step in metrics and previous not in metrics for previous, step in zip(steps, steps[1:])):
            raise ValueError('Missing prerequisite')
    flags = {'sessions', *metrics}
    if 'copied' in flags or 'shared' in flags:
        flags.add('share_success')
    return sum(1 << i for i, key in enumerate(COLUMNS) if key in flags)


class Store:
    def __init__(self, database, site):
        self.database, self.site = str(database), Path(site)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS counts(day TEXT, path TEXT, n INTEGER NOT NULL,
                    PRIMARY KEY(day,path));
                CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, path TEXT NOT NULL, ts INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS reading_daily(
                    day TEXT PRIMARY KEY, sessions INTEGER NOT NULL, history_available INTEGER NOT NULL,
                    returning_7d INTEGER NOT NULL, fresh_seen INTEGER NOT NULL, fresh_clicked INTEGER NOT NULL,
                    fresh_opened INTEGER NOT NULL, second_opened INTEGER NOT NULL, copied INTEGER NOT NULL,
                    shared INTEGER NOT NULL, share_success INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS reading_seen(
                    day TEXT, token BLOB, mask INTEGER NOT NULL, PRIMARY KEY(day,token)) WITHOUT ROWID;
            ''')
            db.execute('DELETE FROM reading_seen WHERE day < ?', (beijing_day(time.time()),))
            db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',
                       ('started_at', dt.datetime.now(TZ).isoformat()))

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def valid_path(self, path):
        if not isinstance(path, str) or len(path) > 160 or not PATH.fullmatch(path):
            return False
        root = self.site.resolve()
        target = (root / path.lstrip('/') / 'index.html').resolve()
        return root in target.parents and target.is_file()

    def stats(self, db, path, stamp):
        day = beijing_day(stamp)
        total, today, page = db.execute('''SELECT COALESCE(SUM(n),0),
            COALESCE(SUM(CASE WHEN day=? THEN n ELSE 0 END),0),
            COALESCE(SUM(CASE WHEN path=? THEN n ELSE 0 END),0) FROM counts''', (day,path)).fetchone()
        return dict(total=total, today=today, page=page,
                    started_at=db.execute("SELECT value FROM meta WHERE key='started_at'").fetchone()[0],
                    day=day)

    def read(self, path, stamp=None):
        with self.connect() as db:
            return self.stats(db, path, time.time() if stamp is None else stamp)

    def record(self, path, event, stamp=None):
        stamp = time.time() if stamp is None else stamp
        day = beijing_day(stamp)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM reading_seen WHERE day < ?', (day,))
            db.execute('DELETE FROM events WHERE ts < ?', (int(stamp)-86400,))
            old = db.execute('SELECT path FROM events WHERE id=?', (event,)).fetchone()
            if old and old[0] != path:
                raise ValueError('Event reused for another page')
            if not old:
                if db.execute('SELECT COUNT(*) FROM events').fetchone()[0] >= MAX_EVENTS:
                    raise OverflowError('Daily event capacity reached')
                db.execute('INSERT INTO events VALUES (?,?,?)', (event,path,int(stamp)))
                db.execute('''INSERT INTO counts VALUES (?,?,1)
                    ON CONFLICT(day,path) DO UPDATE SET n=n+1''', (day,path))
            result = self.stats(db,path,stamp)
        return result

    def record_reading(self, session, day, metrics, stamp=None):
        # Only the tab knows the story ids. There is no link to a PV, URL or visit time.
        if not isinstance(session, str) or not SESSION.fullmatch(session) or not isinstance(day, str):
            raise ValueError('Invalid session or day')
        mask = reading_mask(metrics)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # Validate after acquiring the write lock, including across midnight.
            if day != beijing_day(time.time() if stamp is None else stamp):
                raise ValueError('Invalid day')
            token = hashlib.sha256((day + session).encode('ascii')).digest()
            db.execute('DELETE FROM reading_seen WHERE day < ?', (day,))
            old = db.execute('SELECT mask FROM reading_seen WHERE day=? AND token=?', (day, token)).fetchone()
            if not old:
                daily = db.execute('SELECT sessions FROM reading_daily WHERE day=?', (day,)).fetchone()
                if daily and daily[0] >= MAX_EVENTS:
                    raise OverflowError('Daily session capacity reached')
            added = mask & ~(old[0] if old else 0)
            if not added:
                return
            db.execute('''INSERT INTO reading_seen VALUES (?,?,?)
                ON CONFLICT(day,token) DO UPDATE SET mask=mask | excluded.mask''', (day, token, mask))
            # Column names come exclusively from the fixed schema above.
            updates = ','.join(f'{key}={key}+excluded.{key}' for key in COLUMNS)
            values = [int(bool(added & (1 << i))) for i in range(len(COLUMNS))]
            db.execute(f'''INSERT INTO reading_daily(day,{','.join(COLUMNS)})
                VALUES (?,{','.join('?' for _ in COLUMNS)})
                ON CONFLICT(day) DO UPDATE SET {updates}''', (day, *values))


class Handler(BaseHTTPRequestHandler):
    server_version = 'AIHERStats'

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass  # No per-request IP/UA or event-body logs.

    def reply(self, status, value):
        data = json.dumps(value, separators=(',',':')).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self, write=False):
        try:
            url = urlsplit(self.path)
            if url.path != '/api/stats':
                return self.reply(404, {'error':'not_found'})
            if write:
                if url.query:
                    return self.reply(400, {'error':'query'})
                if self.headers.get('Origin') != ORIGIN:
                    return self.reply(403, {'error':'origin'})
                if self.headers.get('Content-Type','').split(';')[0].strip() != 'application/json':
                    return self.reply(415, {'error':'content_type'})
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 1024 or self.headers.get('Transfer-Encoding'):
                    return self.reply(413, {'error':'size'})
                if self.headers.get('DNT') == '1' or self.headers.get('Sec-GPC') == '1':
                    return self.reply(403, {'error':'opt_out'})
                if CRAWLER.search(self.headers.get('User-Agent','')):
                    return self.reply(403, {'error':'crawler'})
                value = json.loads(self.rfile.read(length))
                if isinstance(value,dict) and set(value) == {'session','day','metrics'}:
                    self.server.store.record_reading(**value)
                    return self.reply(200, {'ok':True})
                if not isinstance(value,dict) or set(value) != {'path','event'}:
                    return self.reply(400, {'error':'payload'})
                path, event = value['path'], value['event']
                if not isinstance(event,str) or not EVENT.fullmatch(event):
                    return self.reply(400, {'error':'event'})
            else:
                query = parse_qs(url.query)
                if set(query) != {'path'} or len(query['path']) != 1:
                    return self.reply(400, {'error':'query'})
                path = query['path'][0]
            if not self.server.store.valid_path(path):
                return self.reply(400, {'error':'path'})
            result = self.server.store.record(path,event) if write else self.server.store.read(path)
            return self.reply(200,result)
        except (ValueError, TypeError, UnicodeError):
            return self.reply(400, {'error':'invalid'})
        except (sqlite3.Error, OSError, OverflowError):
            return self.reply(503, {'error':'temporarily_unavailable'})

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request(True)


class Server(socketserver.ThreadingMixIn, getattr(socketserver, 'UnixStreamServer', socketserver.TCPServer)):
    daemon_threads = True
    request_queue_size = 16


def main():
    if not hasattr(socketserver, 'UnixStreamServer'):
        raise SystemExit('Production requires a Unix socket')
    parser = argparse.ArgumentParser()
    parser.add_argument('--database', default='/var/lib/aiher-stats/stats.sqlite3')
    parser.add_argument('--socket', default='/run/aiher-stats/http.sock')
    parser.add_argument('--site', default='/www/wwwroot/ai-moe-encyclopedia/current')
    args = parser.parse_args()
    store = Store(args.database,args.site)
    socket = Path(args.socket)
    if socket.exists():
        socket.unlink()
    with Server(str(socket),Handler) as server:
        os.chmod(socket,0o660)
        server.store = store
        server.serve_forever()


if __name__ == '__main__':
    main()
