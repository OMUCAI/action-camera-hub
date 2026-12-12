function bytes(value) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  const scale = Math.min(4, Math.floor(Math.log2(Math.max(1, value)) / 10));
  return `${(value / 1024 ** scale).toFixed(scale ? 1 : 0)} ${units[scale]}`;
}

export function setupMedia($, element, api) {
  let cameras = [], cards = [], files = [], jobs = [];
  let requestNumber = 0, applied = 0;
  let local = false, generation = 0, scanning = false, polling = false;
  const selected = new Set();
  const cameraName = id => cameras.find(camera => camera.id === id)?.name || id;
  const visible = () => (local ? files : cards).filter(item => !$('filter').value || item.camera === $('filter').value);
  const active = job => ['queued', 'downloading'].includes(job.state);
  const message = text => { $('media-error').textContent = text; };

  function selection() {
    const inputs = [...$('files').querySelectorAll('input:enabled')];
    $('select-all').disabled = !inputs.length;
    $('select-all').checked = inputs.length > 0 && inputs.every(input => input.checked);
    $('select-all').indeterminate = !$('select-all').checked && inputs.some(input => input.checked);
    $('count').textContent = selected.size ? `${selected.size} selected` : 'Select all';
    $('download').disabled = selected.size === 0;
  }

  function renderFiles() {
    $('selection').hidden = local;
    const saved = new Map(files.map(file => [file.id, file]));
    const pending = new Map(jobs.filter(active).map(job => [job.id, job.state]));
    const rows = visible().sort((a, b) => b.created - a.created).map(item => {
      const row = element('div', '', 'file-row');
      const stored = saved.get(item.id);
      const label = element('label');
      const title = element('span', item.name);
      title.append(element('small', `${cameraName(item.camera)} / ${item.folder}`));
      if (!local) {
        const check = element('input');
        check.type = 'checkbox';
        check.value = item.id;
        check.disabled = !!stored || pending.has(item.id);
        check.checked = selected.has(item.id);
        check.onchange = () => {
          if (check.checked) selected.add(item.id);
          else selected.delete(item.id);
          selection();
        };
        label.append(check);
      }
      label.append(title);
      row.append(label, element('small', new Date(item.created * 1000).toLocaleString()));
      if (stored) {
        const size = element('small', bytes(stored.size));
        size.title = `SHA-256 ${stored.sha256}`;
        const action = element('button', /\.mp4$/i.test(item.name) ? 'Play' : 'Open');
        action.onclick = () => play(item);
        row.append(size, action);
      } else {
        row.append(element('small', pending.get(item.id) || 'On SD'));
      }
      return row;
    });
    let empty = local ? 'No local files yet. Select files on SD cards to download.' : 'No files found on this selection.';
    if (scanning && !local) empty = 'Reading SD cards…';
    if (!cameras.length) empty = 'Connect to access media.';
    $('files').replaceChildren(...(rows.length ? rows : [element('p', empty, 'empty')]));
    selection();
  }

  function update(data) {
    const changed = files.length !== data.files.length || data.files.some((file, i) => file.id !== files[i]?.id) ||
      jobs.length !== data.jobs.length ||
      data.jobs.some((job, i) => job.state !== jobs[i]?.state || job.id !== jobs[i]?.id);
    files = data.files;
    jobs = data.jobs;
    for (const file of files) selected.delete(file.id);
    for (const job of jobs.filter(active)) selected.delete(job.id);
    $('storage').textContent = `${files.length} local · ${bytes(data.free)} free on host`;
    if (changed) renderFiles();
    $('transfers').hidden = !jobs.length;
    $('jobs').replaceChildren(...jobs.map(job => {
      const row = element('div', '', 'job');
      const progress = element('progress');
      progress.max = job.size || 1;
      progress.value = job.received;
      row.append(element('span', `${cameraName(job.camera)} / ${job.name}`), progress,
        element('small', job.state === 'failed' ? job.error : `${job.state} · ${bytes(job.received)}`));
      if (job.state !== 'saved') {
        const button = element('button', active(job) ? 'Cancel' : 'Retry');
        button.onclick = () => active(job) ? request(`/api/downloads/${job.id}`, {method: 'DELETE'}) : enqueue([job.id]);
        row.append(button);
      }
      return row;
    }));
  }

  async function request(path = '/api/media', options) {
    const current = generation;
    try {
      const serial = ++requestNumber;
      const result = await api(path, options);
      if (current !== generation) return;
      if (!result.jobs || serial < applied) return request();
      applied = serial;
      update(result);
    } catch (error) {
      if (current === generation) message(error.message);
    }
  }

  async function scan() {
    if (!cameras.length || (scanning && !local)) return;
    message('');
    request();
    if (local) return;
    const current = generation;
    scanning = true;
    $('rescan').disabled = true;
    cards = [];
    selected.clear();
    renderFiles();
    const errors = [];
    await Promise.all(cameras.map(async camera => {
      try {
        const clips = await api(`/api/cameras/${camera.id}/media`);
        if (current === generation) cards.push(...clips);
      } catch (error) {
        errors.push(`${camera.name} · ${error.message}`);
      }
      if (current === generation && !local) renderFiles();
    }));
    if (current !== generation) return;
    scanning = false;
    $('rescan').disabled = false;
    if (!local) message(errors.join('  /  '));
    renderFiles();
  }

  async function enqueue(ids) {
    const current = generation;
    for (let i = 0; i < ids.length && current === generation; i += 500) {
      await request('/api/downloads', {method: 'POST', body: JSON.stringify({ids: ids.slice(i, i + 500)})});
    }
  }

  async function play(item) {
    const current = generation;
    try {
      const {url} = await api(`/api/media/${item.id}/play`, {method: 'POST'});
      if (current !== generation) return;
      $('playing').textContent = `${cameraName(item.camera)} / ${item.name}`;
      $('original').href = url;
      $('original').download = item.name;
      $('play-error').textContent = '';
      const video = /\.mp4$/i.test(item.name);
      if (video || /\.jpe?g$/i.test(item.name)) {
        const player = element(video ? 'video' : 'img');
        player.controls = true;
        player.autoplay = true;
        player.playsInline = true;
        player.onerror = () => {
          $('play-error').textContent = 'Playback failed. Reopen to renew access or save the original for a compatible player.';
        };
        player.src = url;
        $('screen').replaceChildren(player);
      }
      $('viewer').showModal();
    } catch (error) { message(error.message); }
  }

  $('close-player').onclick = () => $('viewer').close();
  $('viewer').onclose = () => {
    $('screen').querySelector('video')?.pause();
    $('screen').replaceChildren();
    $('original').removeAttribute('href');
  };
  $('select-all').onchange = () => {
    for (const input of $('files').querySelectorAll('input:enabled')) {
      input.checked = $('select-all').checked;
      if (input.checked) selected.add(input.value);
      else selected.delete(input.value);
    }
    selection();
  };
  $('filter').onchange = () => { selected.clear(); renderFiles(); };
  $('download').onclick = () => enqueue([...selected]);
  $('rescan').onclick = scan;
  function source(useLocal) {
    local = useLocal;
    $('rescan').disabled = !cameras.length || (!local && scanning);
    $('sd').setAttribute('aria-pressed', !local);
    $('local').setAttribute('aria-pressed', local);
    selected.clear();
    message('');
    renderFiles();
    scan();
  }
  $('sd').onclick = () => source(false);
  $('local').onclick = () => source(true);
  setInterval(async () => {
    if ($('media-panel').hidden || !cameras.length || polling || !jobs.some(active)) return;
    polling = true;
    await request();
    polling = false;
  }, 1000);

  return {
    play,
    open() { renderFiles(); scan(); },
    connect(next) {
      if (!!next.length === !!cameras.length) return;
      generation++;
      cameras = next;
      cards = []; files = []; jobs = [];
      selected.clear();
      scanning = false;
      $('rescan').disabled = !cameras.length;
      $('viewer').close();
      $('filter').replaceChildren(new Option('All cameras', ''), ...cameras.map(c => new Option(c.name, c.id)));
      $('storage').textContent = '';
      $('transfers').hidden = true;
      message('');
      renderFiles();
      if (!$('media-panel').hidden) scan();
    },
  };
}
