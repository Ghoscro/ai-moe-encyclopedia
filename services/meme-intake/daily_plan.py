"""Site-wide daily limits and character rotation from verified public receipts."""
import datetime as dt
import json
import re
import urllib.request
from pathlib import Path
import origin

TARGET = 3
HARD_LIMIT = 8
CHARACTER_LIMIT = 2
BATCH_LIMIT = 3

TZ = dt.timezone(dt.timedelta(hours=8))
ROSTER = {'claude':'claude','doubao':'doubao','gpt':'openai','deepseek':'deepseek',
          'kimi':'kimi','glm':'glm','grok':'grok','qwen':'qwen','gemini':'gemini',
          'mistral':'mistral','minimax':'minimax','ernie':'ernie',
          'muse-spark':'muse','hy4-preview':'hunyuan'}

def today():
    return dt.datetime.now(TZ).date().isoformat()

def verified_entries(runtime, date=None):
    """Yield verified originals. A withdrawal can be recorded in a later receipt."""
    import db
    receipts=[]
    for p in sorted(Path(runtime).glob('release-*.json'))+[Path(runtime)/'pipeline.json']:
        if p.exists():
            receipts.append(json.loads(p.read_text(encoding='utf-8')))
    withdrawn=set()
    for r in receipts:
        withdrawn.update(r.get('withdrawn_ids', []))
        if r.get('withdrawn_at'):
            withdrawn.update(e['id'] for e in r.get('entries', []))
    seen=set();seen_sources=set()
    for r in receipts:
        stamp=r.get('verified_at')
        if r.get('stage')!='live' or not stamp:
            continue
        verified = dt.datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if verified.tzinfo is None:
            continue
        day = verified.astimezone(TZ).date().isoformat()
        if date and day != date:
            continue
        for e in r.get('entries', []):
            url=e.get('url') or next((s.get('url') for s in e.get('entry', {}).get('sources', []) if s.get('url')), '')
            source = db.canonical_url(url) if url else None
            if ((day, e['id']) in seen or e['id'] in withdrawn or e.get('character') not in ROSTER
                    or (source and (day, source) in seen_sources)):
                continue
            seen.add((day, e['id']))
            if source:
                seen_sources.add((day, source))
            yield dict(e, url=url, verified_at=stamp, verified_day=day)


def live_counts(runtime, date=None, *, history=None):
    date = date or today()
    counts = dict.fromkeys(ROSTER, 0)
    if history is None:
        history = verified_entries(runtime, date)
    for e in history:
        if e['verified_day'] == date:
            counts[e['character']] += 1
    return counts


def batch_limit(counts, requested):
    """After the soft target, consider only one additional story at a time."""
    live = sum(counts.values())
    return max(0, min(requested, BATCH_LIMIT, HARD_LIMIT - live, max(1, TARGET - live)))

def write_coverage(runtime, rows, *, history=None):
    date=today()
    counts=live_counts(runtime, date, history=history)
    total = sum(counts.values())
    data = {'date': date, 'timezone': 'Asia/Shanghai', 'scope': 'site',
            'target': TARGET, 'hard_limit': HARD_LIMIT, 'live': total,
            'shortfall': max(0, TARGET - total), 'remaining': max(0, HARD_LIMIT - total),
            'status': 'at_limit' if total >= HARD_LIMIT else ('target_met' if total >= TARGET else 'open'),
            # Keep legacy numeric fields readable. No individual quotas remain.
            'target_per_character': 0, 'character_limit': CHARACTER_LIMIT, 'characters': {}}
    for c in ROSTER:
        pending = rows.get(c, 0) if isinstance(rows, dict) else sum(
            r.get('character') == c and r.get('status') == 'pending' for r in rows)
        data['characters'][c]={'live':counts[c],'target':0,'shortfall':0,'pending_candidates':pending,
            'status':'at_limit' if counts[c]>=CHARACTER_LIMIT else ('awaiting_review' if pending else 'source_gap')}
    target=Path(runtime)/'daily-coverage.json';tmp=target.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(target)
    return data

def discover_archives(store, runtime, limit_per_character=2, *, counts=None):
    """Author-written archives are leads, never automatically approved content.

    At most two previously unseen pages per character per day. Empty tag
    pages are recorded as source gaps; tags do not prove authorship or humor.
    """
    import db
    report_path=Path(runtime)/'archive-discovery.json'
    old = None
    if report_path.exists():
        old=json.loads(report_path.read_text(encoding='utf-8'))
        if old.get('date')!=today(): old = None
    report=old or {'date':today(),'characters':{}}
    attempted=0
    if counts is None:
        counts=live_counts(runtime)
    if sum(counts.values()) >= TARGET:
        return report  # No archive top-ups after the soft goal.
    for character,tag in ROSTER.items():
        if character in report['characters']: continue
        if attempted>=3: break
        if counts[character]>=CHARACTER_LIMIT:
            report['characters'][character]={'status':'at_limit','added':0};continue
        attempted+=1
        url='https://simonwillison.net/tags/'+tag+'/'
        added=0;examined=0
        try:
            req=urllib.request.Request(url,headers={'User-Agent':'AIHER-source-verification/1.0'})
            with urllib.request.build_opener(origin.NoRedirect()).open(req,timeout=15) as response:
                raw=response.read(2000001)
            if len(raw)>2000000:raise ValueError('oversized archive')
            html=raw.decode('utf-8')
            links=re.findall(r'<a[^>]*href="(/\d{4}/[A-Za-z]+/\d{1,2}/[^"/]+/)"[^>]*rel="bookmark"[^>]*>(.*?)</a>',html,re.S)
            for path,title in links:
                original='https://simonwillison.net'+path
                if origin.plain_text(title)=='#': title=path.strip('/').split('/')[-1].replace('-', ' ')
                if store.has_url(original): continue
                if examined>=limit_per_character: break
                examined+=1
                evidence=origin.fetch(original)
                if not evidence: continue
                date=dt.datetime.strptime('/'.join(path.strip('/').split('/')[:3]),'%Y/%b/%d').date().isoformat()
                source='author-archive-'+character
                card={'suggested_character':character,'source_title':origin.plain_text(title),
                      'source_url':original,'note':'作者实验档案，待原文选题与四格审核；非当日新闻。',
                      'origin':dict(evidence,discovery_url=original)}
                if store.add_candidate({'fp':db.fingerprint(source,original),'source':source,
                    'url':original,'title':origin.plain_text(title),'summary':evidence['text'],
                    'character':character,'published_at':date,'meme_score':30,
                    'draft':json.dumps(card,ensure_ascii=False)}):added+=1
            report['characters'][character]={'status':'candidates_added' if added else 'no_new_source',
                                            'added':added,'examined':examined,'archive_url':url}
        except (OSError,ValueError) as exc:
            report['characters'][character]={'status':'source_unavailable','added':added,'error':type(exc).__name__}
    tmp=report_path.with_suffix('.tmp');tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(report_path)
    return report
