/* Optional isolated browser check. Run with node tests/pageviews_browser.cjs
   and playwright-core + Chromium available. No requests leave the fixture. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const source = fs.readFileSync(path.join(__dirname, '../site/meme/pageviews.js'), 'utf8');
const origin = 'https://aiher.ai';
const first = '/stories/first-story/';
const second = '/stories/second-story/';

function html(route) {
  const feed = '<section data-fresh-feed style="margin-top:160vh">' +
    '<a data-story-id="first-story" href="' + first + '">First</a></section>';
  return '<!doctype html><link rel="canonical" href="' + origin + route + '">' +
    '<script defer src="/meme/pageviews.js"></script><body>' +
    '<aside data-pageviews><b data-count="total"></b><b data-count="today"></b>' +
    '<b data-count="page"></b><small data-stats-note></small></aside>' +
    '<a data-story-id="second-story" href="' + second + '">Second</a>' +
    (route === '/' ? feed : '') + '</body>';
}

async function run() {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  try {
    const context = await browser.newContext({serviceWorkers: 'block'});
    const requests = [];
    const errors = [];
    let scriptedBrowser = true;
    await context.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/meme/pageviews.js') {
        // Check the real automation opt-out first. Then supply the fixture's
        // reader profile only inside this script, without altering the browser.
        const body = scriptedBrowser ? source :
          '(function(navigator) {' + source + '\n})({userAgent: "Fixture reader"});';
        return route.fulfill({contentType: 'text/javascript', body});
      }
      if (url.pathname === '/api/stats') {
        const data = req.postDataJSON();
        requests.push({method: req.method(), data, headers: req.headers()});
        const json = data?.session ? {ok: true} :
          {page: 7, total: 100, today: 10, started_at: '2026-10-01'};
        return route.fulfill({json});
      }
      if (!['/', first, second].includes(url.pathname)) return route.abort();
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: html(url.pathname)});
    });
    const page = await context.newPage();
    page.setDefaultTimeout(4000);
    page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(() => {
      if (location.search === '?background=1') {
        Object.defineProperty(document, 'visibilityState', {configurable: true, value: 'hidden'});
      }
    });
    const ready = () => page.waitForFunction(() => document.querySelector('[data-count="page"]').textContent === '7');
    const go = async route => { await page.goto(origin + route); await ready(); };
    const snapshots = () => requests.map(r => r.data).filter(r => r?.session);
    const last = () => snapshots().at(-1);
    const reported = metric => page.waitForResponse(response =>
      response.url() === origin + '/api/stats' && response.request().postDataJSON()?.metrics?.includes(metric));
    const share = async (id, method) => page.evaluate(detail => {
      dispatchEvent(new CustomEvent('aiher:share', {detail}));
    }, {id, method});

    await go('/');
    scriptedBrowser = false;
    await go('/?stats=off');
    await go(first);
    assert.deepEqual(requests.map(r => r.method), ['GET', 'GET', 'GET']);
    assert.equal(await page.evaluate(() => localStorage.length), 0);

    await Promise.all([reported('history_available'), go('/?stats=on')]);
    assert.deepEqual(last().metrics, ['history_available']);
    const session = last().session;
    // A search/ordinary link to a story is not a fresh-feed click.
    await page.getByText('Second').click();
    await ready();
    assert.equal(page.url(), origin + second);
    assert.equal(snapshots().length, 1);
    await go('/');
    const link = page.locator('[data-fresh-feed] a');
    await Promise.all([reported('fresh_seen'), link.scrollIntoViewIfNeeded()]);
    assert.deepEqual(last().metrics, ['history_available', 'fresh_seen']);
    await Promise.all([reported('fresh_opened'), link.click()]);
    await ready();
    assert.equal(page.url(), origin + first);
    assert.deepEqual(last().metrics, ['history_available', 'fresh_seen', 'fresh_clicked', 'fresh_opened']);
    await page.reload();
    await ready();
    assert(!last().metrics.includes('second_opened'));
    await go(second);
    assert(!last().metrics.includes('second_opened'));
    await go(first);
    const beforeBackground = requests.length;
    await page.getByText('Second').evaluate(a => { a.search = '?background=1'; });
    await page.getByText('Second').click();
    await page.waitForURL(origin + second + '?background=1');
    assert.equal(requests.length, beforeBackground);
    await Promise.all([reported('second_opened'), page.evaluate(() => {
      delete document.visibilityState;
      document.dispatchEvent(new Event('visibilitychange'));
    })]);
    await ready();
    assert(last().metrics.includes('second_opened'));
    const beforeRestore = requests.length;
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true})));
    assert.equal(requests.length, beforeRestore);
    await share('unrelated-id', 'copy');
    await share('second-story', 'failed');
    const beforeShare = snapshots().length;
    for (const method of ['copy', 'share']) {
      await Promise.all([reported(method === 'copy' ? 'copied' : 'shared'), share('second-story', method)]);
      await share('second-story', method);
    }
    assert.equal(snapshots().length, beforeShare + 2);
    assert.deepEqual(last().metrics.slice(-2), ['copied', 'shared']);
    for (const {data, headers} of requests.filter(r => r.data?.session)) {
      assert.equal(data.session, session);
      assert.deepEqual(Object.keys(data).sort(), ['day', 'metrics', 'session']);
      assert(!/(first|second)-story|\/stories\//.test(JSON.stringify(data)));
      assert.equal(headers.origin, origin);
      assert.equal(headers.referer, origin + '/');
      assert.equal(headers.cookie, undefined);
    }

    await page.evaluate(() => {
      const state = JSON.parse(sessionStorage.getItem('aiher:reading-v1'));
      state.last -= 31 * 60000;
      sessionStorage.setItem('aiher:reading-v1', JSON.stringify(state));
      const yesterday = new Date(Date.parse(state.day) - 86400000).toISOString().slice(0, 10);
      localStorage.setItem('aiher:visit-day', yesterday + ',0');
    });
    await Promise.all([reported('returning_7d'), go(first)]);
    assert.notEqual(last().session, session);
    assert.deepEqual(last().metrics, ['history_available', 'returning_7d']);
    assert.deepEqual(errors, []);
    console.log('Browser OK: opt-out, visibility, ordinary links, navigation, reload, hidden tab, cache restore, distinct story, share, retention and privacy.');
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
