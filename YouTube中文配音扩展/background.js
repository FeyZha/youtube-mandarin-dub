import {directCaptions} from './direct_captions.mjs';
import {observeCaptionStream} from './caption_stream.mjs';
import {warmOwner} from './power.js';

const home = 'http://127.0.0.1:17863';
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

// Start reading while YouTube builds its player. Only the normal playback port
// can mute the tab, send a cursor or request audio from the Windows device.
async function prepareCaptions(tab,doc,{video,job}){
  const ready=await inDocument(tab,doc,async id=>{
    const until=performance.now()+9000;
    do{
      if(new URL(location.href).searchParams.get('v')!==id)return false;
      if(window.ytcfg?.get('INNERTUBE_CONTEXT')?.client?.clientVersion)return true;
      await new Promise(r=>setTimeout(r,60));
    }while(performance.now()<until);
    return false;
  },[video]);
  if(!ready)return false;
  const reply=await inDocument(tab,doc,directCaptions,[{video,job,fromPlayer:true}]);
  const data=reply?.result;
  if(data?.video!==video||data.live||!data.cues?.length)return false;
  const langs=data.languages, en=langs.filter(l=>/^en(?:-|$)/i.test(l));
  if(langs.length&&!en.length)return false;
  if((!en.length||en.length!==langs.length)&&!englishTranscript(data))return false;
  await post(home,'/captions',{job,capture:data});
  return true;
}

async function openingAudio(tab,doc,{video,job},waitMs){
  const deadline=Date.now()+waitMs;
  let through=0,sent=false;
  // The separator needs one second beyond the 10s and 16s boundaries.
  for(const seconds of [3.5,5.5,7.5,11.25,17.25]){
    if(through>=seconds-.05)continue;
    const packet=await inDocument(tab,doc,async (id,wait,seconds)=>{
      const until=performance.now()+wait;
      do{
        if(new URL(location.href).searchParams.get('v')!==id)return null;
        const packet=window.__localDubOpening?.(id,seconds);
        if(packet)return packet;
        await new Promise(r=>setTimeout(r,100));
      }while(performance.now()<until);
      return null;
    },[video,deadline-Date.now(),seconds]);
    if(packet?.video!==video||typeof packet.data!=='string'||packet.data.length>1398104)break;
    await post(home,'/opening',{job,video,data:packet.data});
    sent=true;
    through=packet.through||0;
    if(packet.complete)break;
  }
  return sent;
}

function retireIf(test){
  change=change.then(()=>opening&&test(opening)?discardOpening():undefined).catch(()=>{});
}
chrome.tabs.onRemoved.addListener(tab=>retireIf(o=>o.tab===tab));
chrome.tabs.onUpdated.addListener((tab,changes)=>{
  if(changes.url)retireIf(o=>o.tab===tab&&new URL(changes.url).searchParams.get('v')!==o.session.video);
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
    if(opening?.doc===doc&&opening.session.video===msg.video&&opening.owner===owner)return;
    await discardOpening();
    await post(home,'/source-intent',{video:msg.video,owner});
    if(url.searchParams.has('t')||url.searchParams.has('start')||url.hash)return;
    const session=await post(home,'/begin',{video:msg.video,position:0,owner});
    const early=opening={tab,doc,owner,session};
    early.captions=prepareCaptions(tab,doc,session).catch(()=>false);
    early.audio=openingAudio(tab,doc,session,18000).catch(()=>false);
    early.timer=setTimeout(()=>retireIf(o=>o===early),28000);
  }).catch(()=>{});
});

async function post(base, route, data) {
  let response;
  try {
    response = await fetch(base + route, {method: 'POST', headers: {'Content-Type': 'text/plain;charset=UTF-8'},
      body: JSON.stringify(data), signal: AbortSignal.timeout(10000)});
  } catch {
    throw Error('本机配音连接已断开，请在插件面板中重新开启。');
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
  for (const track of english.sort((a,b) => Number(a.kind==='asr') - Number(b.kind==='asr'))) {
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
  let selected, closed=false, released=false, claimedMute=false, starting=false, prefix=Promise.resolve();
  const send = msg => {if (!closed) port.postMessage(msg)};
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
    if (claimedMute) {
      const muted = await chrome.tabs.get(tab).then(t=>t.mutedInfo).catch(()=>null);
      if (muted?.extensionId === chrome.runtime.id) await chrome.tabs.update(tab,{muted:false}).catch(()=>{});
    }
    claimedMute=false;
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
        const reuse=early&&early.tab===tab&&early.doc===port.sender.documentId&&early.owner===owner&&
          early.session.video===msg.video&&msg.position>=0&&msg.position<1;
        if(reuse){opening=null;clearTimeout(early.timer);selected=early.session}
        else{
          await discardOpening();
          selected=await post(home,'/begin',{video:msg.video,position:msg.position,owner});
        }
        if (closed) return;
        current={port,release};
        const tabState=await chrome.tabs.get(tab);
        if (!tabState.mutedInfo?.muted) {
          await chrome.tabs.update(tab,{muted:true});
          claimedMute=true;
        }
        send({started:true,job:selected.job});
        (async()=>{
          if(reuse&&await early.captions)return;
          if(!closed&&!released)await capture();
        })().catch(e=>send({fatal:e.message}));
        if(msg.position<8){
          (async()=>{
            if(reuse&&await early.audio)return;
            if(!closed&&!released)await openingAudio(tab,port.sender.documentId,selected,5500);
          })().catch(()=>{});
        }
      }).catch(e=>send({fatal:e.message}));
      return;
    }
    if (!selected || closed || released) return;
    if (msg.action === 'prefix' || msg.action === 'meta') {
      const body=msg.action==='prefix'?{offset:msg.offset,batch:msg.batch}:{meta:msg.meta};
      prefix=prefix.then(()=>post(home,'/'+msg.action,{job:selected.job,...body})).catch(()=>{});
      return;
    }
    if (!['cursor','speaker','volume','event'].includes(msg.action)) return;
    post(selected.watch,'/'+msg.action,msg.data).then(body=>send({id:msg.id,body}))
      .catch(e=>send({id:msg.id,error:e.message,retryCursor:msg.action==='cursor'&&e.status===400}));
  });
});
