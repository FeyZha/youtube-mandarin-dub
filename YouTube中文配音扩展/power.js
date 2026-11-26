let native=null,owner=null,epoch=0;
let state={phase:'off',error:'',epoch};
const recoverConnection=true;
let desired=false, sessionOwner=null, retryTimer=null, retries=0, readySince=0;

function publish(phase,error='',model='',recovering=false) {
  state={phase,error,epoch,model,recovering};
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
  if(desired||native)return;
  desired=true;
  epoch=Date.now();
  sessionOwner=recoverConnection?crypto.randomUUID().replaceAll('-',''):null;
  retries=0;readySince=0;
  connect(false);
}

function interrupted(message,canRetry) {
  if(readySince && Date.now()-readySince>15000)retries=0;
  readySince=0;
  if(desired&&recoverConnection&&canRetry&&retries<2){
    retries++;
    publish('starting','本机配音连接中断，正在重新连接。','',true);
    retryTimer=setTimeout(()=>{retryTimer=null;if(desired)connect(true)},retries*500);
  }else{
    const phase=desired?'error':'off';
    desired=false;sessionOwner=null;
    publish(phase,phase==='error'?message:'');
  }
}

function connect(reconnecting) {
  publish('starting',reconnecting?'正在恢复本机配音。':'','',reconnecting);
  let port;
  try {port=chrome.runtime.connectNative('local.youtube_dub_8gb_vox_session')}
  catch {interrupted('未能连接本机程序。请双击一次「打开 VoxCPM2 轻量版.cmd」后重试。',false);return}
  native=port;
  port.onMessage.addListener(msg=>{
    if(native!==port)return;
    if(msg.phase==='off'||msg.phase==='error'){
      native=null;owner=null;
      if(msg.phase==='error')interrupted(msg.error||'本机配音已退出。',msg.retryable===true);
      else{desired=false;sessionOwner=null;publish('off')}
      port.disconnect();return;
    }
    if(state.phase!=='stopping'){
      owner=msg.owner;
      if(msg.phase==='ready'&&!readySince)readySince=Date.now();
      publish(msg.phase,msg.error||'',msg.model||'',reconnecting&&msg.phase!=='ready');
    }
  });
  port.onDisconnect.addListener(()=>{
    const detail=chrome.runtime.lastError?.message;
    if(native!==port)return;
    native=null;owner=null;
    interrupted(detail?.includes('not found')?'请双击一次「打开 VoxCPM2 轻量版.cmd」，再开启插件。':'本机预热连接已断开，请重新开启。',!detail?.includes('not found'));
  });
  if(recoverConnection){
    try{port.postMessage({action:'on',owner:sessionOwner})}
    catch{if(native===port){native=null;owner=null;interrupted('本机配音连接已断开。',true)}}
  }
}

function disable() {
  desired=false;sessionOwner=null;
  clearTimeout(retryTimer);retryTimer=null;
  if(!native){publish('off');return}
  owner=null;publish('stopping');
  try{native.postMessage({action:'off'})}
  catch{native=null;publish('off')}
}

chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  if(sender.id!==chrome.runtime.id)return;
  if(msg?.kind==='dub-power-set' && sender.url===chrome.runtime.getURL('popup.html')){
    if(msg.enabled===true)enable();
    if(msg.enabled===false)disable();
  }else if(msg?.kind!=='dub-power-state')return;
  reply(state);
});
