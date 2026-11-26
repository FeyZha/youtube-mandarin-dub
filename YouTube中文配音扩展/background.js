import {directCaptions} from './direct_captions.mjs';
import {observeCaptionStream} from './caption_stream.mjs';
import {warmOwner} from './power.js';

const home = 'http://127.0.0.1:18388';
const continuousPageAudio=true;
let change = Promise.resolve();
let current=null;
let opening=null;

async function discardOpening(){
  const old=opening;
  opening=null;
  if(!old)return;
  clearTimeout(old.timer);
  await post(home,'/end',{job:old.session.job}).catch(()=>{});
}

function inDocument(tabId,documentId,func,args){
  return chrome.scripting.executeScript({target:{tabId,documentIds:[documentId]},world:'MAIN',
    injectImmediately:true,func,args}).then(([reply])=>reply?.result);
}

function englishTranscript(data){
  const words=data.cues.slice(0,70).map(r=>r.text||'').join(' ').toLowerCase().match(/\p{L}+/gu)||[];
  const common=new Set('i the that this those these we you they he she it and of are is was were have has with here from what why how really can which their his will your our'.split(' '));
  const hits=words.filter(w=>common.has(w));
  return new Set(hits).size>=3 && hits.length>=words.length*.09;
}

// Early preparation never starts playback. Only the normal playback port
// sends a cursor or requests audio from the Windows device.
async function openingTranscript(tab,doc,{video,job},stillNeeded){
  const ready=await inDocument(tab,doc,async id=>{
    const until=performance.now()+9000;
    do{
      if(new URL(location.href).searchParams.get('v')!==id)return false;
      if(window.ytcfg?.get('INNERTUBE_CONTEXT')?.client?.clientVersion)return true;
      await new Promise(r=>setTimeout(r,60));
    }while(performance.now()<until);
    return false;
  },[video]);
  if(!ready||!stillNeeded())throw Error('Panel unavailable');
  const reply=await inDocument(tab,doc,directCaptions,[{video,job,fromPlayer:true}]);
  const data=reply?.result;
  if(data?.video!==video||data.live||!data.cues?.length)throw Error('Missing transcript');
  const langs=data.languages, en=langs.filter(l=>/^en(?:-|$)/i.test(l));
  if(langs.length&&!en.length)throw Error('No English track');
  if((!en.length||en.length!==langs.length)&&!englishTranscript(data))throw Error('Transcript language mismatch');
  return data;
}

async function prepareCaptions(tab,doc,session){
  const {video,job}=session;
  // A named English track can already be available while the transcript UI is
  // still loading. Both readers are read-only; only the winner submits cues.
  let manualReady=false;
  const manual=inDocument(tab,doc,readTrack,[video,'manual']).then(data=>{
    if(data?.video!==video||data.live||!data.cues?.length)throw Error('No manual English track');
    manualReady=true;
    inDocument(tab,doc,id=>{
      if(window.dubCaptionRequest?.job===id)window.dubCaptionRequest.controller.abort();
    },[job]).catch(()=>{});
    return data;
  });
  const data=await Promise.any([manual,openingTranscript(tab,doc,session,()=>!manualReady)]);
  await post(home,'/captions',{job,capture:data});
  return true;
}

async function openingAudio(tab,doc,{video,job},waitMs,isActive){
  const cutoff=Date.now()+120000;
  let deadline=Date.now()+waitMs;
  let through=0,sent=false;
  // The separator needs one second beyond the 10s and 16s boundaries.
  for(const seconds of [3.5,4.5,5.5,7.5,9.25,11.25,13.25,17.25,21.25,25.25,29.25,33.25,49.25]){
    if(through>=seconds-.05)continue;
    let packet=null;
    while(packet===null && isActive() && Date.now()<deadline){
      packet=await inDocument(tab,doc,async (id,wait,seconds)=>{
        const until=performance.now()+wait;
        do{
          if(new URL(location.href).searchParams.get('v')!==id)return false;
          const packet=window.__localDubOpening?.(id,seconds);
          if(packet)return packet;
          await new Promise(r=>setTimeout(r,100));
        }while(performance.now()<until);
        return null;
      },[video,Math.min(1200,deadline-Date.now()),seconds]);
    }
    if(!isActive())break;
    if(packet?.video!==video||typeof packet.data!=='string'||packet.data.length>1398104)break;
    await post(home,'/opening',{job,video,data:packet.data});
    sent=true;
    through=packet.through||0;
    if(packet.complete)break;
    deadline=Math.min(cutoff,Date.now()+waitMs);
  }
  return sent;
}

function retireIf(test){
  change=change.then(()=>opening&&test(opening)?discardOpening():undefined).catch(()=>{});
}

async function relayPageAudio(tab,doc,session,active){
  let offset=0,token=null;
  let lastPacket=Date.now();
  while(active()){
    const packet=await inDocument(tab,doc,(id,n,key)=>window.__localDubPageAudio?.(id,n,key),
      [session.video,offset,token]);
    if(!active()||packet===false)return;
    if(packet?.end){
      const result=await post(home,'/page-audio',{job:session.job,video:session.video,offset,end:true});
      if(result.stopped)return;
    }
    if(packet?.data&&packet.data.length<=262144&&packet.length>0&&packet.length<=196608){
      token=packet.token;
      let result;
      for(let attempt=0;active();attempt++){
        try{
          result=await post(home,'/page-audio',{job:session.job,video:session.video,offset,data:packet.data});
          break;
        }catch(error){
          if(!error.transport||attempt>=2)throw error;
          await new Promise(r=>setTimeout(r,250));
        }
      }
      if(!result)return;
      if(result.stopped)return;
      if(result.offset===offset+packet.length){offset=result.offset;lastPacket=Date.now();continue}
    }
    if(!token && Date.now()-lastPacket>120000)return;
    await new Promise(r=>setTimeout(r,Date.now()-lastPacket>10000?900:300));
  }
}
function plainOpening(url){
  const target=new URL(url);
  return target.origin==='https://www.youtube.com'&&target.pathname==='/watch'&&!target.hash&&
    !['t','start','time_continue'].some(k=>target.searchParams.has(k));
}
async function createOpening(tab,owner,video,windowId){
  const pageOpening=Boolean(chrome.webNavigation?.onCommitted);
  const session=await post(home,'/begin',{video,position:0,owner,pageOpening});
  const early=opening={tab,owner,session,windowId,doc:null};
  early.timer=setTimeout(()=>retireIf(o=>o===early),pageOpening?150000:65000);
  return early;
}

function bindOpening(early,doc){
  if(early.doc)return;
  early.doc=doc;
  early.captions=prepareCaptions(early.tab,doc,early.session).catch(()=>false);
  early.audio=openingAudio(early.tab,doc,early.session,65000,
    ()=>opening===early||current?.job===early.session.job).catch(()=>false);
}

// Prepare the source and its first background block while Chrome loads the
// watch document. Only the attached document can provide captions or play.
chrome.webNavigation?.onBeforeNavigate.addListener(async ({frameId,tabId,url})=>{
  if(frameId!==0||tabId<0)return;
  const target=new URL(url), video=target.searchParams.get('v');
  if(!/^[\w-]{11}$/.test(video||'')||!plainOpening(url))return;
  try{
    const owner=warmOwner();
    const tab=await chrome.tabs.get(tabId);
    if(!tab.active||owner!==warmOwner())return;
    change=change.then(async()=>{
      if(current||owner!==warmOwner()||!(await chrome.tabs.get(tabId)).active)return;
      if(opening?.tab===tabId&&opening.session.video===video&&opening.owner===owner)return;
      await discardOpening();
      await post(home,'/source-intent',{video,owner});
      await createOpening(tabId,owner,video,tab.windowId);
    }).catch(()=>{});
    await change;
  }catch{}
},{url:[{schemes:['https'],hostEquals:'www.youtube.com',pathEquals:'/watch'}]});
chrome.webNavigation?.onCommitted?.addListener(({tabId,frameId,documentId,documentLifecycle,url})=>{
  if(frameId!==0||!documentId||(documentLifecycle&&documentLifecycle!=='active'))return;
  change=change.then(async()=>{
    const early=opening;
    if(!early||early.tab!==tabId)return;
    if(!plainOpening(url)||new URL(url).searchParams.get('v')!==early.session.video||
       (early.doc&&early.doc!==documentId)){await discardOpening();return}
    if(early.owner===warmOwner()&&(await chrome.tabs.get(tabId)).active)bindOpening(early,documentId);
  }).catch(()=>{});
});
chrome.tabs.onRemoved.addListener(tab=>retireIf(o=>o.tab===tab));
chrome.tabs.onActivated?.addListener(({tabId,windowId})=>retireIf(o=>o.windowId===windowId&&o.tab!==tabId));
chrome.webNavigation?.onErrorOccurred?.addListener(({tabId,frameId,url})=>{
  if(frameId===0)retireIf(o=>!o.doc&&o.tab===tabId&&new URL(url).searchParams.get('v')===o.session.video);
});
chrome.tabs.onUpdated.addListener((tab,changes)=>{
  if(changes.url)retireIf(o=>o.tab===tab&&(!plainOpening(changes.url)||new URL(changes.url).searchParams.get('v')!==o.session.video));
  if(changes.mutedInfo && current?.tab===tab)current.noteMute(changes.mutedInfo);
});

chrome.runtime.onMessage.addListener((msg,sender)=>{
  if(msg?.kind!=='dub-source-intent'||!Number.isInteger(sender.tab?.id)||sender.frameId!==0)return;
  const url=new URL(sender.url);
  if(url.origin!=='https://www.youtube.com'||url.pathname!=='/watch'||url.searchParams.get('v')!==msg.video)return;
  const tab=sender.tab.id,doc=sender.documentId;
  change=change.then(async()=>{
    const state=await chrome.tabs.get(tab);
    if(!state.active||new URL(state.url).searchParams.get('v')!==msg.video)return;
    const owner=warmOwner();
    if(current)return;
    if(plainOpening(url)&&opening?.tab===tab&&(!opening.doc||opening.doc===doc)&&opening.session.video===msg.video&&opening.owner===owner){
      bindOpening(opening,doc);
      return;
    }
    await discardOpening();
    await post(home,'/source-intent',{video:msg.video,owner});
    if(!plainOpening(url))return;
    bindOpening(await createOpening(tab,owner,msg.video,state.windowId),doc);
  }).catch(()=>{});
});

async function post(base, route, data) {
  let response;
  try {
    response = await fetch(base + route, {method: 'POST', headers: {'Content-Type': 'text/plain;charset=UTF-8'},
      body: JSON.stringify(data), signal: AbortSignal.timeout(10000)});
  } catch {
    throw Object.assign(Error('本机配音连接已断开，请在插件面板中重新开启。'),{transport:true});
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const failure = Error(error.error || '本机配音已断开，请重新开启。');
    failure.status = response.status;
    throw failure;
  }
  return response.json();
}

// Runs on the current watch page. A multilingual video needs an explicitly
// selected English track. Some videos deliver captions only via the transcript panel.
async function readTrack(video, fallback) {
  let response;
  const until=performance.now()+4000;
  do {
    if(new URL(location.href).searchParams.get('v')!==video)break;
    response=document.querySelector('#movie_player')?.getPlayerResponse?.() || window.ytInitialPlayerResponse;
    if(response?.videoDetails?.videoId===video)break;
    await new Promise(resolve=>setTimeout(resolve,80));
  }while(performance.now()<until);
  const details = response?.videoDetails;
  if (details?.videoId !== video || new URL(location.href).searchParams.get('v')!==video) return {error:'视频正在切换，请稍后重试。'};
  if (details.isLive) return {error:'目前支持录播视频。'};
  const tracks = response.captions?.playerCaptionsTracklistRenderer?.captionTracks || [];
  const english = tracks.filter(t => /^en(?:-|$)/i.test(t.languageCode));
  if (tracks.length && !english.length) return {error:'这个视频没有可用的英文字幕。'};
  if (!fallback) return {verifyLanguage:!english.length || english.length !== tracks.length};
  const candidates = fallback==='manual' ? english.filter(t=>t.kind!=='asr') : english;
  for (const track of candidates.sort((a,b) => Number(a.kind==='asr') - Number(b.kind==='asr'))) {
    const url = new URL(track.baseUrl, location.href);
    if (url.origin !== location.origin) continue;
    url.searchParams.set('fmt','json3');
    try {
      const r = await fetch(url, {signal:AbortSignal.timeout(4500)});
      const data = await r.json();
      const cues = data.events.filter(e => Array.isArray(e.segs)).map(e => ({
        start_s:e.tStartMs/1000, text:e.segs.map(s => s.utf8 || '').join('').trim()
      })).filter(r => r.text);
      if (cues.length) return {video, title:details.title, duration:Number(details.lengthSeconds),
        live:false, languages:[track.languageCode], cues};
    } catch {}
  }
  if (english.length !== tracks.length) return {error:'这条视频有多种字幕，暂时读不到它的英文轨。'};
  return {error:'YouTube 没有提供可读取的英文字幕。'};
}

chrome.runtime.onConnect.addListener(port => {
  const tab = port.sender?.tab?.id;
  if (port.name !== 'on-page-dub' || !Number.isInteger(tab) || port.sender.frameId !== 0 ||
      new URL(port.sender.url).origin !== 'https://www.youtube.com') return port.disconnect();
  const target = {tabId:tab, documentIds:[port.sender.documentId]};
  let selected, closed=false, released=false, tabMuted=null, starting=false, prefix=Promise.resolve();
  let pendingPageAudio=false;
  const send = msg => {if (!closed) port.postMessage(msg)};
  const noteMute = info => {tabMuted=info.muted;send({tabMuted})};
  const inPage = async (func,args) => {
    const [reply] = await chrome.scripting.executeScript({target, world:'MAIN',injectImmediately:true,func,args});
    return reply?.result;
  };
  // Chrome versions differ in how they return an exception from the main world.
  const capture = async () => {
    const {job,video} = selected;
    const track = await inPage(readTrack,[video,false]);
    if (!track || track.error) throw Error(track?.error || '视频正在切换，请稍后重试。');
    if (closed || released) return;
    if (!track.verifyLanguage) await inPage(observeCaptionStream,[job,video]);
    const answer = await inPage(directCaptions,[{video,job,fromPlayer:true,relay:!track.verifyLanguage}]).catch(()=>null);
    let data = answer?.result;
    if (data && track.verifyLanguage) {
      // YouTube's default transcript can be in another language on a multilingual
      // video. Accept recognisable English, otherwise request the named track.
      if (!englishTranscript(data)) data=null;
    }
    if (!data && !closed) data = await inPage(readTrack,[video,true]);
    if (closed) return;
    if (data?.error) throw Error(data.error);
    if (data?.video !== video || !data.cues?.length) throw Error('当前视频没有可读取的英文字幕。');
    await prefix;
    await post(home,'/captions',{job,capture:data});
  };
  const release = async () => {
    if(released)return;
    released=true;
    if(current?.port===port)current=null;
    if (selected) await post(home,'/end',{job:selected.job}).catch(()=>{});
  };
  port.onDisconnect.addListener(() => {
    closed=true;
    change=change.then(release).catch(()=>{});
  });
  port.onMessage.addListener(msg => {
    if (msg.action === 'start' && !starting) {
      starting=true;
      change=change.then(async()=>{
        if (closed) return;
        const owner=warmOwner();
        if(current && current.port!==port){
          if(msg.prepareOnly){send({deferred:true});return}
          try{current.port.postMessage({superseded:true})}catch{}
          await current.release();
        }
        if(closed)return;
        const early=opening;
        const reuse=early&&plainOpening(port.sender.url)&&early.tab===tab&&(!early.doc||early.doc===port.sender.documentId)&&early.owner===owner&&
          early.session.video===msg.video&&msg.position>=0&&msg.position<1;
        if(reuse){bindOpening(early,port.sender.documentId);opening=null;clearTimeout(early.timer);selected=early.session}
        else{
          await discardOpening();
          selected=await post(home,'/begin',{video:msg.video,position:msg.position,owner});
        }
        if (closed) return;
        current={port,release,tab,noteMute,job:selected.job};
        const tabState=await chrome.tabs.get(tab);
        if(tabMuted===null)tabMuted=tabState.mutedInfo?.muted ?? true;
        send({started:true,job:selected.job,tabMuted});
        (async()=>{
          if(reuse&&await early.captions)return;
          if(!closed&&!released)await capture();
        })().catch(e=>send({fatal:e.message}));
        if(msg.position<8){
          // The page keeps its opening bytes. Do not start another decoder
          // until the first voice or the opening picture is already playing.
          pendingPageAudio=continuousPageAudio;
          (async()=>{
            if(reuse&&await early.audio)return;
            if(!closed&&!released)await openingAudio(tab,port.sender.documentId,selected,reuse?5500:65000,()=>!closed&&!released);
          })().catch(()=>{});
        }
      }).catch(e=>send({fatal:e.message}));
      return;
    }
    if (!selected || closed || released) return;
    if(pendingPageAudio && ((msg.action==='event' && msg.data?.event==='cue_start') ||
       (msg.action==='cursor' && msg.data?.audible && msg.data.position>1))){
      pendingPageAudio=false;
      relayPageAudio(tab,port.sender.documentId,selected,()=>!closed&&!released).catch(()=>{});
    }
    if (msg.action === 'prefix' || msg.action === 'meta') {
      const body=msg.action==='prefix'?{offset:msg.offset,batch:msg.batch}:{meta:msg.meta};
      prefix=prefix.then(()=>post(home,'/'+msg.action,{job:selected.job,...body})).catch(()=>{});
      return;
    }
    if (!['cursor','speaker','volume','event'].includes(msg.action)) return;
    if(tabMuted && msg.data && Object.hasOwn(msg.data,'volume'))msg.data.volume=0;
    post(selected.watch,'/'+msg.action,msg.data).then(body=>send({id:msg.id,body}))
      .catch(e=>send({id:msg.id,error:e.message,transport:e.transport===true,retryCursor:msg.action==='cursor'&&e.status===400}));
  });
});
