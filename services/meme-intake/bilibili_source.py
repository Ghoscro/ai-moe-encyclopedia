"""Read-only Bilibili original video metadata. No login, comments, or publishing."""
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
import urllib.parse as up

import daily_plan
import db
import origin


def video_id(url):
    try:
        p=up.urlsplit(url)
        if p.scheme!='https' or p.hostname!='www.bilibili.com' or p.port not in (None,443) or p.username or p.password or p.query or p.fragment:
            return None
        m=re.fullmatch(r'/video/(BV[0-9A-Za-z]{10})/?',p.path)
        return m.group(1) if m else None
    except ValueError:return None


def evidence(url, *, strict=False):
    import community
    ident = video_id(url)
    if not ident:
        return None
    try:
        raw = community.get('https://api.bilibili.com/x/web-interface/view?bvid=' + ident, True)
        if raw.get('code') != 0:
            if raw.get('code') in (-404, 62002):
                raise origin.EvidenceError('original_removed')
            raise origin.EvidenceError('fetch_failed', temporary=True)
        data = raw.get('data') or {}
        if data.get('bvid') != ident:
            raise origin.EvidenceError('origin_id_mismatch')
        title = data.get('title')
        owner = (data.get('owner') or {}).get('name')
        description = data.get('desc') or ''
        if (not isinstance(title, str) or not isinstance(owner, str) or not owner.strip()
                or not isinstance(description, str)):
            raise origin.EvidenceError('incomplete_metadata', temporary=True)
        if origin.self_reference(title, owner, description):
            raise origin.EvidenceError('self_reference')
        if len(title.strip()) < 10 or not origin.has_quote(title, description):
            raise origin.EvidenceError('no_quotable_text')
        stamp = dt.datetime.fromtimestamp(data['pubdate'], dt.timezone.utc)
        if stamp > dt.datetime.now(dt.timezone.utc):
            raise origin.EvidenceError('unverified_date', temporary=True)
        text = origin.plain_text('原标题：' + title + '\n投稿账号：' + owner
            + '\n作者填写的视频简介：' + (description or '【原投稿简介为空】')
            + '\n证据范围：仅原投稿标题和简介，未读取视频画面、音频或评论。')
        return {'version': origin.VERSION, 'url': url, 'text': text, 'title': title,
                'published_at': stamp.isoformat(), 'author': owner,
                'quote_fields': [origin.plain_text(x) for x in (title, owner, description)],
                'evidence_scope': 'original_video_metadata_only', 'sha256': hashlib.sha256(text.encode()).hexdigest()}
    except origin.EvidenceError:
        if strict:
            raise
        return None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        if strict:
            raise origin.fetch_failure(exc) from None
        return None


def verified_seeds(runtime, history=None):
    """Use only the external BV links of live, non-withdrawn receipts as parents.

    Limit the rotating pool per role. Published articles and generated titles
    supply no model input, and parent links never become candidates again.
    """
    groups = {}
    for entry in daily_plan.verified_entries(runtime) if history is None else history:
        ident = video_id(entry['url'])
        if ident:
            groups.setdefault(entry['character'], []).append({
                'url': 'https://www.bilibili.com/video/' + ident + '/',
                'date': (entry.get('entry') or {}).get('date') or entry['verified_at']})
    for rows in groups.values():
        rows.sort(key=lambda r: r['date'], reverse=True)
    return [rows[i] for i in range(4) for rows in groups.values() if len(rows) > i]


def discover(store, runtime, counts, target=daily_plan.CHARACTER_LIMIT, *, history=None):
    import bilibili_related
    if sum(counts.values()) >= daily_plan.HARD_LIMIT:
        return {}
    path = Path(runtime) / 'bilibili-discovery.json'
    old = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    now = dt.datetime.now(dt.timezone.utc)
    results = {}
    seeds = json.loads(Path(__file__).with_name('bilibili-seeds.json').read_text(encoding='utf-8'))
    if history is None:
        history = list(daily_plan.verified_entries(runtime))
    parents = verified_seeds(runtime, history)
    known = store.known_urls() | {db.canonical_url(e['url']) for e in history if e.get('url')}
    pending_path = Path(runtime) / 'bilibili-leads.json'
    pending = json.loads(pending_path.read_text(encoding='utf-8')) if pending_path.exists() else {}
    leads = {}
    for seed in [*pending.values(), *seeds, *bilibili_related.discover(parents + seeds, runtime)]:
        ident = video_id(seed.get('url', '')) if isinstance(seed, dict) else None
        if not ident or seed.get('character') not in daily_plan.ROSTER or origin.self_reference(seed.get('title')):
            continue
        url = 'https://www.bilibili.com/video/' + ident + '/'
        if url not in known and not old.get(url, {}).get('permanent'):
            leads[url] = dict(seed, url=url)
    temporary = pending_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(leads, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(pending_path)

    def priority(seed):
        return (counts.get(seed['character'], 0), old.get(seed['url'], {}).get('checked_epoch', 0),
                -seed.get('published_epoch', 0))

    for seed in sorted(leads.values(), key=priority):
        url, role = seed['url'], seed['character']
        if counts.get(role, 0) >= target or now.timestamp() - old.get(url, {}).get('checked_epoch', 0) < 3600:
            continue
        if len(results) >= 8:
            break
        record = {'character': role, 'checked_epoch': now.timestamp(), 'added': False}
        try:
            item = evidence(url, strict=True)
            source = 'bilibili-community-' + role
            record['added'] = store.add_candidate({
                'fp': db.fingerprint(source, url), 'source': source, 'url': url,
                'title': item['title'], 'summary': item['text'], 'published_at': item['published_at'],
                'character': role, 'meme_score': 40,
                'draft': json.dumps({'note': '原投稿元数据，待重新核验、独立选题与审稿。'}, ensure_ascii=False)})
            record['status'] = 'metadata_fetched'
        except origin.EvidenceError as exc:
            record.update(status=exc.reason, permanent=not exc.temporary)
        old[url] = record
        results[url] = record
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)
    return results
