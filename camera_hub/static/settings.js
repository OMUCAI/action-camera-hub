export function setupSettings($, element, api) {
  let cameras = [], rows = [], controls = {}, busy = false, generation = 0;
  let presets = [], saving = false;
  const picker = $('presets');
  const presetStatus = $('preset-status');
  function listPresets(items, current = picker.value) {
    presets = items;
    picker.replaceChildren(new Option('Saved presets', ''), ...items.map(p => new Option(p.name, p.name)));
    picker.value = items.some(p => p.name === current) ? current : '';
  }

  async function changePresets(remove) {
    const session = generation;
    const name = remove ? picker.value : $('preset-name').value.trim();
    if (!name || saving || busy) return;
    if (remove && !confirm(`Delete preset “${name}”?`)) return;
    saving = true;
    render();
    try {
      const items = remove
        ? await api('/api/presets?name=' + encodeURIComponent(name), {method: 'DELETE'})
        : await api('/api/presets', {method: 'POST', body: JSON.stringify({name, values: edits()})});
      if (session !== generation) return;
      listPresets(items, name);
      if (!remove) $('preset-name').value = '';
      presetStatus.textContent = remove ? 'Preset deleted.' : 'Preset saved on the hub.';
    } catch (error) {
      if (session === generation) presetStatus.textContent = error.message;
    } finally {
      saving = false;
      render();
    }
  }
  picker.onchange = () => { presetStatus.textContent = ''; render(); };
  $('preset-form').onsubmit = event => { event.preventDefault(); changePresets(false); };
  $('preset-delete').onclick = () => changePresets(true);
  $('preset-load').onclick = () => {
    const preset = presets.find(p => p.name === picker.value);
    if (!preset) return;
    for (const [key, field] of fields) field.value = preset.values[key] ?? '';
    presetStatus.textContent = 'Review the edits, then choose Apply settings.';
    render();
  };
  const selected = new Set();
  const fields = new Map();
  const name = id => cameras.find(c => c.id === id)?.name || id;
  const targets = () => rows.filter(row => selected.has(row.id));
  const edits = () => Object.fromEntries([...fields].filter(([, field]) => field.value !== '')
    .map(([key, field]) => [key, Number(field.value)]));
  const label = (key, value) => controls[key]?.options[value] ?? (value == null ? 'Unavailable' : `Option ${value}`);

  function buildFields() {
    for (const [key, control] of Object.entries(controls)) {
      if (key === 'mode' || fields.has(key)) continue;
      const wrapper = element('label', control.label);
      const field = element('select');
      field.id = `setting-${key}`;
      field.add(new Option('Keep current', ''));
      const options = Object.entries(control.options);
      if (['fps', 'ev', 'iso_min', 'iso_max'].includes(key)) {
        options.sort((a, b) => (parseFloat(a[1]) || 0) - (parseFloat(b[1]) || 0));
      }
      for (const [value, text] of options) field.add(new Option(text, value));
      field.onchange = render;
      fields.set(key, field);
      wrapper.append(field);
      $(['resolution', 'fps', 'fov'].includes(key) ? 'video-fields' : 'exposure-fields').append(wrapper);
    }
  }

  function render() {
    const chosen = targets();
    const ready = chosen.length && !busy && chosen.every(row => row.values.mode === 1);
    const values = edits();
    const manual = chosen.some(row => (values.shutter ?? row.values.shutter) > 0);
    const unavailable = Object.keys(values).some(key => chosen.some(row => row.values[key] == null));
    const conflict = manual && values.ev != null;
    $('settings-refresh').disabled = busy || !cameras.length;
    $('mode-pro').disabled = busy || !chosen.some(row => row.values.mode === 0);
    $('mode-easy').disabled = busy || !chosen.some(row => row.values.mode === 1);
    $('settings-hint').textContent = !chosen.length ? 'Select an idle camera.' : !ready && !busy
      ? 'Switch selected cameras to Pro to edit video settings. Switching loads the camera’s saved preset.'
      : manual ? 'Choose Auto shutter to adjust exposure compensation.'
      : 'Available combinations depend on the camera preset. Switching controls loads its saved preset.';
    for (const [key, field] of fields) {
      const current = [...new Set(chosen.map(row => label(key, row.values[key])))];
      field.options[0].text = current.length ? `Keep · ${current.length > 1 ? 'Mixed' : current[0]}` : 'Keep current';
      field.disabled = !ready || chosen.some(row => row.values[key] == null) ||
        (key === 'ev' && manual && !conflict);
      field.classList.toggle('edited', field.value !== '');
    }
    const count = Object.keys(values).length;
    const isoMin = parseInt(label('iso_min', values.iso_min));
    const isoMax = parseInt(label('iso_max', values.iso_max));
    const invalidRange = isoMin > isoMax;
    if (invalidRange) $('settings-hint').textContent = 'ISO minimum exceeds maximum.';
    picker.disabled = saving || busy || !presets.length;
    $('preset-load').disabled = picker.disabled || !picker.value || !ready;
    $('preset-delete').disabled = picker.disabled || !picker.value;
    $('preset-save').disabled = saving || !ready || !count || conflict || invalidRange || unavailable;
    $('settings-count').textContent = `${chosen.length} selected · ${count} edits`;
    $('settings-apply').disabled = !ready || !count || conflict || unavailable || invalidRange || saving;
    $('settings-clear').disabled = busy || !count;
    $('settings-targets').replaceChildren(...rows.map(row => {
      const card = element('label', '', 'setting-camera');
      const check = element('input');
      check.type = 'checkbox';
      check.checked = selected.has(row.id);
      check.disabled = busy || !!row.blocked;
      check.onchange = () => {
        if (check.checked) selected.add(row.id);
        else selected.delete(row.id);
        render();
      };
      const details = element('div');
      details.append(element('strong', name(row.id)));
      if (row.preview && !row.blocked) details.append(element('small', 'Preview pauses during changes and resumes automatically.'));
      if (row.blocked) details.append(element('small', row.blocked, 'warning'));
      if (row.values.mode != null) {
        for (const keys of [['mode', 'resolution', 'fps', 'fov'], ['shutter', 'ev']]) {
          const text = keys.map(k => label(k, row.values[k])).join(' · ');
          details.append(element('small', keys[0] === 'shutter' ? `Shutter ${text} · ISO ${label('iso_min', row.values.iso_min)}–${label('iso_max', row.values.iso_max)}` : text));
        }
      }
      card.append(check, details);
      return card;
    }));
  }

  function clear() {
    for (const field of fields.values()) field.value = '';
    render();
  }

  async function load(values) {
    if (busy || !cameras.length) return;
    const session = generation;
    busy = true;
    const status = $('settings-status');
    status.textContent = values ? 'Applying and verifying settings…' : 'Reading camera settings…';
    const results = $('settings-results');
    results.replaceChildren();
    render();
    try {
      if (values) {
        const data = await api('/api/settings', {method: 'PATCH', body: JSON.stringify({camera_ids: [...selected], values})});
        if (session !== generation) return;
        results.replaceChildren(...data.results.map(item => {
          const changes = item.changed.map(key => `${controls[key].label} → ${label(key, item.values[key])}`);
          return element('p', [name(item.id), item.message, ...changes].join(' · '), item.ok ? '' : 'warning');
        }));
        if (data.ok || values.mode != null) clear();
      }
      const data = await api('/api/settings');
      if (session !== generation) return;
      controls = data.controls;
      listPresets(data.presets);
      rows = data.cameras;
      buildFields();
      for (const row of rows) if (row.blocked) selected.delete(row.id);
      status.textContent = `Last read ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      if (session !== generation) return;
      rows = [];
      selected.clear();
      status.textContent = `${error.message} · Refresh to verify current settings.`;
    } finally {
      if (session === generation) { busy = false; render(); }
    }
  }

  $('settings-refresh').onclick = () => load();
  $('settings-clear').onclick = clear;
  $('settings-apply').onclick = () => load(edits());
  $('mode-pro').onclick = () => load({mode: 1});
  $('mode-easy').onclick = () => load({mode: 0});
  return {
    open() { render(); load(); },
    connect(next) {
      const changed = !!cameras.length !== !!next.length;
      cameras = next;
      if (!changed) return;
      generation++;
      busy = false;
      rows = [];
      selected.clear();
      listPresets([]);
      presetStatus.textContent = '';
      $('preset-form').reset();
      clear();
      $('settings-results').replaceChildren();
      $('settings-status').textContent = 'Connect to read camera settings.';
      if (!$('settings-panel').hidden) load();
    },
  };
}
