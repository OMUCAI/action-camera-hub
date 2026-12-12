const states = {
  ready: 'Ready', starting: 'Starting', recording: 'Recording', check_capture: 'Check capture',
  archiving: 'Archiving', archived: 'Archived', incomplete: 'Incomplete', uncertain: 'Verify recording',
  discovering: 'Reading SD card', importing: 'Downloading', failed: 'Transfer failed',
  missing: 'No confirmed clips', skipped: 'Skipped',
};
const date = value => new Date(value).toLocaleString();

export function setupExperiments($, element, api, media) {
  const form = $('session-form');
  const panel = $('session-detail');
  const history = $('session-list');
  const notice = $('experiment-status');
  let cameras = [], sessions = [], selected, busy = false, loading = false, generation = 0;

  function button(text, click, style = '') {
    const node = element('button', text, style);
    node.disabled = busy;
    node.onclick = click;
    return node;
  }

  function exportManifest(session) {
    const blob = new Blob([JSON.stringify(session, null, 2)], {type: 'application/json'});
    const link = document.createElement('a');
    link.download = `${session.id}.json`;
    link.href = URL.createObjectURL(blob);
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  }

  function detail(session) {
    const header = element('div', '', 'toolbar');
    header.append(element('h2', session.name), element('strong', states[session.state], `state ${session.state}`));
    const info = element('small', [session.external_id, session.id].filter(Boolean).join(' · '));
    panel.replaceChildren(header, info);
    if (session.notes) panel.append(element('p', session.notes, 'experiment-notes'));
    const times = [session.started_at && `Started ${date(session.started_at)}`,
      session.stopped_at && `Stopped ${date(session.stopped_at)}`];
    if (session.started_at) panel.append(element('p', times.filter(Boolean).join(' · ')));
    const actions = element('div', '', 'toolbar-actions');
    const action = (text, key, style) => button(text, () => submit(`/api/sessions/${session.id}/${key}`), style);
    if (session.state === 'ready') actions.append(action('Start recording', 'start', 'primary'));
    if (['recording', 'check_capture'].includes(session.state)) {
      actions.append(action('Stop & archive', 'stop', 'primary'));
    }
    if (session.cameras.some(row => ['failed', 'missing'].includes(row.state))) {
      actions.append(action('Retry archive', 'retry'));
    }
    if (session.cameras.some(row => row.state === 'missing')) {
      actions.append(button('Release missing cameras', () => {
        if (confirm('End SD discovery for missing cameras? Recover any remaining clips manually in Media.')) {
          submit(`/api/sessions/${session.id}/release`);
        }
      }));
    }
    if (session.state === 'archived') actions.append(action('Verify files', 'verify'));
    actions.append(button('Export JSON', () => exportManifest(session)));
    panel.append(actions);
    const report = session.verification;
    if (report) {
      const failures = report.files.filter(file => file.status !== 'verified');
      panel.append(element('p', `SHA-256 · ${report.files.length - failures.length}/${report.files.length} verified · ${date(report.at)}`));
      for (const file of failures) {
        panel.append(element('p', `${file.camera} · ${file.name} · ${file.status}`, 'warning'));
      }
    }
    for (const row of session.cameras) {
      const section = element('div', '', 'experiment-camera');
      const heading = element('div', '', 'toolbar');
      heading.append(element('strong', row.name), element('small', states[row.state]));
      section.append(heading);
      const settings = row.settings_display;
      if (settings?.resolution) {
        section.append(element('small', [settings.resolution, settings.fps, settings.fov, settings.ev].filter(Boolean).join(' · ')));
      }
      if (row.error) section.append(element('p', row.error, 'warning'));
      for (const file of row.files) {
        const line = element('div', '', 'toolbar');
        const bytes = file.size || file.received;
        line.append(element('span', file.name), element('small', `${file.state} · ${(bytes / 1048576).toFixed(2)} MiB`));
        if (file.state === 'saved') line.append(button('Play', () => media.play(file)));
        section.append(line);
      }
      panel.append(section);
    }
  }

  function render() {
    $('session-create').disabled = $('session-new').disabled = busy || !cameras.length;
    history.replaceChildren(...sessions.map(session => {
      const node = button('', () => { selected = session.id; notice.textContent = ''; render(); });
      node.setAttribute('aria-pressed', selected === session.id);
      node.append(element('strong', session.name), element('small', `${states[session.state]} · ${date(session.created_at)}`));
      return node;
    }));
    const current = sessions.find(session => session.id === selected);
    form.hidden = !!current;
    panel.hidden = !current;
    if (current) detail(current);
  }

  async function open() {
    if (loading || busy || !cameras.length) return;
    const version = generation;
    loading = true;
    try {
      const data = await api('/api/sessions');
      if (version !== generation || busy) return;
      if (JSON.stringify(sessions) !== JSON.stringify(data)) {
        sessions = data;
        if (selected === undefined) selected = sessions[0]?.id;
        render();
      }
    } catch (error) {
      if (version === generation) notice.textContent = error.message;
    } finally { loading = false; }
  }

  async function submit(path, body) {
    if (busy) return;
    const version = ++generation;
    busy = true;
    const verifying = path.endsWith('/verify');
    notice.textContent = verifying ? 'Verifying local files…' : body ? 'Creating session…' : 'Waiting for cameras…';
    render();
    try {
      const result = await api(path, {method: 'POST', body: JSON.stringify(body)});
      if (version !== generation) return;
      const session = verifying ? {...sessions.find(s => s.id === selected), verification: result} : result;
      if (body) form.reset();
      selected = session.id;
      sessions = [session, ...sessions.filter(s => s.id !== session.id)];
      notice.textContent = '';
    } catch (error) {
      if (version === generation) notice.textContent = error.message;
    } finally {
      if (version === generation) { busy = false; render(); open(); }
    }
  }

  $('session-new').onclick = () => { selected = null; notice.textContent = ''; render(); $('experiment-name').focus(); };
  form.onsubmit = event => {
    event.preventDefault();
    const ids = [...form.querySelectorAll('input:checked')].map(input => input.value);
    const name = $('experiment-name').value.trim();
    if (!name || !ids.length) { notice.textContent = 'Enter a name and select at least one camera.'; return; }
    submit('/api/sessions', {name, camera_ids: ids, notes: $('experiment-notes').value,
      external_id: $('experiment-run').value.trim() || null});
  };
  setInterval(() => { if (!$('experiments-panel').hidden) open(); }, 2000);
  return {
    open,
    connect(next) {
      if (!next.length && cameras.length) {
        generation++;
        sessions = [];
        selected = undefined;
        busy = false;
        panel.replaceChildren();
        form.reset();
      }
      if (!!next.length !== !!cameras.length || !$('experiment-targets').childElementCount) {
        cameras = next;
        notice.textContent = next.length ? '' : 'Connect to manage experiments.';
        $('experiment-targets').replaceChildren(...next.map(camera => {
          const label = element('label');
          const input = element('input');
          input.type = 'checkbox';
          input.value = camera.id;
          label.append(input, camera.name);
          return label;
        }));
        render();
        if (!$('experiments-panel').hidden) open();
      }
    },
  };
}
