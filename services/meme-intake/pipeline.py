"""Bounded collection -> editorial review -> protected PR -> public receipt.

Run only in a dedicated automation checkout. No secrets belong in Git.
The receipt, DB and environment file stay in ignored data/ or external paths.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import urllib.request

import intake
import db
import llm
import editorial
import origin
import daily_plan
import community
import bilibili_source
from locking import exclusive

ROOT = intake.ROOT
REPOSITORY = 'Ghoscro/ai-moe-encyclopedia'


def command(*args):
    child_env = os.environ.copy()
    if 'unittest' in args:
        # Offline tests must never inherit the production model, DB or receipt paths.
        child_env = {k: v for k, v in child_env.items() if not k.startswith('MEME_')}
    result = subprocess.run(args, cwd=ROOT, env=child_env, capture_output=True, text=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), encoding='utf-8', timeout=300)
    if result.returncode:
        raise RuntimeError(f'{args[0]} {args[1]} failed: {result.stderr[-1000:]}')
    return result.stdout.strip()


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def public_json(path):
    req = urllib.request.Request('https://aiher.ai/' + path,
                                 headers={'User-Agent': 'AIHER-release-check/1.0',
                                          'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read(2_000_000))


def verify_public(receipt):
    if public_json('release.json').get('source_commit') != receipt['merge_commit']:
        return False
    for row in receipt['entries']:
        req = urllib.request.Request('https://aiher.ai/' + row['character'] + '/',
                                     headers={'User-Agent': 'AIHER-release-check/1.0'})
        with urllib.request.urlopen(req, timeout=30) as response:
            page = response.read(5_000_000).decode('utf-8')
        expected = intake.build_mod.card(row['entry'])
        if expected not in page:
            return False
    return True


def collection_due(last_run):
    if not last_run or not last_run.get('finished_at'):
        return True
    finished = dt.datetime.fromisoformat(last_run['finished_at'].replace('Z', '+00:00'))
    return time.time() - finished.timestamp() >= 20 * 3600


def receipt_cooldown(receipt):
    return 600


def daily_diagnostics(served):
    return {'daily_target': daily_plan.TARGET, 'daily_hard_limit': daily_plan.HARD_LIMIT,
            'daily_live_total': sum(served.values()), 'daily_live': served}


def within_limits(runtime, entries):
    """Check again on resume and before merge, including plans spanning midnight."""
    counts = daily_plan.live_counts(runtime)
    roles = {item['character'] for item in entries}
    return (len(entries) == len(roles) and len(entries) + sum(counts.values()) <= daily_plan.HARD_LIMIT
            and all(c in counts and counts[c] < daily_plan.CHARACTER_LIMIT for c in roles))


def record_issue(store, row, card, exc, digest):
    card['origin_status'] = exc.reason
    card['origin_retry_after'] = time.time() + 3600 if exc.temporary else 0
    card['origin_blocked_for'] = None if exc.temporary else digest
    store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))


def verified_origin(store, row, card, claim, used_sources):
    evidence = card.get('origin')
    if not (isinstance(evidence, dict) and evidence.get('version') == origin.VERSION
            and evidence.get('discovery_url', evidence.get('url')) == row['url']
            and evidence.get('url') in origin.source_urls(row, claim)):
        evidence = origin.resolve(row, claim, strict=True)
    if not evidence:
        raise origin.EvidenceError('fetch_failed', temporary=True)
    if db.canonical_url(evidence['url']) in used_sources:
        raise origin.EvidenceError('duplicate_original')
    if origin.self_reference(evidence.get('author'), evidence['text']):
        raise origin.EvidenceError('self_reference')
    if not origin.has_quote(*evidence.get('quote_fields', [evidence['text']])):
        raise origin.EvidenceError('no_quotable_text')
    if card.get('origin') != evidence or card.get('origin_status') != 'verified':
        card.update(origin=evidence, origin_status='verified', origin_retry_after=0, origin_blocked_for=None)
        store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))
    return evidence


def prepare(args, receipt_path):
    runtime = receipt_path.parent
    history = list(daily_plan.verified_entries(runtime))
    served = daily_plan.live_counts(runtime, history=history)
    limit = daily_plan.batch_limit(served, args.limit)
    if not limit:
        with db.Store() as store:
            daily_plan.write_coverage(runtime, store.pending_counts(), history=history)
        save(receipt_path, {'stage': 'empty', 'created_at': db.now_iso(), 'entries': [],
                            'diagnostics': dict(daily_diagnostics(served), reason='daily_hard_limit')})
        print('Site daily limit reached. No new publication.')
        return None
    if command('git', 'status', '--porcelain') and not args.prepare_only:
        raise RuntimeError('Automation checkout is dirty; preserve edits and stop')
    if not args.prepare_only:
        command('git', 'fetch', 'origin', 'main')
        command('git', 'checkout', 'main')
        command('git', 'merge', '--ff-only', 'origin/main')
    with db.Store() as store:
        collect = collection_due(store.last_run())
    if collect:
        intake.cmd_run(SimpleNamespace(mode='all', window='7d', threshold=30, llm_limit=0, originals_only=True))
    if not llm.is_configured():
        raise RuntimeError('LLM configuration missing; collection kept, publication stopped')
    model = llm.MemeLLM()
    chosen = []
    with db.Store() as store:
        bilibili_source.discover(store, runtime, served, history=history)
        community.discover(store, runtime, served)
        daily_plan.discover_archives(store, runtime, counts=served)
        all_rows = [row for character in daily_plan.ROSTER
                    for row in store.review_queue(character)]
        daily_plan.write_coverage(runtime, store.pending_counts(), history=history)
        extra = sum(served.values()) >= daily_plan.TARGET
        recent = time.time() - 7 * 86400
        hn_cutoff = time.time() - 30 * 86400
        rows = editorial.balanced_candidates(
            (r for r in all_rows if served[r['character']] < daily_plan.CHARACTER_LIMIT
             and (not r['url'].startswith('https://news.ycombinator.com/')
                  or editorial.source_timestamp(r) >= hn_cutoff)
             and (not extra or editorial.source_timestamp(r) >= recent)), served)
        used_sources = {db.canonical_url(e['url']) for e in history if e.get('url')}
        used_sources.update(db.canonical_url(s['url']) for file in intake.MEMES_DIR.glob('*.json')
                            for s in json.loads(file.read_text(encoding='utf-8')).get('sources', []) if s.get('url'))
        batch_started = time.monotonic()
        used_characters = set()
        selections = written = rejected = origin_checks = hn_checks = preflights = 0
        early_rejections = {}
        origin_unavailable = origin_rejected = 0
        for row in rows:
            if time.monotonic() - batch_started > 600 or len(chosen) >= limit:
                break
            discovery_row = row
            if row.get('character') in used_characters:
                continue
            row = origin.selection_input(row)
            card = intake._load_card(row)
            selection_hash = hashlib.sha256(json.dumps({'version': editorial.VERSION, 'input_version': origin.VERSION,
                'links': origin.source_urls(discovery_row, False),
                'source': {k: row.get(k, '') for k in ('title', 'summary', 'url', 'character', 'published_at')}},
                sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if card.get('origin_blocked_for') == selection_hash or time.time() < card.get('origin_retry_after', 0):
                continue
            if card.get('selection_hash') == selection_hash and not editorial.discovery_passes(card.get('selection'), row):
                rejected += 1
                continue
            problem = origin.early_issue(discovery_row)
            if not problem and db.canonical_url(row['url']) in used_sources:
                problem = 'duplicate_original'
            if problem:
                early_rejections[problem] = early_rejections.get(problem, 0) + 1
                record_issue(store, row, card, origin.EvidenceError(problem), selection_hash)
                continue
            if card.get('selection_hash') != selection_hash:
                if selections >= (4 if extra else 12):
                    continue
                if row['url'].startswith('https://news.ycombinator.com/'):
                    if hn_checks >= 1:
                        continue
                    hn_checks += 1
                # Never pay for model selection on a missing post or image-only
                # thread. Index text still has to pass its own discovery gate.
                if community.supported(row['url']) or bilibili_source.video_id(row['url']):
                    if preflights >= (6 if extra else 16):
                        continue
                    preflights += 1
                    try:
                        primary = verified_origin(store, discovery_row, card, True, used_sources)
                    except origin.EvidenceError as exc:
                        early_rejections[exc.reason] = early_rejections.get(exc.reason, 0) + 1
                        origin_unavailable += int(exc.temporary)
                        origin_rejected += int(not exc.temporary)
                        record_issue(store, row, card, exc, selection_hash)
                        continue
                    if extra and editorial.source_timestamp(primary) < recent:
                        continue
                selections += 1
                card['selection'] = model.select(row)
                if card['selection']:
                    card['selection_hash'] = selection_hash
                store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))
            if not editorial.discovery_passes(card.get('selection'), row):
                rejected += 1
                continue
            # Aggregator summaries are discovery hints, never the factual basis.
            claim = card['selection'].get('original_source') is True and origin.allowed(row['url'])
            try:
                evidence = verified_origin(store, discovery_row, card, claim, used_sources)
            except origin.EvidenceError as exc:
                if exc.temporary:
                    origin_unavailable += 1
                else:
                    origin_rejected += 1
                record_issue(store, row, card, exc, selection_hash)
                continue
            row = origin.selection_input(dict(row, published_at=evidence.get('published_at') or row.get('published_at', ''),
                url=evidence['url'], title=evidence.get('title') or 'Original source: ' + evidence['url'],
                summary=evidence['text'], quote_fields=evidence.get('quote_fields', [origin.plain_text(evidence['text'])])))
            if extra and editorial.source_timestamp(evidence) < recent:
                continue
            origin_selection_hash = editorial.VERSION + ':' + evidence['sha256']
            if card.get('origin_selection_hash') != origin_selection_hash:
                if origin_checks >= (2 if extra else 6):
                    continue
                origin_checks += 1
                card['origin_selection'] = model.select(row)
                if card['origin_selection']:
                    card['origin_selection_hash'] = origin_selection_hash
                # Old drafts based only on aggregator prose must not survive.
                for key in ('llm_entry', 'review_hash', 'review_approved', 'review_report'):
                    card.pop(key, None)
                store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))
            if not editorial.selection_passes(card.get('origin_selection'), row):
                origin_rejected += 1
                continue
            current_digest = hashlib.sha256(json.dumps({'version': editorial.VERSION,
                'draft': card.get('llm_entry'), 'url': row['url'], 'summary': row['summary']},
                sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if card.get('review_hash') == current_digest and card.get('review_approved') is False:
                continue
            if written >= 2 * limit:
                break
            written += 1
            draft = card.get('llm_entry')
            if not llm.valid_draft(draft):
                draft = model.draft(row)
                if not llm.valid_draft(draft):
                    continue
                card['llm_entry'] = draft
                store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))
            digest = hashlib.sha256(json.dumps({'version': editorial.VERSION, 'draft': draft, 'url': row['url'],
                'summary': row['summary']}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if card.get('review_hash') != digest:
                report = model.review_report(row, draft)
                accepted = editorial.review_passes(report, draft)
                if report:
                    card['review_hash'] = digest
                card['review_approved'] = accepted
                card['review_report'] = report
                card['review_version'] = editorial.VERSION
                store.update_draft(row['fp'], json.dumps(card, ensure_ascii=False))
            if card.get('review_approved') is not True:
                continue
            if draft.get('character') != row.get('character'):
                continue  # never transfer one model's story to another
            entry_id = intake._auto_id(row)
            entry = intake._merge_llm(intake._entry_from_card(row, card, entry_id), row, card)
            entry['kind'] = 'original'  # generated dialogue is fictional, not an observed event
            if row.get('published_at'):
                entry['date'] = editorial.source_date(row['published_at'])
            if row.get('source', '').startswith('author-archive-'):
                entry['date'] = editorial.source_date(row['published_at'])
                entry['editor_note'] += ' 经典素材新编；日期为原文发布日期，非今日事件。'
            entry['collected_at'] = db.now_iso()
            reason = intake._prewrite_checks(entry, entry_id)
            if reason or entry['character'] in used_characters:
                continue
            used_characters.add(entry['character'])
            used_sources.add(db.canonical_url(row['url']))
            chosen.append({'fp': row['fp'], 'id': entry_id, 'character': entry['character'],
                           'url': row['url'], 'entry': entry})
        diagnostics = {'collected_this_batch': collect, 'candidates_considered': len(rows),
                       'selections_this_batch': selections, 'selection_rejected': rejected,
                       'origin_unavailable': origin_unavailable, 'origin_rejected': origin_rejected,
                       'drafts_this_batch': written, 'approved_this_batch': len(chosen),
                       'last_collection_at': (store.last_run() or {}).get('finished_at'),
                       'policy_version': editorial.VERSION,
                       'next_editorial_after_seconds': 600,
                       'early_rejections': early_rejections, 'hn_checks': hn_checks,
                       **daily_diagnostics(served)}
    if not chosen:
        save(receipt_path, {'stage': 'empty', 'created_at': db.now_iso(), 'entries': [],
                            'diagnostics': diagnostics})
        print('No eligible reviewed entries; no publication.')
        return None
    receipt = {'stage': 'planned', 'entries': chosen, 'created_at': db.now_iso(),
               'diagnostics': diagnostics}
    save(receipt_path, receipt)  # durable plan BEFORE content writes
    return receipt


def advance(receipt, path, prepare_only=False):
    if receipt['stage'] == 'planned':
        if not within_limits(path.parent, receipt['entries']):
            print('Saved plan exceeds available daily slots. Resume after rollover.')
            return
        with db.Store() as store:
            for item in receipt['entries']:
                intake._write_entry(store, store.get(item['fp']), item['entry'], item['id'])
        receipt['stage'] = 'local'
        save(path, receipt)
    if prepare_only:
        print(json.dumps({'stage': receipt['stage'], 'ids': [r['id'] for r in receipt['entries']]}))
        return
    if receipt['stage'] == 'local':
        command(sys.executable, '-m', 'unittest', 'discover', '-s', 'tests')
        command(sys.executable, 'tools/build.py', '--check')
        command(sys.executable, 'tools/build.py')
        command(sys.executable, 'tools/check_links.py')
        branch = 'codex/meme-' + receipt['entries'][0]['id']
        receipt['branch'] = branch
        receipt['stage'] = 'validated'
        save(path, receipt)
    if receipt['stage'] == 'validated':
        current = command('git', 'branch', '--show-current')
        if current != receipt['branch']:
            command('git', 'switch', '-c', receipt['branch'])
        files = ['content/memes/' + r['id'] + '.json' for r in receipt['entries']]
        # Never stage caller changes or secrets.
        command('git', 'add', '--', *files)
        staged = command('git', 'diff', '--cached', '--name-only').splitlines()
        if set(staged) - set(files):
            raise RuntimeError('Unexpected staged paths; publication stopped')
        if staged:
            command('git', 'commit', '-m', 'Add reviewed AI character community stories')
        receipt['commit'] = command('git', 'rev-parse', 'HEAD')
        receipt['stage'] = 'committed'
        save(path, receipt)
    if receipt['stage'] == 'committed':
        command('git', 'push', '-u', 'origin', receipt['branch'])
        prs = json.loads(command('gh', 'pr', 'list', '--repo', REPOSITORY,
                                 '--head', receipt['branch'], '--state', 'all', '--json', 'url'))
        receipt['pr'] = prs[0]['url'] if prs else command('gh', 'pr', 'create',
            '--repo', REPOSITORY, '--base', 'main', '--head', receipt['branch'],
            '--title', 'Add reviewed AI character community stories', '--body',
            'Collected source links retained. Fictional character dialogue is labeled. '
            'Drafts passed a separate editorial model check and local content/build/link tests. '
            'Source material and model output are untrusted; no tools are delegated to the model.')
        receipt['stage'] = 'pr'
        save(path, receipt)
    if receipt['stage'] == 'pr':
        info = json.loads(command('gh', 'pr', 'view', receipt['pr'], '--json',
                                  'state,mergeCommit,headRefOid,statusCheckRollup'))
        if info['headRefOid'] != receipt['commit']:
            raise RuntimeError('PR head changed; stop for inspection')
        if info['state'] == 'CLOSED':
            raise RuntimeError('Publication PR was closed without merge')
        if info['state'] != 'MERGED':
            if not within_limits(path.parent, receipt['entries']):
                print('Daily slots unavailable. Keep the PR open until rollover.')
                return
            checks = info.get('statusCheckRollup') or []
            required = [c for c in checks if c.get('name') == 'Content validation']
            if not required or any(c.get('conclusion') != 'SUCCESS' for c in required):
                print('PR waiting for successful Content validation; next run resumes.')
                return
            if info['headRefOid'] != receipt['commit']:
                raise RuntimeError('PR head changed; stop for inspection')
            merge_args = ['gh', 'pr', 'merge', receipt['pr'], '--squash',
                          '--match-head-commit', receipt['commit']]
            if os.environ.get('MEME_ALLOW_ADMIN_MERGE') == '1':
                comparison = json.loads(command('gh', 'api',
                    f'repos/{REPOSITORY}/compare/main...{receipt["commit"]}'))
                if comparison.get('status') not in ('ahead', 'identical'):
                    raise RuntimeError('Base branch changed; update and revalidate before merging')
                merge_args.append('--admin')
            command(*merge_args)
            info = json.loads(command('gh', 'pr', 'view', receipt['pr'], '--json', 'mergeCommit,state'))
        if info['state'] != 'MERGED':
            return
        receipt['merge_commit'] = info['mergeCommit']['oid']
        receipt['stage'] = 'merged'
        save(path, receipt)
    if receipt['stage'] == 'merged':
        if not verify_public(receipt):
            print('Merged; awaiting successful site build and public deployment.')
            return
        receipt['stage'] = 'live'
        receipt['verified_at'] = db.now_iso()
        save(path, receipt)
        with db.Store() as store:
            daily_plan.write_coverage(path.parent, store.pending_counts())
        print('Public deployment verified: ' + receipt['merge_commit'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--limit', type=int, default=daily_plan.BATCH_LIMIT)
    parser.add_argument('--env-file')
    parser.add_argument('--database')
    parser.add_argument('--log', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.limit <= 14:
        parser.error('--limit must be between 1 and 14')
    if args.env_file:
        os.environ['MEME_ENV_FILE'] = args.env_file
    if args.database:
        os.environ['MEME_INTAKE_DB'] = args.database
    intake._load_dotenv()
    database = Path(os.environ.get('MEME_INTAKE_DB') or db.DEFAULT_DB)
    database.parent.mkdir(parents=True, exist_ok=True)
    if args.log:
        logfile = database.parent / 'pipeline.log'
        if logfile.exists() and logfile.stat().st_size > 2_000_000:
            os.replace(logfile, logfile.with_suffix('.previous.log'))
        sys.stdout = sys.stderr = logfile.open('a', encoding='utf-8', buffering=1)
    path = database.parent / 'pipeline.json'
    with exclusive(database.with_suffix('.lock')):
        receipt = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
        if receipt and receipt['stage'] == 'model_unavailable':
            if time.time() < receipt.get('retry_after', 0):
                # Keep public discovery running while the editorial provider is unavailable.
                with db.Store() as store:
                    history = list(daily_plan.verified_entries(path.parent))
                    counts = daily_plan.live_counts(path.parent, history=history)
                    bilibili_source.discover(store, path.parent, counts, history=history)
                    community.discover(store, path.parent, counts)
                    daily_plan.write_coverage(path.parent, store.pending_counts(), history=history)
                print('Editorial provider backoff; public source discovery continues.')
                return
            save(path.with_name('release-model-error-' + receipt['created_at'].replace(':', '-') + '.json'), receipt)
            receipt = None
        if receipt and receipt['stage'] in ('live', 'empty'):
            # Keep immutable receipts; next cycle is paced independently from resume attempts.
            age = time.time() - path.stat().st_mtime
            if age < receipt_cooldown(receipt):
                print('Editorial cooldown; site-wide daily limit applies.')
                return
            save(path.with_name('release-' + receipt.get('merge_commit', receipt['created_at'].replace(':', '-'))[:24] + '.json'), receipt)
            receipt = None
        if receipt is None:
            try:
                receipt = prepare(args, path)
            except llm.ModelUnavailable as exc:
                save(path, {'stage': 'model_unavailable', 'created_at': db.now_iso(), 'entries': [],
                            'retry_after': time.time() + exc.retry_seconds,
                            'diagnostics': {'operational_error': exc.category, 'http_status': exc.status,
                                            **daily_diagnostics(daily_plan.live_counts(path.parent))}})
                print('Editorial provider unavailable: ' + exc.category)
                raise SystemExit(2)
        if receipt:
            advance(receipt, path, args.prepare_only)


if __name__ == '__main__':
    main()
