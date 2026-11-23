(() => {
  const key = 'showDubbedSubtitles';
  function watch(update, onError) {
    let changed = false;
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area !== 'local' || !Object.hasOwn(changes, key)) return;
      changed = true;
      update(changes[key].newValue === true);
    });
    chrome.storage.local.get(key).then(values => {
      if (!changed) update(values[key] === true);
    }).catch(() => { if (!changed) onError?.(); });
  }
  globalThis.dubSubtitlePreference = {
    watch,
    set: enabled => chrome.storage.local.set({[key]: enabled === true}),
  };
})();
