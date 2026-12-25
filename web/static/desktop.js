const message = document.getElementById('message');
document.querySelectorAll('[data-action]').forEach(button => button.addEventListener('click', async () => {
  const buttons = document.querySelectorAll('button');
  buttons.forEach(b => b.disabled = true);
  message.hidden = false;
  message.className = '';
  message.textContent = 'Working… A file picker may open in front of this window.';
  try {
    const response = await fetch('/desktop/action/' + button.dataset.action, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({league: document.getElementById('league')?.value,
                            mode: document.getElementById('mode').value})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'The action could not finish.');
    message.textContent = result.message;
    if (result.reload) setTimeout(() => location.reload(), 1200);
  } catch (error) {
    message.className = 'error'; message.textContent = error.message;
  } finally { buttons.forEach(b => b.disabled = false); }
}));
async function poll() {
  try {
    const data = await fetch('/desktop/status').then(r => r.json());
    document.getElementById('sync-status').textContent = data.mode === 'off'
      ? 'Automatic sync is off.'
      : `${data.message || 'Waiting for the first sync'}${data.updated_at ? ' · ' + new Date(data.updated_at).toLocaleString() : ''}`;
  } catch (_) { document.getElementById('sync-status').textContent = 'Waiting for the local app…'; }
}
poll(); setInterval(poll, 5000);

// Paint an indeterminate indicator before requesting the potentially slow first
// dashboard page. This is real pending-navigation feedback, not a fake percentage.
const dashboardLoading = document.getElementById('dashboard-loading');
let dashboardNavigating = false;
function resetDashboardLoading() {
  dashboardNavigating = false;
  dashboardLoading.hidden = true;
  document.getElementById('open-dashboard')?.removeAttribute('aria-disabled');
}
window.addEventListener('pageshow', resetDashboardLoading);
document.addEventListener('click', event => {
  const link = event.target.closest('#open-dashboard');
  if (!link || event.defaultPrevented || event.button !== 0 ||
      event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (dashboardNavigating) return;
  dashboardNavigating = true;
  dashboardLoading.hidden = false;
  link.setAttribute('aria-disabled', 'true');
  let started = false;
  const navigate = () => {
    if (started || !dashboardNavigating) return;
    started = true;
    clearTimeout(fallback);
    location.assign(link.href);
  };
  // Two animation frames allow a paint first; the fallback also handles a
  // minimized or backgrounded native window where animation frames may pause.
  const fallback = setTimeout(navigate, 120);
  requestAnimationFrame(() => requestAnimationFrame(navigate));
});
