/* The themed scripts run first and retain their own filters, comics and archive tools. */
(() => {
  'use strict';
  const find = selector => document.querySelector(selector);
  const query = find('#query');
  const section = find('.community-submissions');
  const cards = [...document.querySelectorAll('.community-entry[id]')];
  if (!query || !section || !cards.length || section.hasAttribute('data-reader')) return;

  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    if (tag === 'button') node.type = 'button';
    return node;
  };
  const normalize = text => text.normalize('NFKC').toLocaleLowerCase().replace(/\s+/g, '');
  const entries = [...document.querySelectorAll('.entry')];
  const clear = find('#clear');
  const random = find('.random');
  const results = find('#results');
  const statusBar = results.closest('.result-row');
  const statusHome = document.createComment('Original result row');
  statusBar?.before(statusHome);
  const selectedKind = () => find('[data-filter][aria-pressed="true"]')?.dataset.filter || 'all';
  const all = find('[data-filter="all"]');
  all.textContent = '全部';
  const hasOriginalFilter = Boolean(find('[data-filter="original"]'));
  const firstPage = 4;
  const batch = 8;
  let limit = firstPage;
  let matches = [];

  // Index before folding. A title, tag, credit or sentence deep in the story is searchable.
  const stories = cards.map(card => {
    const title = card.querySelector('h3');
    const text = title.textContent.trim();
    const index = normalize(card.textContent);
    const link = card.querySelector('a[data-story-id]');
    const details = make('details', 'reader-body');
    const toggle = make('summary', '', '展开全文');
    details.append(toggle);
    details.addEventListener('toggle', () => {
      toggle.textContent = details.open ? '收起全文' : '展开全文';
    });
    const intro = card.querySelector('.community-summary');
    const meta = card.querySelector('small');
    const titleLink = make('a', 'reader-story', text);
    titleLink.href = link.getAttribute('href');
    title.replaceChildren(titleLink);
    const actions = make('div', 'reader-actions');
    actions.append(meta, link);
    details.append(...[...card.children].filter(node => node !== title && node !== intro));
    card.replaceChildren(actions, title, intro, details);
    // Older themes have only event and community tabs. Others separate original comics.
    let category = card.dataset.kind;
    if (category === 'sourced') category = 'event';
    if (category === 'original' && !hasOriginalFilter) category = 'community';
    return {card, index, details, link, text, category};
  });

  const ribbon = make('div', 'reader-ribbon');
  const latest = make('a', 'reader-latest');
  const jump = make('a', 'reader-jump');
  const label = make('span', '', '最新玩家梗');
  const teaser = make('strong', '');
  latest.append(label, teaser);
  jump.href = '#community-title';
  ribbon.append(latest, jump);
  find('.hero').before(ribbon);

  const heading = find('#community-title');
  heading.textContent = '玩家新梗';
  heading.tabIndex = -1;
  const toolbar = make('div', 'reader-toolbar');
  const count = make('span', 'reader-count');
  const reset = make('button', 'reader-reset', '清除筛选');
  const list = make('div', 'reader-list');
  const more = make('button', 'reader-more');
  list.id = 'reader-list';
  more.setAttribute('aria-controls', list.id);
  toolbar.append(heading, count, reset);
  list.append(...cards);
  section.replaceChildren(toolbar, list, more);
  section.setAttribute('data-reader', '');
  // The first row spans both columns on themes with a fixed sidebar in row two.
  const main = find('main');
  main.prepend(section);
  main.append(find('.community-strip'));
  const chapters = [...main.children].filter(el => el.matches('section') && el.querySelector('.entry'));
  const activeStyle = getComputedStyle(all);
  const accent = activeStyle.backgroundColor === 'rgba(0, 0, 0, 0)' ? activeStyle.color : activeStyle.backgroundColor;
  for (const node of [section, ribbon]) node.style.setProperty('--reader-accent', accent);

  function render() {
    const term = normalize(query.value);
    const kind = selectedKind();
    const filtered = Boolean(term) || kind !== 'all';
    matches = stories.filter(({category, index}) =>
      (kind === 'all' || kind === category) && index.includes(term));
    const shown = new Set(matches.slice(0, limit));
    for (const story of stories) story.card.hidden = !shown.has(story);
    const n = matches.length;
    section.hidden = !n;
    list.classList.toggle('reader-single', n === 1);
    // Keep the native status and clear button with the results. HY4 has them above main.
    if (statusBar) {
      if (filtered && n) toolbar.append(statusBar);
      else statusHome.after(statusBar);
    }
    reset.hidden = !filtered || Boolean(statusBar);
    count.hidden = filtered && Boolean(statusBar);
    count.textContent = (filtered ? '找到 ' : '共 ') + n + ' 条';
    more.hidden = n <= firstPage;
    more.textContent = n > limit
      ? '再看 ' + Math.min(batch, n - limit) + ' 条　·　' + shown.size + ' / ' + n + ' ↓'
      : '收起列表 ↑';

    const first = matches[0] || stories[0];
    const preview = filtered && n > 0;
    label.textContent = preview ? '找到玩家梗' : '最新玩家梗';
    latest.href = first.link.getAttribute('href');
    teaser.textContent = first.text;
    jump.textContent = (preview ? '查看 ' : '全部 ') + (n || stories.length) + ' 条 ↓';

    // Old themes count only .entry. Merge their live result without rerunning their search.
    const oldHits = entries.filter(entry => !entry.hidden).length;
    for (const chapter of chapters) {
      chapter.classList.toggle('reader-no-entry', Boolean(n && !oldHits));
    }
    if (filtered) {
      results.textContent = '找到 ' + (oldHits + n) + ' 条' + (n && oldHits ? ' · 玩家梗 ' + n + ' 条' : '');
      find('#empty').hidden = oldHits + n > 0;
    }
    random.disabled = oldHits + n === 0;
  }

  function filter() {
    limit = firstPage;
    render();
  }
  query.addEventListener('input', filter);
  for (const button of document.querySelectorAll('[data-filter], #clear, #reset-empty')) {
    button.addEventListener('click', filter);
  }
  reset.addEventListener('click', () => {
    clear.click();
    query.focus();
  });
  query.form.addEventListener('submit', () => {
    render();
    if (matches.length) {
      heading.focus({preventScroll: true});
      heading.scrollIntoView({block: 'start', behavior: 'instant'});
    }
  });
  more.addEventListener('click', () => {
    const previous = limit;
    const expand = previous < matches.length;
    limit = expand ? previous + batch : firstPage;
    render();
    if (expand) matches[previous].card.querySelector('.reader-story').focus();
    else heading.focus();
  });
  jump.addEventListener('click', () => {
    if (section.hidden) clear.click();
  });
  // When a query has only player results, the old random buttons have an empty pool.
  random.addEventListener('click', event => {
    if (!matches.length || entries.some(entry => !entry.hidden)) return;
    event.stopImmediatePropagation();
    const choice = matches[Math.floor(Math.random() * matches.length)];
    if (location.hash === '#' + choice.card.id) reveal();
    else location.hash = choice.card.id;
  }, true);

  function reveal() {
    let id;
    try { id = decodeURIComponent(location.hash.slice(1)); } catch { return; }
    const story = stories.find(item => item.card.id === id);
    if (!story) {
      const target = document.getElementById(id);
      if (target?.closest('.reader-no-entry')) {
        clear.click();
        target.scrollIntoView({block: 'start', behavior: 'instant'});
      } else if (target?.matches('.entry')) render();
      return;
    }
    if (!matches.includes(story)) clear.click();
    limit = Math.max(limit, matches.indexOf(story) + 1);
    render();
    story.details.open = true;
    story.card.tabIndex = -1;
    story.card.focus({preventScroll: true});
    requestAnimationFrame(() => story.card.scrollIntoView({block: 'start', behavior: 'instant'}));
  }
  render();
  reveal();
  window.addEventListener('hashchange', reveal);
  window.addEventListener('load', reveal, {once: true});

  // Autocomplete is off in these themes. Restore only this history entry on Back.
  document.addEventListener('click', event => {
    if (!event.target.closest('.reader-story, .reader-latest, .reader-actions a')) return;
    const roleSearch = {query: query.value, kind: selectedKind(), limit};
    history.replaceState({...history.state, roleSearch}, '');
  });
  window.addEventListener('pageshow', event => {
    const saved = history.state?.roleSearch;
    if (!saved || event.persisted || performance.getEntriesByType('navigation')[0]?.type !== 'back_forward') return;
    query.value = saved.query;
    const button = [...document.querySelectorAll('[data-filter]')].find(b => b.dataset.filter === saved.kind);
    button?.click();
    limit = saved.limit;
    render();
  });
})();
