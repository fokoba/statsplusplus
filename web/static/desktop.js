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
