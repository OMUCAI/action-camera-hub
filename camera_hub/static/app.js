import { setupExperiments } from './experiments.js?v=72';
import { setupMedia } from './media.js?v=72';
import { setupSettings } from './settings.js?v=72';
const $ = id => document.getElementById(id);
const cameraWorkspace = $('camera-workspace');
const views = new Map();
const previewRequests = new Set();
let cameras = [], busy = false, refreshing = false, token = '', healthy = false;
let registryLoaded = false;
let featuredCameraId = null;
const powerRequests = new Map();
const powerResults = new Map();

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function cameraLabel(camera) {
  const index = Number(camera.id.match(/(\d+)$/)?.[1]);
  return `Camera ${Number.isFinite(index) && index > 0 ? String(index).padStart(2, '0') : camera.id}`;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  const body = await response.json();
  if (!response.ok) {
    throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (${response.status})`);
  }
  return body;
}

const media = setupMedia($, element, api);
const settings = setupSettings($, element, api);
const experiments = setupExperiments($, element, api, media);
const otherPanels = { experiments, settings, media };
const tabs = ['control', 'live', ...Object.keys(otherPanels)];
for (const tab of tabs) {
  $(`${tab}-tab`).onclick = () => openTab(tab);
}

function openTab(tab) {
  for (const key of tabs) $(`${key}-tab`).setAttribute('aria-pressed', key === tab);
  for (const key of Object.keys(otherPanels)) $(`${key}-panel`).hidden = key !== tab;
  cameraWorkspace.hidden = tab in otherPanels;
  if (cameraWorkspace.hidden) {
    otherPanels[tab].open();
    return;
  }
  cameraWorkspace.dataset.view = tab;
  renderCameraLayout();
  resumePreviews();
}

function renderCameraLayout() {
  const live = cameraWorkspace.dataset.view === 'live';
  const previewCameras = cameras.filter(camera => camera.preview);
  $('preview-toolbar').hidden = !live && registryLoaded && !previewCameras.length;
  $('preview-actions').hidden = registryLoaded && !previewCameras.length;
  if (live && !views.has(featuredCameraId)) {
    featuredCameraId = (previewCameras.find(camera => camera.preview.state === 'live') ??
      previewCameras.find(camera => camera.online) ?? previewCameras[0] ?? cameras[0])?.id ?? null;
  }
  $('cameras').style.setProperty('--camera-count', Math.max(1, cameras.length));
  for (const camera of cameras) {
    const view = views.get(camera.id);
    const featured = live && camera.id === featuredCameraId;
    view.article.classList.toggle('featured', featured);
    view.preview.hidden = !live && !camera.preview;
    view.focusButton.hidden = featured;
    view.fullscreenButton.hidden = !featured;
  }
}

async function toggleFullscreen(image) {
  if (image.classList.contains('preview-expanded')) {
    image.classList.remove('preview-expanded');
    return;
  }
  if (document.fullscreenElement === image) {
    await document.exitFullscreen();
    return;
  }
  if (document.fullscreenEnabled && image.requestFullscreen) {
    try {
      await image.requestFullscreen();
      return;
    } catch {
      // An embedded dashboard can be denied fullscreen by its host.
    }
  }
  if (image.isConnected) image.classList.add('preview-expanded');
}

document.addEventListener('keydown', event => {
  const expanded = document.querySelector('.preview-expanded');
  if (!expanded) return;
  if (event.key === 'Escape') expanded.classList.remove('preview-expanded');
  if (event.key === 'Tab') event.preventDefault();
});

function cameraCard(camera) {
  const article = element('article', '', 'camera-card');
  const state = element('div');
  const facts = element('dl');
  const warning = element('p', '', 'warning camera-warning');
  const preview = element('section', '', 'preview');
  const image = element('div', '', 'preview-screen');
  const video = element('video');
  video.muted = true;
  video.autoplay = true;
  video.playsInline = true;
  video.setAttribute('aria-label', `${camera.name} live preview`);
  const placeholder = element('span', 'Preview off', 'preview-placeholder');
  const focusButton = element('button', '', 'preview-focus');
  focusButton.title = focusButton.ariaLabel = `Focus ${cameraLabel(camera)}`;
  const fullscreenButton = element('button', '', 'preview-fullscreen');
  fullscreenButton.append(
    element('span', 'Fullscreen', 'fullscreen-enter'),
    element('span', 'Exit fullscreen', 'fullscreen-exit'),
  );
  image.append(video, placeholder, focusButton, fullscreenButton);
  const previewBar = element('div', '', 'preview-bar');
  const previewStatus = element('span', '', 'preview-status');
  previewStatus.setAttribute('role', 'status');
  const retry = element('button', 'Retry playback');
  retry.hidden = true;
  const previewButton = element('button', 'Start preview');
  previewBar.append(previewStatus, retry, previewButton);
  preview.append(image, previewBar);
  const actions = element('div', '', 'actions');
  const record = element('button', 'Record', 'primary');
  const stop = element('button', 'Stop recording');
  record.onclick = () => command([camera.id], 'start');
  stop.onclick = () => command([camera.id], 'stop');
  actions.append(record, stop);
  const heading = element('header', '', 'camera-heading');
  const identity = element('div', '', 'camera-identity');
  const title = element('h3', cameraLabel(camera));
  const model = element('span', camera.name, 'camera-model');
  identity.append(title, model);
  heading.append(identity, state);
  const power = element('div', '', 'preview-bar power-bar');
  const powerInfo = element('small');
  const powerButton = element('button');
  power.append(powerInfo, powerButton);
  article.append(preview, heading, power, facts, warning, actions);

  const view = { article, power, powerInfo, powerButton, state, facts, warning, preview, video, placeholder, previewBar, previewStatus, retry,
    previewButton, focusButton, fullscreenButton, record, stop, session: null, player: null, playback: null, previewActionError: null };
  focusButton.onclick = () => {
    featuredCameraId = camera.id;
    if (cameraWorkspace.dataset.view === 'live') renderCameraLayout();
    else openTab('live');
    fullscreenButton.focus({ preventScroll: true });
    if (image.getBoundingClientRect().top < 0) image.scrollIntoView({ block: 'start' });
  };
  fullscreenButton.onclick = () => toggleFullscreen(image);
  previewButton.onclick = () => {
    const current = cameras.find(item => item.id === camera.id);
    if (current?.preview) changePreview(current, !canStopPreview(current));
  };
  retry.onclick = () => {
    const current = cameras.find(item => item.id === camera.id);
    if (current?.preview?.session) {
      detachPlayer(view);
      renderPreview(current, view);
    }
  };
  video.oncanplay = () => playPreview(view);
  video.onplaying = () => {
    if (!view.player || video.paused) return;
    view.playback = 'live';
    view.placeholder.hidden = true;
    view.retry.hidden = false;
    view.previewStatus.textContent = 'Live';
  };
  return view;
}

function playPreview(view) {
  const { video, player } = view;
  if (!player || !video.paused || video.readyState < 2 || document.hidden || cameraWorkspace.hidden) return;
  video.muted = true;
  video.play().catch(error => {
    if (view.player !== player || error.name === 'AbortError') return;
    view.playback = 'failed';
    view.retry.hidden = false;
  });
}

function resumePreviews() {
  for (const view of views.values()) {
    view.lastProgress = performance.now();
    playPreview(view);
  }
}
document.addEventListener('visibilitychange', resumePreviews);

function monitorPreview(view, camera) {
  if (!view.player || document.hidden || cameraWorkspace.hidden) return;
  const now = performance.now();
  const video = view.video;
  const frames = video.getVideoPlaybackQuality?.().totalVideoFrames ?? video.currentTime;
  // HLS can seek a paused video forward as the live window moves.
  if (!video.paused && frames > view.lastFrames) {
    view.lastFrames = frames;
    view.lastProgress = now;
    if (now - view.attachedAt > 15000) view.restarts = 0;
    return;
  }
  playPreview(view);
  if (now - view.lastProgress < 10000) return;
  if (view.restarts >= 2) {
    view.playback = 'failed';
    return;
  }
  const restarts = view.restarts + 1;
  detachPlayer(view);
  attachPlayer(view, camera);
  view.restarts = restarts;
}

function detachPlayer(view) {
  view.session = null;
  view.player?.destroy();
  view.player = null;
  view.playback = null;
  view.video.removeAttribute('src');
  view.video.load();
  view.placeholder.hidden = false;
  view.retry.hidden = true;
}

function attachPlayer(view, camera) {
  const session = camera.preview.session;
  view.session = session;
  view.playback = 'loading';
  view.attachedAt = view.lastProgress = performance.now();
  view.lastFrames = 0;
  view.restarts = 0;
  if (!window.Hls?.isSupported()) {
    view.playback = 'unsupported';
    return;
  }
  const authorization = token;
  const player = new window.Hls({
    liveSyncDurationCount: 2,
    liveMaxLatencyDurationCount: 5,
    maxLiveSyncPlaybackRate: 1.2,
    maxBufferLength: 10,
    backBufferLength: 6,
    xhrSetup: xhr => {
      if (authorization) xhr.setRequestHeader('Authorization', `Bearer ${authorization}`);
    },
  });
  view.player = player;
  player.on(window.Hls.Events.ERROR, (_, error) => {
    if (!error.fatal || view.player !== player) return;
    view.player = null;
    player.destroy();
    view.playback = 'failed';
    const current = cameras.find(item => item.id === camera.id);
    if (current) renderPreview(current, view);
  });
  player.loadSource(`/api/cameras/${encodeURIComponent(camera.id)}/preview/${session}/index.m3u8`);
  player.attachMedia(view.video);
}

function canStopPreview(camera) {
  const preview = camera.preview;
  return preview && (['starting', 'live', 'stopping'].includes(preview.state) || preview.needs_stop);
}

function canStartPreview(camera) {
  return camera.preview && camera.online && !canStopPreview(camera);
}

function renderPreview(camera, view) {
  const preview = camera.preview;
  const session = healthy && preview?.state === 'live' ? preview.session : null;
  if (view.session !== session) {
    detachPlayer(view);
    if (session) attachPlayer(view, camera);
  }
  view.previewBar.hidden = !preview;
  if (!preview) {
    view.placeholder.textContent = 'Preview unavailable';
    return;
  }
  if (session) monitorPreview(view, camera);
  let status = view.previewActionError || preview.error || {
    idle: 'Preview off', starting: 'Waiting for camera video…', stopping: 'Stopping preview…',
    live: 'Loading live video…', error: 'Preview failed',
  }[preview.state];
  if (session && !view.previewActionError) {
    if (view.playback === 'live') status = 'Live';
    if (view.playback === 'failed') status = 'Playback interrupted';
    if (view.playback === 'unsupported') status = 'This browser cannot play the preview';
  }
  view.previewStatus.textContent = status;
  view.placeholder.textContent = status;
  view.placeholder.hidden = view.playback === 'live';
  view.retry.hidden = !session || view.playback === 'unsupported';
  view.previewButton.textContent = canStopPreview(camera) ? 'Stop preview' : 'Start preview';
  view.previewButton.disabled = !healthy || previewRequests.has(camera.id) ||
    preview.state === 'stopping' || (!canStopPreview(camera) && !canStartPreview(camera));
}

const powerStates = {
  sleeping: 'Sleeping', waking: 'Waking up', suspending: 'Entering sleep',
  awake: 'Awake · Wi-Fi offline', reconnecting: 'Connecting to Wi-Fi', unknown: 'Unknown', online: 'Online',
};

function changing(camera) {
  return ['waking', 'suspending', 'reconnecting'].includes(camera.power?.state);
}

function renderPower(camera, view, locked) {
  const power = camera.power;
  view.power.hidden = !power;
  if (!power) return;
  const action = camera.online ? 'sleep' : 'wake';
  const signal = power.rssi == null ? (power.scanning ? 'Searching for BLE' : 'BLE unavailable') : `BLE ${power.rssi} dBm`;
  view.powerInfo.textContent = `${power.target} · ${signal}`;
  view.powerButton.textContent = camera.online ? 'Sleep' : power.state === 'awake' ? 'Reconnect' : 'Wake';
  view.powerButton.disabled = locked || changing(camera) || powerRequests.has(camera.id) ||
    (camera.online && (!!camera.status?.recording || !!camera.session_id));
  view.powerButton.onclick = () => changePower([camera], action);
  if (!camera.online || changing(camera)) {
    view.state.textContent = healthy ? powerStates[power.state].toUpperCase() : 'UNKNOWN';
    view.state.className = power.state === 'sleeping' ? 'state sleeping' : 'state off';
  }
  if (changing(camera) || powerRequests.has(camera.id)) {
    view.previewButton.disabled = true;
    view.record.disabled = true;
  }
  if (power.state === 'sleeping' || changing(camera)) view.warning.hidden = true;
}

async function showPowerHistory() {
  if (!$('power-history').open || !healthy) return;
  const currentToken = token;
  const events = $('power-events');
  try {
    const data = await api('/api/power/history');
    if (token !== currentToken || !healthy) return;
    if (!data.length) {
      events.textContent = 'No power commands recorded yet.';
      return;
    }
    events.replaceChildren(...data.map(item => {
      const row = element('div');
      const signal = item.before.rssi == null ? 'BLE unknown' : `${item.before.rssi} dBm`;
      const camera = cameras.find(candidate => candidate.id === item.id);
      const cameraName = item.camera || camera?.name || 'Camera';
      row.append(element('strong', `${cameraLabel({ id: item.id })} · ${cameraName} (${item.before.target}) · ${item.action} · ${item.seconds}s`),
        element('small', `${new Date(item.at).toLocaleString()} · ${signal} · ${item.before.state} → ${item.after.state}`),
        element('span', item.message, item.ok ? '' : 'warning'));
      if (item.timing) {
        const {queue, connect, confirm, attempts} = item.timing;
        row.append(element('small', `Queue ${queue}s · BLE ${connect}s (${attempts} attempts) · Confirmation ${confirm}s`));
      }
      return row;
    }));
  } catch (error) {
    if (token === currentToken) events.textContent = error.message;
  }
}
$('power-history').ontoggle = showPowerHistory;

function changePower(targets, action) {
  if (!healthy) return;
  for (const camera of targets) {
    if (changing(camera) || powerRequests.has(camera.id)) continue;
    requestPower(camera, action);
  }
}

async function requestPower(camera, action) {
  const id = camera.id;
  const target = camera.power.target;
  const progress = action === 'wake' ? 'Waking…' : 'Entering sleep…';
  const line = element('div', `${target} · ${progress}`);
  powerResults.set(id, line);
  powerRequests.set(id, line);
  $('power-results').replaceChildren(...powerResults.values());
  render();
  try {
    const data = await api('/api/power', {
      method: 'POST', body: JSON.stringify({camera_ids: [id], action}),
    });
    const item = data.results[0];
    line.textContent = `${target} · ${item.message}`;
    line.className = item.ok ? '' : 'warning';
  } catch (error) {
    line.textContent = `${target} · ${error.message}`;
    line.className = 'warning';
  } finally {
    if (powerRequests.get(id) === line) {
      powerRequests.delete(id);
      showPowerHistory();
      await refresh();
      render();
    }
  }
}

function render() {
  media.connect(healthy ? cameras : []);
  settings.connect(healthy ? cameras : []);
  experiments.connect(healthy ? cameras : []);
  const online = cameras.filter(c => c.online);
  const fixed = cameras.filter(c => c.power);
  const locked = !healthy || busy;
  const available = fixed.filter(c => !changing(c) && !powerRequests.has(c.id));
  const wakeTargets = available.filter(c => !c.online);
  const sleepTargets = available.filter(c => c.online && !c.status?.recording && !c.session_id);
  $('power-toolbar').hidden = !fixed.length;
  $('power-summary').textContent = fixed.map(c => `${cameraLabel(c)} ${healthy ? powerStates[c.power.state] : 'Unknown'}`).join('   ·   ');
  $('wake').disabled = locked || !wakeTargets.length;
  $('sleep').disabled = locked || !sleepTargets.length;
  $('wake').onclick = () => changePower(wakeTargets, 'wake');
  $('sleep').onclick = () => changePower(sleepTargets, 'sleep');
  const previewCameras = cameras.filter(c => c.preview);
  $('online').textContent = `${online.length} / ${cameras.length}`;
  $('recording').textContent = online.filter(c => c.status?.recording).length;
  $('start').disabled = busy || !healthy || !online.some(c => !c.session_id);
  $('stop').disabled = busy || !healthy || !cameras.some(c => !c.session_id);
  const liveCount = previewCameras.filter(c => c.preview.state === 'live').length;
  let previewSummary = 'Connect to view camera previews.';
  if (healthy) {
    previewSummary = previewCameras.length
      ? `${liveCount} / ${previewCameras.length} previews live`
      : 'No live previews configured.';
  }
  $('preview-summary').textContent = previewSummary;
  $('preview-start').disabled = !healthy || !previewCameras.some(c => canStartPreview(c) && !previewRequests.has(c.id));
  $('preview-stop').disabled = !healthy || !previewCameras.some(c => canStopPreview(c) &&
    c.preview.state !== 'stopping' && !previewRequests.has(c.id));

  const ids = new Set(cameras.map(c => c.id));
  for (const [id, view] of views) {
    if (ids.has(id)) continue;
    detachPlayer(view);
    view.article.remove();
    views.delete(id);
  }
  for (const camera of cameras) {
    let view = views.get(camera.id);
    if (!view) {
      view = cameraCard(camera);
      views.set(camera.id, view);
      $('cameras').append(view.article);
    }
    const s = camera.status;
    view.state.textContent = !camera.online ? 'OFFLINE' : s?.recording ? 'RECORDING' : 'READY';
    view.state.className = `state ${!camera.online ? 'off' : s?.recording ? 'rec' : ''}`;
    view.facts.replaceChildren(...[
      ['Battery', s?.battery_present === false ? 'External / no battery' : s?.battery == null ? '—' : `${s.battery}%`],
      ['SD available', s?.sd_remaining_kb == null ? '—' : `${(s.sd_remaining_kb / 1e6).toFixed(1)} GB`],
      ['Duration', s?.elapsed_seconds == null ? '—' : `${s.elapsed_seconds}s`],
      ['Thermal', s?.overheated == null ? '—' : s.overheated ? 'OVERHEAT' : 'Normal'],
      ['Mode', s?.video_mode == null ? '—' : s.video_mode ? 'Video' : 'Other'],
    ].flatMap(([name, value]) => [element('dt', name), element('dd', value)]));
    view.warning.textContent = camera.error || '';
    view.warning.hidden = !camera.error;
    view.record.disabled = busy || !healthy || !camera.online || !!s?.recording;
    view.stop.disabled = busy || !healthy;
    renderPreview(camera, view);
    renderPower(camera, view, locked);
    if (camera.session_id) {
      view.record.disabled = view.stop.disabled = true;
      view.warning.hidden = false;
      view.warning.textContent = 'Reserved · Manage recording in Experiments';
    }
  }
  renderCameraLayout();
}

async function refresh() {
  if (refreshing || busy || previewRequests.size) return;
  const requestToken = token;
  refreshing = true;
  try {
    const data = await api('/api/cameras');
    if (token !== requestToken || previewRequests.size) return;
    cameras = data.cameras;
    registryLoaded = true;
    healthy = true;
    $('mode').textContent = data.mode === 'simulation' ? 'SIMULATION' : 'COHN';
    $('notice').textContent = data.mode === 'simulation' ? 'Simulation — no physical cameras are controlled.' : '';
  } catch (error) {
    if (token !== requestToken) return;
    healthy = false;
    cameras = cameras.map(c => ({ ...c, online: false, status: null }));
    $('notice').textContent = `${error.message} — device state unknown.`;
  } finally {
    refreshing = false;
    render();
    if (token !== requestToken) refresh();
  }
}

async function changePreview(camera, enabled) {
  if (!healthy || previewRequests.has(camera.id)) return;
  const view = views.get(camera.id);
  view.previewActionError = null;
  previewRequests.add(camera.id);
  render();
  try {
    const preview = await api(`/api/cameras/${encodeURIComponent(camera.id)}/preview`, {
      method: 'PUT', body: JSON.stringify({ enabled }),
    });
    const current = cameras.find(item => item.id === camera.id);
    if (current) current.preview = preview;
  } catch (error) {
    view.previewActionError = error.message;
  } finally {
    previewRequests.delete(camera.id);
    render();
  }
}

async function command(ids, action) {
  if (busy || !healthy) return;
  busy = true;
  document.querySelector('.command-results').open = true;
  render();
  $('results').textContent = `Sending ${action} to ${ids.length} camera(s)…`;
  try {
    const result = await api('/api/recording', { method: 'POST', body: JSON.stringify({ camera_ids: ids, action }) });
    $('results').textContent = result.results.map(x =>
      `${x.id}: ${x.ok ? 'CONFIRMED' : x.uncertain ? 'UNKNOWN' : 'FAILED'} — ${x.message}`).join('\n');
  } catch (error) {
    $('results').textContent = `${error.message} — result unknown; verify camera state before retry.`;
  } finally {
    busy = false;
    render();
    await refresh();
  }
}

$('auth').onsubmit = event => {
  event.preventDefault();
  $('auth-menu').open = false;
  powerRequests.clear();
  powerResults.clear();
  $('power-results').replaceChildren();
  $('power-history').open = false;
  $('power-events').replaceChildren();
  token = $('token').value;
  $('token').value = '';
  healthy = false;
  render();
  refresh();
};
$('start').onclick = () => command(cameras.filter(c => !c.session_id).map(c => c.id), 'start');
$('stop').onclick = () => command(cameras.filter(c => !c.session_id).map(c => c.id), 'stop');
$('preview-start').onclick = () => cameras.filter(canStartPreview).forEach(camera => changePreview(camera, true));
$('preview-stop').onclick = () => cameras.filter(camera => canStopPreview(camera) && camera.preview.state !== 'stopping')
  .forEach(camera => changePreview(camera, false));
refresh();
setInterval(refresh, 2000);
