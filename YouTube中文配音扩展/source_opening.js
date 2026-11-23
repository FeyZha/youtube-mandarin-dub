// The page's clear, already-buffered English audio can supply the first source window.
(() => {
  if(window.__localDubOpening || !window.MediaSource)return;
  const LIMIT=1024*1024, tracks=new Map(),urls=new WeakMap();
  const watchId=()=>location.pathname==='/watch' && new URL(location.href).searchParams.get('v');
  let enabled=false;
  function originalTrack(player){
    const id=player?.getAudioTrack?.()?.id;
    if(typeof id!=='string')return null;
    try{
      const tags=atob(id.split(';')[1].replace(/-/g,'+').replace(/_/g,'/'));
      return tags.includes('\x05acont\x12\x08original') && /\x04lang\x12[\x02-\x10]en(?:-|$|[^a-zA-Z])/.test(tags)?id:null;
    }catch{return null}
  }
  const create=URL.createObjectURL,add=MediaSource.prototype.addSourceBuffer;
  function createURL(obj){
    const url=create.apply(this,arguments);
    if(obj instanceof MediaSource)urls.set(obj,url);
    return url;
  }
  function addBuffer(type){
    const sb=add.apply(this,arguments),video=watchId();
    if(!enabled||!video||!/^audio\/webm\s*;.*opus/i.test(type)||tracks.size>=4)return sb;
    const entry={ms:this,video,parts:[],size:0,identity:null,created:performance.now()};
    tracks.set(sb,entry);
    const append=sb.appendBuffer;
    sb.appendBuffer=function(data){
      try{
        if(enabled&&tracks.get(sb)===entry){
          const player=document.querySelector('#movie_player');
          const bytes=ArrayBuffer.isView(data)?new Uint8Array(data.buffer,data.byteOffset,data.byteLength):new Uint8Array(data);
          const identity=originalTrack(player);
          if(performance.now()-entry.created>45000||video!==watchId()||player?.classList.contains('ad-showing')||Math.abs(sb.timestampOffset)>.15||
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
      clear();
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
      const complete=entry.full || through>=Math.min(17.25,duration)-.05;
      if(complete)clear();
      return {video,data:btoa(binary),through,complete};
    }
    return null;
  };
})();
