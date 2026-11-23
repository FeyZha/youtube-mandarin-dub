const byId = id => document.getElementById(id);
const toggle = byId('toggle');
const videoButton = byId('video-toggle');
const labels = {
  off: ['已关闭', '为带英文字幕的录播视频配音。'],
  starting: ['启动中', '正在连接本机配音程序…'],
  warming: ['准备中', '正在准备中文配音，可以先去选视频。'],
  ready: ['已开启', '带英文字幕的录播会自动配音。'],
  stopping: ['关闭中', '正在关闭配音，释放本机资源…'],
  error: ['开启失败', '请重新开启配音。'],
};
let phase = null, current = null, busy = false, revision = 0;
const preparing = () => phase === 'starting' || phase === 'warming';

function setText(id, value) {
  const node = byId(id);
  if (node.textContent !== value) node.textContent = value;
}

function drawTrack() {
  const track = byId('track-name');
  const title = preparing() ? '' : current?.title;
  setText('track-name', preparing() ? '正在准备配音' : title || '中文配音');
  track.toggleAttribute('data-video-title', Boolean(title));
  track.title = title || '';
}

function drawPreparation() {
  const pending = preparing();
  document.body.toggleAttribute('data-preparing', pending);
  byId('preparation').hidden = !pending;
  const activeStep = phase === 'starting' ? 'step-connect' : 'step-load';
  for (const id of ['step-connect', 'step-load']) {
    if (pending && id === activeStep) byId(id).setAttribute('aria-current', 'step');
    else byId(id).removeAttribute('aria-current');
  }
  toggle.setAttribute('aria-label', pending ? '取消准备' : '自动配音');
  if (pending) {
    toggle.removeAttribute('role');
    toggle.removeAttribute('aria-checked');
  } else {
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-checked', String(phase === 'ready'));
  }
  drawTrack();
}

function drawPower(state) {
  if (!labels[state?.phase]) throw Error('未知的总开关状态');
  phase = state.phase;
  const [label, explanation] = labels[phase];
  document.body.dataset.phase = phase;
  const enabled = ['starting', 'warming', 'ready'].includes(phase);
  drawPreparation();
  toggle.disabled = busy || phase === 'stopping';
  setText('power-label', label);
  setText('action-label', phase === 'stopping' ? '正在关闭配音' : enabled ? '关闭自动配音' : '开启自动配音');
  setText('status', state.error || explanation);
  byId('status').title = state.model && ['warming', 'ready'].includes(phase) ? '配音模型 · ' + state.model : '';
}

function drawVideo(view) {
  current = view;
  drawTrack();
  const panel = byId('video-panel');
  const noteOnly = preparing() && !view?.canSwitch && !view?.cue;
  panel.hidden = !view || noteOnly;
  let note = '可以收起面板，准备会在后台继续。';
  if (noteOnly && view?.message) {
    note = view.message === '广告结束后可用。' ? '正在播放广告，配音会在后台继续准备。' : view.message;
  }
  setText('prep-note', note);
  byId('prep-note').title = noteOnly ? view?.title || '' : '';
  const videoLabel = byId('video-label');
  setText('video-label', preparing() && view?.title ? view.title : '当前视频');
  videoLabel.title = preparing() ? view?.title || '' : '';
  videoButton.hidden = !view?.canSwitch;
  videoButton.disabled = busy || !view?.canSwitch;
  setText('video-toggle', view?.active ? '切回原声' : '使用中文配音');
  setText('video-status', view?.message || '');
  setText('cue', view?.cue || '');
  byId('cue').hidden = !view?.cue;
}

function disconnected() {
  phase = null;
  document.body.dataset.phase = 'error';
  toggle.disabled = true;
  drawPreparation();
  setText('power-label', '未连接');
  setText('action-label', '自动配音');
  setText('status', '无法读取开关状态，请重新打开插件。');
  byId('status').title = '';
  drawVideo(null);
}

async function readVideo() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  if (!tab?.url) return null;
  const url = new URL(tab.url);
  const video = url.searchParams.get('v');
  if (url.origin !== 'https://www.youtube.com' || url.pathname !== '/watch' || !video) return null;
  try {
    const view = await chrome.tabs.sendMessage(tab.id, {kind: 'dub-video-state', video}, {frameId: 0});
    if (view?.video === video) {
      const title = (tab.title || '').replace(/\s*[-–]\s*YouTube\s*$/i, '').trim();
      return {...view, tabId: tab.id, title: title === 'YouTube' ? '' : title};
    }
  } catch { /* Pages left open across an extension update may need a refresh. */ }
  return {message: '刷新当前视频，即可连接配音。'};
}

async function refresh() {
  if (busy) return;
  const at = ++revision;
  try {
    const state = await chrome.runtime.sendMessage({kind: 'dub-power-state'});
    if (at !== revision) return;
    drawPower(state);
    const view = ['warming', 'ready'].includes(phase) ? await readVideo() : null;
    if (at === revision) drawVideo(view);
  } catch {
    if (at === revision) disconnected();
  }
}

async function applyChange(action) {
  if (busy) return;
  busy = true;
  revision++;
  toggle.disabled = videoButton.disabled = true;
  try { await action(); }
  catch { /* Re-read both states after a tab closes or a connection changes. */ }
  finally { busy = false; await refresh(); }
}

toggle.onclick = () => applyChange(async () => {
  const enabled = !preparing() && phase !== 'ready';
  drawPower(await chrome.runtime.sendMessage({kind: 'dub-power-set', enabled}));
  if (!enabled) drawVideo(null);
});
videoButton.onclick = () => {
  if (!current?.canSwitch) return;
  const {tabId, video, active} = current;
  return applyChange(() => chrome.tabs.sendMessage(tabId, {kind: 'dub-video-set', video, enabled: !active}, {frameId: 0}));
};

const subtitleOptions = byId('subtitle-options');
const subtitleInputs = subtitleOptions.querySelectorAll('input');
let savedChinese = false, savingSubtitle = false;
function showSubtitleChoice(chinese) {
  savedChinese = chinese;
  for (const input of subtitleInputs) input.checked = (input.value === 'chinese') === chinese;
  byId('subtitle-error').hidden = true;
  subtitleOptions.disabled = savingSubtitle;
}
function subtitleError(message) {
  setText('subtitle-error', message);
  byId('subtitle-error').hidden = false;
}
dubSubtitlePreference.watch(showSubtitleChoice, () => subtitleError('暂时读不到字幕设置，请重新打开面板。'));
subtitleOptions.addEventListener('change', async event => {
  const chinese = event.target.value === 'chinese';
  savingSubtitle = true;
  subtitleOptions.disabled = true;
  try {
    await dubSubtitlePreference.set(chinese);
  } catch {
    showSubtitleChoice(savedChinese);
    subtitleError('字幕设置没有保存，请再选一次。');
  } finally {
    savingSubtitle = false;
    subtitleOptions.disabled = false;
  }
});

async function observe() {
  await refresh();
  setTimeout(observe, 650);
}
observe();
