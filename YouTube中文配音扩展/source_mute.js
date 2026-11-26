// Keep YouTube's mute control independent of the inaudible original soundtrack.
// This runs in the page world because YouTube itself reads and writes video.muted.
(() => {
  const native = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'muted');
  const routed = new WeakSet();
  const attribute = 'data-dub-lite-user-muted';
  document.addEventListener('dub-lite-source-mute', ({target: video}) => {
    if (!(video instanceof HTMLVideoElement) || !video.matches('#movie_player video.html5-main-video') ||
        routed.has(video) || Object.hasOwn(video, 'muted')) return;
    let muted = native.get.call(video);
    const remember = value => {
      muted = Boolean(value);
      video.setAttribute(attribute, String(muted));
    };
    const syncNative = () => {
      if (!native.get.call(video)) {
        remember(false);
        native.set.call(video, true);
      }
    };
    Object.defineProperty(video, 'muted', {
      configurable: true,
      get: () => muted,
      set(value) {
        if (Boolean(value) === muted) return;
        remember(value);
        video.dispatchEvent(new Event('volumechange'));
      }
    });
    remember(muted);
    native.set.call(video, true);
    video.addEventListener('volumechange', syncNative);
    const restore = () => {
      video.removeEventListener('volumechange', syncNative);
      video.removeEventListener('dub-lite-source-restore', restore);
      routed.delete(video);
      delete video.muted;
      native.set.call(video, muted);
      video.removeAttribute(attribute);
    };
    routed.add(video);
    // Listen on the element itself so a video detached during navigation can be restored.
    video.addEventListener('dub-lite-source-restore', restore);
  }, true);
})();
