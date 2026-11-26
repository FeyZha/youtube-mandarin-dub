// The page's clear, already-buffered English audio can supply the first source window.
(() => {
  if(window.__localDubOpening || !window.MediaSource)return;
  const LIMIT=1024*1024, tracks=new Map(),urls=new WeakMap();
  const watchId=()=>location.pathname==='/watch' && new URL(location.href).searchParams.get('v');
  let enabled=false;
// Some monolingual videos name their only audio track "und". Accept the
// language only when the player's selected track and its caption table both
// attach the same original English speech-recognition track to that audio.
function singleEnglishTrack(player, video) {
  const response = player?.getPlayerResponse?.();
  const selected = player?.getAudioTrack?.();
  const listing = response?.captions?.playerCaptionsTracklistRenderer;
  if (!video || response?.videoDetails?.videoId !== video || selected?.id !== 'und' ||
      player.getAvailableAudioTracks?.()?.length !== 0 || listing?.audioTracks?.length !== 1 ||
      listing.defaultAudioTrackIndex !== 0) return null;
  const formats = response.streamingData?.adaptiveFormats?.filter(f => f.mimeType?.startsWith('audio/'));
  if (!formats?.length || formats.some(f => f.audioTrack)) return null;
  const indices = listing.audioTracks[0].captionTrackIndices;
  if (!indices?.length || !Array.isArray(listing.captionTracks) || !Array.isArray(selected.captionTracks)) return null;
  const bound = indices.map(i => listing.captionTracks[i]);
  if (bound.some(c => !c)) return null;
  const recognized = bound.filter(c => c.kind === 'asr');
  const current = selected.captionTracks.filter(c => c.kind === 'asr');
  if (recognized.length !== 1 || current.length !== 1) return null;
  const c = recognized[0];
  if (!/^en(?:-[a-z\d]+)*$/i.test(c.languageCode) || c.vssId !== 'a.' + c.languageCode ||
      c.languageCode !== current[0].languageCode || c.vssId !== current[0].vssId) return null;
  return video + ':und:' + c.vssId;
}

  function originalTrack(player){
    const id=player?.getAudioTrack?.()?.id;
    if(id==='und')return singleEnglishTrack(player,watchId());
    if(typeof id!=='string')return null;
    try{
      const tags=atob(id.split(';')[1].replace(/-/g,'+').replace(/_/g,'/'));
      return tags.includes('\x05acont\x12\x08original') && /\x04lang\x12[\x02-\x10]en(?:-|$|[^a-zA-Z])/.test(tags)?id:null;
    }catch{return null}
  }
  const create=URL.createObjectURL,add=MediaSource.prototype.addSourceBuffer;
// Keep only unacknowledged bytes from the clear English track currently playing.
// Called by the opening reader inside its existing MediaSource hook.
const rollingTracks=new Map();
function forgetRolling(){
  for(const entry of rollingTracks.values())entry.abort.abort();
  rollingTracks.clear();
}
function followBuffer(ms,sb,video){
  if(rollingTracks.size>=4)return;
  const abort=new AbortController(), options={signal:abort.signal};
  const entry={ms,video,abort,parts:[],offset:0,bytes:0,tail:0,identity:null,token:crypto.randomUUID()};
  rollingTracks.set(sb,entry);
  const pending=[];
  let pendingBytes=0,first=true;
  abort.signal.addEventListener('abort',()=>{pending.length=0;entry.parts=[];entry.bytes=0},{once:true});
  const discard=()=>{abort.abort();rollingTracks.delete(sb)};
  sb.addEventListener('error',discard,options);
  sb.addEventListener('abort',discard,options);
  sb.addEventListener('updateend',()=>{
    // YouTube can enqueue another append from "update", before the preceding
    // "updateend" is dispatched. Pair each completion with its own operation.
    const bytes=pending.shift();
    if(!bytes)return;
    pendingBytes-=bytes.length;
    const r=sb.buffered;
    if(!r.length){ // An initialization segment can precede the first media bytes.
      if(entry.tail>0){discard();return}
    }else{
      const end=r.end(r.length-1);
      if(r.length!==1||r.start(0)>entry.tail+.15||end+.02<entry.tail){discard();return}
      entry.tail=end;
    }
    entry.parts.push(bytes);entry.bytes+=bytes.length;
  },options);
  const remove=sb.remove;
  if(remove)sb.remove=function(){
    const result=remove.apply(this,arguments);
    if(!abort.signal.aborted)pending.push(null);
    return result;
  };
  const append=sb.appendBuffer;
  sb.appendBuffer=function(data){
    const result=append.apply(this,arguments);
    if(abort.signal.aborted)return result;
    const player=document.querySelector('#movie_player');
    const id=originalTrack(player);
    const bytes=ArrayBuffer.isView(data)?new Uint8Array(data.buffer,data.byteOffset,data.byteLength):new Uint8Array(data);
    if(!enabled||video!==watchId()||player?.classList.contains('ad-showing')||Math.abs(sb.timestampOffset)>.15||
       sb.mode==='sequence'||sb.appendWindowStart>.02||Number.isFinite(sb.appendWindowEnd)||
       (first&&!(bytes[0]===0x1a&&bytes[1]===0x45&&bytes[2]===0xdf&&bytes[3]===0xa3))||
       (entry.identity&&entry.identity!==id)||entry.bytes+pendingBytes+bytes.length>4*1024*1024){discard();return result}
    if(id)entry.identity=id;
    first=false;pending.push(bytes.slice());pendingBytes+=bytes.length;
    return result;
  };
}
window.__localDubPageAudio=(video,offset,token)=>{
  const player=document.querySelector('#movie_player'),v=player?.querySelector('video.html5-main-video');
  const info=player?.getPlayerResponse?.(),id=originalTrack(player);
  if(!enabled||!v||v.mediaKeys||!id||watchId()!==video||info?.videoDetails?.videoId!==video||
     info.playabilityStatus?.status!=='OK'||info.videoDetails.isLive||player.classList.contains('ad-showing'))return null;
  for(const entry of rollingTracks.values()){
    if((token&&entry.token!==token)||entry.video!==video||entry.identity!==id||urls.get(entry.ms)!==v.currentSrc||!entry.tail)continue;
    if(offset<entry.offset||offset>entry.offset+entry.bytes)return false;
    let ack=offset-entry.offset;
    while(ack){
      const head=entry.parts[0],n=Math.min(ack,head.length);
      if(n===head.length)entry.parts.shift();else entry.parts[0]=head.subarray(n);
      entry.offset+=n;entry.bytes-=n;ack-=n;
    }
    if(!entry.bytes){
      return entry.ms.readyState==='ended'&&entry.tail>=Number(info.videoDetails.lengthSeconds)-1
        ?{end:true}:null;
    }
    let binary='';
    for(const part of entry.parts){
      const n=Math.min(part.length,196608-binary.length);
      for(let p=0;p<n;p+=16384)binary+=String.fromCharCode(...part.subarray(p,Math.min(n,p+16384)));
      if(binary.length===196608)break;
    }
    return {data:btoa(binary),length:binary.length,token:entry.token};
  }
  return token&&!Array.from(rollingTracks.values()).some(entry=>entry.token===token)?false:null;
};
document.addEventListener('yt-navigate-start',forgetRolling);
document.addEventListener('encrypted',forgetRolling,true);
document.addEventListener('seeking',e=>{
  if(e.target?.matches?.('#movie_player video.html5-main-video')&&e.target.currentTime>1)forgetRolling();
},true);
addEventListener('pagehide',forgetRolling);

  function createURL(obj){
    const url=create.apply(this,arguments);
    if(obj instanceof MediaSource)urls.set(obj,url);
    return url;
  }
  function addBuffer(type){
    const sb=add.apply(this,arguments),video=watchId();
    if(!enabled||!video||!/^audio\/webm\s*;.*opus/i.test(type)||tracks.size>=4)return sb;
    followBuffer(this,sb,video);
    const entry={ms:this,video,parts:[],size:0,identity:null,created:performance.now()};
    tracks.set(sb,entry);
    const append=sb.appendBuffer;
    sb.appendBuffer=function(data){
      try{
        if(enabled&&tracks.get(sb)===entry){
          const player=document.querySelector('#movie_player');
          const bytes=ArrayBuffer.isView(data)?new Uint8Array(data.buffer,data.byteOffset,data.byteLength):new Uint8Array(data);
          const identity=originalTrack(player);
          if(performance.now()-entry.created>120000||video!==watchId()||player?.classList.contains('ad-showing')||Math.abs(sb.timestampOffset)>.15||
             (!entry.parts.length && !(bytes[0]===0x1a&&bytes[1]===0x45&&bytes[2]===0xdf&&bytes[3]===0xa3))||
             (entry.identity && identity!==entry.identity)){
            tracks.delete(sb);entry.parts=[];
          }else if(entry.size+bytes.length<=LIMIT && !entry.full){
            if(identity)entry.identity=identity;
            entry.parts.push(bytes.slice());entry.size+=bytes.length;
          }else{entry.full=true}
        }
      }catch{tracks.delete(sb);entry.parts=[]}
      return append.apply(this,arguments);
    };
    return sb;
  }
  function clear(){
    for(const entry of tracks.values())entry.parts=[];
    tracks.clear();
  }
  window.addEventListener('message',e=>{
    if(e.source!==window||e.origin!==location.origin||e.data?.type!=='local-dub-source-power')return;
    if(enabled===e.data.enabled)return;
    enabled=e.data.enabled===true;
    if(enabled){URL.createObjectURL=createURL;MediaSource.prototype.addSourceBuffer=addBuffer}
    else{
      clear();forgetRolling();
      if(URL.createObjectURL===createURL)URL.createObjectURL=create;
      if(MediaSource.prototype.addSourceBuffer===addBuffer)MediaSource.prototype.addSourceBuffer=add;
    }
  });
  document.addEventListener('yt-navigate-start',clear);
  document.addEventListener('encrypted',clear,true);
  addEventListener('pagehide',clear);
  window.__localDubOpening=(video,seconds=9)=>{
    const player=document.querySelector('#movie_player'),v=player?.querySelector('video.html5-main-video');
    const info=player?.getPlayerResponse?.(),track=originalTrack(player);
    const duration=Number(info?.videoDetails?.lengthSeconds);
    if(!enabled||!v||!(duration>0)||v.mediaKeys||!track||watchId()!==video||info?.videoDetails?.videoId!==video||
       info.playabilityStatus?.status!=='OK'||info.videoDetails.isLive||player.classList.contains('ad-showing'))return null;
    for(const [sb,entry] of tracks){
      if(entry.video!==video||entry.identity!==track||urls.get(entry.ms)!==v.currentSrc||!entry.parts.length||
         !sb.buffered.length||sb.buffered.start(0)>.15||sb.buffered.end(0)<Math.min(seconds,duration)-.05)continue;
      const merged=new Uint8Array(entry.size);
      let offset=0;
      for(const part of entry.parts){merged.set(part,offset);offset+=part.length}
      let binary='';
      for(let i=0;i<merged.length;i+=16384)binary+=String.fromCharCode(...merged.subarray(i,i+16384));
      const through=sb.buffered.end(0);
      const complete=entry.full || through>=Math.min(49.25,duration)-.05;
      if(complete)clear();
      return {video,data:btoa(binary),through,complete};
    }
    return null;
  };
})();
