"""Optional local browser test: python tests/reader_roles_browser.py (Playwright + Chromium).

Builds in a temporary copy. Assets come only from that copy, never from production.
Set CHROMIUM_PATH to check an installed browser instead of Playwright Chromium.
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import build, reader

ORIGIN = 'http://reader.test'


def prepare(root):
    for folder in ('site', 'content'):
        shutil.copytree(ROOT / folder, root / folder)
    # Exercise the remaining editorial templates before their first submission.
    present = {row['character'] for row in build.entries(root)}
    fixtures = build.EDITORIAL_THEMES - present
    for slug in fixtures:
        sample = json.loads((ROOT / 'examples/new-meme.json').read_text('utf-8'))
        sample.update(id='test-story-' + slug, character=slug, title='隔离页内搜索 ' + slug)
        (root / 'content/memes' / (sample['id'] + '.json')).write_text(json.dumps(sample), 'utf-8')
    groups = {}
    for row in reader.ordered(build.entries(root), reader.collection(root)):
        groups.setdefault(row['character'], []).append(row)
    print('Real roles:', sorted(present), 'Temporary fixtures:', sorted(fixtures))
    return build.build(root), groups


def local_asset(route, output):
    url = urlsplit(route.request.url)
    if url.netloc != 'reader.test':
        return route.abort()
    path = (output / url.path.lstrip('/')).resolve()
    if path.is_dir():
        path = path / 'index.html'
    if not path.is_relative_to(output) or not path.is_file():
        return route.fulfill(status=404, body='Not found')
    route.fulfill(path=path)


def check_theme(page, slug, rows):
    page.goto(f'{ORIGIN}/{slug}/')
    loc = page.locator
    cards = loc('.community-entry:visible')
    expect(cards).to_have_count(min(4, len(rows)))
    expect(loc('.reader-latest')).to_have_attribute('href', reader.route(rows[0]))
    expect(loc('.reader-jump')).to_be_in_viewport()
    assert loc('.reader-ribbon').evaluate(
        "e => getComputedStyle(e).getPropertyValue('--reader-accent') !== 'rgba(0, 0, 0, 0)'"
    ), slug
    if len(rows) > 4:
        loc('.reader-more').click()
        expect(cards).to_have_count(min(12, len(rows)))

    # The oldest item may still be folded. Searching it must find it anyway.
    row = rows[-1]
    query = loc('#query')
    query.fill(row['title'])
    query.press('Enter')
    expect(cards).to_have_count(1)
    expect(cards).to_have_id(row['id'])
    expect(cards).to_be_in_viewport()
    expect(loc('#empty')).to_be_hidden()
    expect(loc('#results')).to_be_visible()
    expect(loc('#results')).to_contain_text('找到 1 条')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), slug
    cards.locator('a[data-story-id]').click()
    expect(page).to_have_url(ORIGIN + reader.route(row))
    expect(loc('h1')).to_have_text(row['title'])

    # This is the same link that older search results and shared URLs used.
    page.goto(f'{ORIGIN}/{slug}/#{row["id"]}')
    target = loc('article#' + row['id'])
    expect(target.locator('details[open]')).to_be_visible()
    expect(target.locator('h3')).to_be_in_viewport()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), slug
    query.fill('definitely-no-such-story-90210')
    expect(loc('#empty')).to_be_visible()
    loc('#reset-empty').click()
    expect(query).to_have_value('')
    expect(cards).to_have_count(min(4, len(rows)))
    expect(loc('.entry:visible').first).to_be_visible()
    if loc('[data-filter="original"]').count() and any(r['kind'] == 'original' for r in rows):
        loc('[data-filter="original"]').click()
        expect(cards.first).to_have_attribute('data-kind', 'original')
        if loc('[data-filter="community"]').count():
            loc('[data-filter="community"]').click()
            expect(loc('.community-entry[data-kind="original"]:visible')).to_have_count(0)
    print(slug, len(rows), 'OK')


def check_claude(page):
    page.goto(ORIGIN + '/claude/')
    loc = page.locator
    query = loc('#query')
    query.fill('200 条 backlog')
    query.press('Enter')
    expect(loc('#results')).to_have_text('找到 1 条')
    expect(loc('#empty')).to_be_hidden()
    loc('.community-entry:visible h3 a').click()
    expect(page).to_have_url(ORIGIN + '/stories/player-community-claude-77ab4c9326/')
    expect(loc('h1')).to_contain_text('200 条 backlog')
    page.go_back()
    expect(query).to_have_value('200 条 backlog')
    expect(loc('.community-entry:visible')).to_have_count(1)
    loc('#clear').click()
    query.fill('２００条 BACKLOG')
    expect(loc('.community-entry:visible')).to_have_count(1)
    loc('.random').click()
    expect(loc('#player-community-claude-77ab4c9326 details[open]')).to_be_visible()
    query.fill('Haiku')
    expect(loc('.entry:visible').first).to_be_visible()
    loc('[data-filter="event"]').click()
    expect(loc('.entry:visible').first).to_have_attribute('data-kind', 'event')
    expect(loc('.community-entry:visible')).to_have_count(0)
    loc('#clear').click()
    loc('#archive-query').fill('乒乓球')
    expect(loc('.archive-entry:visible').first).to_contain_text('乒乓球')
    expect(loc('.community-entry:visible')).to_have_count(4)


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        output, groups = prepare(Path(tmp))
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        try:
            page = browser.new_page(viewport={'width': 390, 'height': 844}, reduced_motion='reduce')
            page.set_default_timeout(5000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', lambda route: local_asset(route, output))
            for slug, rows in groups.items():
                check_theme(page, slug, rows)
            check_claude(page)
            page.set_viewport_size({'width': 1440, 'height': 900})
            check_claude(page)
            assert not errors, errors
            print(f'Passed {len(groups)} role pages plus mobile and desktop Claude regressions')
        finally:
            browser.close()


if __name__ == '__main__':
    main()
