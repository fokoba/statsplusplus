// A secondary computer reloads its current view after a new local snapshot.
(() => {
  let revision;
  async function poll() {
    try {
      const data = await fetch('/desktop/status').then(r => r.json());
      if (data.mode !== 'receive') return;
      const refresh = document.getElementById('refresh-btn');
      if (refresh) { refresh.disabled = true; refresh.title = 'Updates arrive from your Mac'; }
      if (revision && data.revision && revision !== data.revision) location.reload();
      revision = data.revision || revision;
    } catch (_) { /* Keep the last loaded view while offline. */ }
  }
  poll(); setInterval(poll, 10000);
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || link.target === '_blank' || event.ctrlKey || event.metaKey) return;
    const target = new URL(link.href, location.href);
    if (target.origin !== location.origin || target.pathname === location.pathname) return;
    let indicator = document.getElementById('desktop-loading');
    if (!indicator) {
      indicator = document.createElement('div');
      indicator.id = 'desktop-loading'; indicator.setAttribute('role', 'status');
      indicator.style.cssText = 'position:fixed;top:0;left:0;right:0;padding:9px 18px;background:#d4ed91;color:#172218;text-align:center;font:600 14px system-ui;z-index:99999';
      document.body.append(indicator);
    }
    indicator.textContent = 'Loading dashboard…';
  });
})();
