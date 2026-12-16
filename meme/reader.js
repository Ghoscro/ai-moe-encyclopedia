(() => {
  'use strict';
  const archive = document.querySelector('.archive-switch');
  if (archive) {
    const groups = Array.from(document.querySelectorAll('.index-day'));
    const buttons = Array.from(archive.querySelectorAll('[data-range]'));
    const status = archive.querySelector('[role=status]');
    const setRange = (range) => {
      const now = Date.now() + 8 * 3600 * 1000;
      const first = new Date(now - 6 * 86400000).toISOString().slice(0, 10);
      const last = new Date(now).toISOString().slice(0, 10);
      let total = 0;
      for (const group of groups) {
        const date = group.dataset.date;
        group.hidden = range === 'week' && (!date || date < first || date > last);
        if (!group.hidden) total += group.querySelectorAll('a').length;
      }
      for (const b of buttons) b.setAttribute('aria-pressed', String(range === b.dataset.range));
      status.textContent = total ? '共 ' + total + ' 篇' : '这几天还没有新梗，翻翻往期吧。';
    };
    for (const b of buttons) b.addEventListener('click', () => {
      history.replaceState(null, '', b.dataset.range === 'all' ? '#all' : '#week');
      setRange(b.dataset.range);
    });
    const syncRange = () => setRange(location.hash === '#all' ? 'all' : 'week');
    window.addEventListener('hashchange', syncRange);
    syncRange();
    archive.hidden = false;
  }

  const shareBar = document.querySelector('.share-bar');
  const article = document.querySelector('[data-reader-id]');
  if (!shareBar || !article) return;
  const link = document.querySelector('link[rel=canonical]').href;
  const fallback = shareBar.querySelector('input');
  const status = shareBar.querySelector('[role=status]');
  const share = shareBar.querySelector('[data-share]');
  const success = method => {
    fallback.hidden = true;
    status.textContent = method === 'copy' ? '链接已复制' : '已分享';
    window.dispatchEvent(new CustomEvent('aiher:share', {detail: {id: article.dataset.readerId, method}}));
  };
  const showLink = () => {
    fallback.value = link;
    fallback.hidden = false;
    fallback.focus();
    fallback.select();
    status.textContent = '选中下方链接即可手动复制';
  };
  shareBar.querySelector('[data-copy]').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(link); success('copy'); }
    catch (_) { showLink(); }
  });
  if (navigator.share) {
    share.hidden = false;
    share.addEventListener('click', async () => {
      try { await navigator.share({title: article.querySelector('h1').textContent, url: link}); success('share'); }
      catch (error) { if (error.name !== 'AbortError') showLink(); }
    });
  }
  shareBar.hidden = false;
})();
