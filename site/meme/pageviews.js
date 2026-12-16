/* One PV per visible document. Reading milestones are deduplicated per tab,
   with a new random session after 30 minutes idle or at Beijing midnight. */
(() => {
  'use strict';
  const panel = document.querySelector('[data-pageviews]');
  const canonical = document.querySelector('link[rel="canonical"]');
  if (!panel || !canonical || location.origin !== 'https://aiher.ai') return;

  const path = new URL(canonical.href).pathname;
  const route = location.pathname.replace(/\/index\.html$/, '/');
  const storyId = path === route && /^\/stories\/([a-z0-9-]{3,80})\/$/.exec(path)?.[1];
  const feed = path === '/' && ['/', '/meme/'].includes(route) && document.querySelector('[data-fresh-feed]');
  const tabKey = 'aiher:reading-v1';
  const offKey = 'aiher:stats-off';
  const visitKey = 'aiher:visit-day';
  const dayMs = 86400000;
  const milestones = new Set(['history_available', 'returning_7d', 'fresh_seen', 'fresh_clicked',
    'fresh_opened', 'second_opened', 'copied', 'shared']);
  const visible = () => document.visibilityState === 'visible' && !document.prerendering;
  const mode = new URLSearchParams(location.search).get('stats');
  const automated = navigator.webdriver || /bot|spider|crawler|slurp|headless|lighthouse|playwright|puppeteer|phantomjs|selenium/i.test(navigator.userAgent);
  const privateMode = navigator.globalPrivacyControl || navigator.doNotTrack === '1';
  let counted = false;

  // ?stats=off keeps QA read-only across navigations. ?stats=on clears that
  // choice, but cannot override browser privacy settings or automation checks.
  try {
    if (mode === 'off') {
      sessionStorage.setItem(offKey, '1');
      sessionStorage.removeItem(tabKey);
    } else if (mode === 'on') {
      sessionStorage.removeItem(offKey);
    }
  } catch (_) { /* Storage is optional for the legacy PV counter. */ }

  function readOnly() {
    if (automated || privateMode || !crypto.randomUUID) return true;
    try { return sessionStorage.getItem(offKey) === '1'; }
    catch (_) { return mode === 'off'; }
  }

  async function request(payload) {
    const url = payload ? '/api/stats' : '/api/stats?path=' + encodeURIComponent(path);
    const options = payload ? {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload), keepalive: true
    } : {};
    for (let attempt = 0; attempt < 2; attempt++) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 4000);
      try {
        const response = await fetch(url, {
          ...options, cache: 'no-store', credentials: 'omit',
          referrerPolicy: 'origin', signal: controller.signal
        });
        if (response.ok) return await response.json();
        if (response.status < 500) return null;
      } catch (_) { /* Retry a transient failure with exactly the same body. */ }
      finally { clearTimeout(timer); }
    }
    return null;
  }

  async function count() {
    const data = await request(readOnly() ? null : {path, event: crypto.randomUUID()});
    if (!data || !['total', 'today', 'page'].every(key => Number.isSafeInteger(data[key]) && data[key] >= 0)
        || typeof data.started_at !== 'string') {
      panel.title = '浏览量暂时不可用';
      panel.querySelector('[data-stats-note]').textContent = '统计暂不可用';
      return;
    }
    for (const key of ['total', 'today', 'page']) {
      panel.querySelector('[data-count="' + key + '"]').textContent = data[key].toLocaleString('zh-CN');
    }
    const since = '自 ' + data.started_at.slice(0, 10) + ' 起统计';
    panel.title = since + '页面浏览次数，今日按北京时间计算';
    panel.querySelector('[data-stats-note]').textContent = since;
  }

  // No persistent identifier. Remember one local calendar date and whether
  // this browser visited on another day in the preceding seven days.
  function visitMetrics(day) {
    try {
      const [previous, returned] = (localStorage.getItem(visitKey) || '').split(',');
      const gap = (Date.parse(day) - Date.parse(previous)) / dayMs;
      const returning = previous === day ? returned === '1' : gap >= 1 && gap <= 7;
      localStorage.setItem(visitKey, day + ',' + Number(returning));
      return returning ? ['history_available', 'returning_7d'] : ['history_available'];
    } catch (_) { return []; }
  }

  function reading(action, target) {
    // A native share sheet can finish while the originating page is hidden.
    const success = action === 'copy' || action === 'share';
    if ((!visible() && !(success && counted)) || readOnly()) return;
    const now = Date.now();
    const day = new Date(now + 8 * 3600000).toISOString().slice(0, 10);
    // Re-read on every action, including back/forward cache restores.
    let raw, state;
    try { raw = sessionStorage.getItem(tabKey); }
    catch (_) { return; }
    try { state = JSON.parse(raw); }
    catch (_) { state = null; }
    const fresh = !state || state.day !== day || !/^[0-9a-f-]{36}$/.test(state.session) ||
      !Array.isArray(state.metrics) || !state.metrics.every(key => milestones.has(key)) ||
      !(now >= state.last && now - state.last < 30 * 60000);
    if (fresh) state = {session: crypto.randomUUID(), day, metrics: visitMetrics(day)};
    const flags = new Set(state.metrics);
    if (action === 'seen' || action === 'click' || (action === 'visit' && target)) flags.add('fresh_seen');
    if (action === 'click') {
      flags.add('fresh_clicked');
      if (target && !flags.has('fresh_opened')) state.pending = target;
    }
    if (action === 'next' && target && state.first && target !== state.first) {
      state.next = target;
    }
    if (action === 'visit') {
      // A click alone never implies an open. Only the visible canonical
      // destination can confirm the first and a subsequent distinct story.
      if (storyId && storyId === state.pending) {
        flags.add('fresh_opened');
        state.first = storyId;
      } else if (storyId && state.first && state.next === storyId && storyId !== state.first) {
        flags.add('second_opened');
        delete state.first;
      }
      delete state.pending;
      delete state.next;
    }
    if (success) flags.add(action === 'copy' ? 'copied' : 'shared');
    const changed = fresh || flags.size !== state.metrics.length;
    state.last = now;
    state.metrics = [...flags];
    try { sessionStorage.setItem(tabKey, JSON.stringify(state)); }
    catch (_) { return; } // Without tab storage, don't invent a session per page.
    // Cumulative snapshots survive a lost click request or out-of-order arrival.
    // Story ids and timestamps remain in the tab and never enter this payload.
    if (changed) void request({session: state.session, day, metrics: state.metrics});
  }

  function storyLink(link) {
    return link && link.origin === location.origin && link.dataset.storyId &&
      link.pathname === '/stories/' + link.dataset.storyId + '/';
  }

  function inView(link) {
    const rect = link.getBoundingClientRect();
    const style = getComputedStyle(link);
    if (!rect.width || !rect.height || style.visibility !== 'visible' || Number(style.opacity) === 0) return false;
    const width = Math.max(0, Math.min(innerWidth, rect.right) - Math.max(0, rect.left));
    const height = Math.max(0, Math.min(innerHeight, rect.bottom) - Math.max(0, rect.top));
    return width * height >= rect.width * rect.height * 0.25;
  }

  const links = feed ? [...feed.querySelectorAll('a[data-story-id]')].filter(storyLink) : [];
  function exposure() {
    if (visible() && links.some(inView)) reading('seen');
  }

  function visit() {
    if (!visible()) return;
    if (!counted) {
      counted = true;
      void count();
    }
    reading('visit', links.some(inView));
  }

  // A back/forward navigation or a pasted URL alone is not a second choice.
  // Register the intended destination locally, then require that article to open.
  window.addEventListener('click', event => {
    if (!event.isTrusted || event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey) return;
    const a = event.target.closest?.('a[href]');
    if (!a || a.origin !== location.origin || a.hasAttribute('download') ||
        (a.target && a.target !== '_self')) return;
    const id = /^\/stories\/([a-z0-9-]{3,80})\/$/.exec(a.pathname)?.[1];
    if (id && inView(a)) reading('next', id);
  });

  if (links.length) {
    if ('IntersectionObserver' in window) {
      const observer = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.intersectionRatio >= 0.25 && inView(entry.target))) reading('seen');
      }, {threshold: 0.25});
      links.forEach(link => observer.observe(link));
    } else {
      window.addEventListener('scroll', exposure, {passive: true});
      window.addEventListener('resize', exposure);
    }
    function activate(event) {
      if (!event.isTrusted || event.defaultPrevented || event.button !== (event.type === 'click' ? 0 : 1)) return;
      const link = event.target.closest?.('a[data-story-id]');
      if (!links.includes(link) || !inView(link) || link.hasAttribute('download')) return;
      const sameTab = event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey &&
        !event.altKey && (!link.target || link.target === '_self');
      reading('click', sameTab ? link.dataset.storyId : null);
    }
    window.addEventListener('click', activate);
    window.addEventListener('auxclick', activate);
  }

  window.addEventListener('aiher:share', event => {
    const {id, method} = event.detail || {};
    if (typeof id !== 'string' || !/^[a-z0-9-]{3,80}$/.test(id) || !['copy', 'share'].includes(method)) return;
    if (id === storyId || storyLink(document.querySelector('a[data-story-id="' + id + '"]'))) reading(method);
  });
  document.addEventListener('visibilitychange', visit);
  document.addEventListener('prerenderingchange', visit);
  window.addEventListener('pageshow', event => { if (event.persisted) visit(); });
  visit();
})();
