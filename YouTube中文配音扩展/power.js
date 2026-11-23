let native=null,owner=null,epoch=0;
let state={phase:'off',error:'',epoch};

function publish(phase,error='',model='') {
  state={phase,error,epoch,model};
  const badge={starting:'…',warming:'…',ready:'开',stopping:'…',error:'!'};
  chrome.action.setBadgeText({text:badge[phase]||''});
  chrome.action.setBadgeBackgroundColor({color:phase==='error'?'#973a28':'#563e36'});
  chrome.tabs.query({url:'https://www.youtube.com/*'}).then(tabs=>Promise.allSettled(tabs.map(
    tab=>chrome.tabs.sendMessage(tab.id,{kind:'dub-power-change',state})))).catch(()=>{});
}

export function warmOwner() {
  if (!owner || !['warming','ready'].includes(state.phase)) throw Error('请先从扩展菜单开启「YouTube 本机中文配音」。');
  return owner;
}

function enable() {
  if(native)return;
  epoch=Date.now();
  publish('starting');
  let port;
  try {port=chrome.runtime.connectNative('local.youtube_dub')}
  catch {publish('error','未能连接本机程序。请双击一次「启动Ego视频中文配音.cmd」后重试。');return}
  native=port;
  port.onMessage.addListener(msg=>{
    if(native!==port)return;
    if(msg.phase==='off'||msg.phase==='error'){
      native=null;owner=null;
      publish(msg.phase,msg.error||'');port.disconnect();return;
    }
    if(state.phase!=='stopping'){
      owner=msg.owner;
      publish(msg.phase,msg.error||'',msg.model||'');
    }
  });
  port.onDisconnect.addListener(()=>{
    const detail=chrome.runtime.lastError?.message;
    if(native!==port)return;
    native=null;owner=null;
    publish('error',detail?.includes('not found')?'请双击一次「启动Ego视频中文配音.cmd」，再开启插件。':'本机预热连接已断开，请重新开启。');
  });
}

function disable() {
  if(!native)return;
  owner=null;publish('stopping');
  native.postMessage({action:'off'});
}

chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  if(sender.id!==chrome.runtime.id)return;
  if(msg?.kind==='dub-power-set' && sender.url===chrome.runtime.getURL('popup.html')){
    if(msg.enabled===true)enable();
    if(msg.enabled===false)disable();
  }else if(msg?.kind!=='dub-power-state')return;
  reply(state);
});
