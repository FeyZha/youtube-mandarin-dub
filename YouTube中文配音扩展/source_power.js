(() => {
  let enabled=false,last=null;
  const notify=()=>{
    const video=location.pathname==='/watch'&&new URL(location.href).searchParams.get('v');
    if(!enabled||!video){last=null;return}
    if(document.visibilityState==='visible'&&video!==last){
      last=video;
      chrome.runtime.sendMessage({kind:'dub-source-intent',video}).catch(()=>{});
    }
  };
  const publish=s=>{
    enabled=['warming','ready'].includes(s.phase);
    window.postMessage({type:'local-dub-source-power',enabled},location.origin);
    notify();
  };
  document.addEventListener('visibilitychange',notify);
  document.addEventListener('yt-navigate-finish',notify);
  window.navigation?.addEventListener('currententrychange',notify);
  chrome.runtime.onMessage.addListener(m=>{if(m?.kind==='dub-power-change')publish(m.state)});
  chrome.runtime.sendMessage({kind:'dub-power-state'}).then(publish).catch(()=>{});
})();
