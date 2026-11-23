(() => {
  const build=chrome.runtime.getManifest().version;
  if(globalThis.localDubContext?.build===build&&globalThis.localDubContext.alive())return;
  globalThis.localDubContext={build,alive:()=>Boolean(chrome.runtime?.id)};
  const videoId = () => location.pathname === '/watch' && new URL(location.href).searchParams.get('v');
  const movie = () => document.querySelector('#movie_player video.html5-main-video');
  const ad = () => document.querySelector('#movie_player')?.classList.contains('ad-showing');
  let message='',cue='';
  let active=null,power={phase:'off',epoch:0},skipped=null,deferred=null,seen=null,navigating=false,following=false;
  let chineseSubtitles=false, captionLayer=null;
  function renderSubtitles(){
    const player=chineseSubtitles && active?.job && active.id===videoId() &&
      !active.v.ended && !navigating && !ad() && active.v.closest('#movie_player');
    if(!player){
      captionLayer?.remove();
      captionLayer=null;
      return;
    }
    if(!captionLayer){
      captionLayer=document.createElement('div');
      captionLayer.className='local-dub-subtitles';
      captionLayer.lang='zh-CN';
      captionLayer.append(document.createElement('span'));
    }
    if(captionLayer.parentElement!==player)player.append(captionLayer);
    const line=captionLayer.firstElementChild;
    if(line.textContent!==cue)line.textContent=cue;
  }
  function setCue(text){cue=text;renderSubtitles()}
  globalThis.dubSubtitlePreference?.watch(enabled=>{chineseSubtitles=enabled;renderSubtitles()});
  const enabled=()=>['warming','ready'].includes(power.phase);
  const say=text=>{message=text||''};
  function syncVideo(){
    const id=videoId();
    if(active&&(active.id!==id||movie()!==active.v))stop('',false,false);
    if(seen!==id){seen=id;skipped=null;deferred=null;say('')}
    renderSubtitles();
    consider();
  }
  function consider(){
    const id=videoId(),v=movie();
    const presented=document.querySelector('ytd-watch-flexy:not([hidden])')?.getAttribute('video-id');
    if(!enabled()||navigating||active||!id||(presented&&presented!==id)||skipped===id||
       (document.visibilityState!=='visible'&&!following)||
       !v||v.ended||v.seeking||v.readyState<1||!Number.isFinite(v.duration)||
       v.duration<=0||v.playbackRate!==1||ad())return;
    if(v.paused&&(document.visibilityState!=='visible'||deferred===id))return;
    start(v.paused);
  }
  function powerChanged(next){
    if(next.epoch!==power.epoch){skipped=null;deferred=null}
    power=next;
    if(!enabled()){
      following=false;
      if(active)stop('已切回原声。',true,false);
    }else consider();
  }
  function rpc(s,action,data){
    return new Promise((resolve,reject)=>{
      if(active!==s)return reject(Error('配音已关闭。'));
      const id=++s.request;
      s.pending.set(id,{resolve,reject});
      try{s.port.postMessage({id,action,data})}catch(e){s.pending.delete(id);reject(e)}
    });
  }
  function stop(reason='', resume=true, skip=true){
    const s=active;
    active=null;
    if(s){
      if(skip){skipped=s.id;following=false}
      clearTimeout(s.timer);s.events.abort();s.port.disconnect();
      for(const promise of s.pending.values())promise.reject(Error('配音已关闭。'));
      if(resume&&s.holding&&s.intent&&s.id===videoId()&&s.v===movie())s.v.play().catch(()=>{});
    }
    setCue('');say(reason);
  }
  function event(s,name,index=null){
    rpc(s,'event',{event:name,index,position:s.v.currentTime}).catch(()=>{});
  }
  function silence(s,reset=false){
    if(reset){s.next=null;s.seek=s.v.currentTime;s.resume=null;s.lastDone=null;setCue('')}
    if(s.playing!==null){
      if(!reset)s.resume={index:s.playing,offset:s.progress?.index===s.playing?s.progress.position:s.offset};
      s.playing=null;
    }
    if(s.job)rpc(s,'speaker',{seq:++s.seq,index:null}).catch(()=>{});
    s.version++;
  }
  function nextAt(times,t){
    let lo=0,hi=times.length;
    while(lo<hi){const m=(lo+hi)>>1;if(times[m][1]<=t)lo=m+1;else hi=m}
    return lo;
  }
  function hold(s){
    if(s.holding)return;
    s.holding=true;
    if(!s.v.paused)s.v.pause();
  }
  async function poll(s){
    if(active!==s)return;
    const v=s.v;
    let retryDelay=0;
    try{
      if(s.id!==videoId()||movie()!==v){stop('',false);return}
      if(!ad()&&v.playbackRate!==1){stop('请将 YouTube 播放速度设为正常，再开启配音。');return}
      const revision=s.version;
      const info=await rpc(s,'cursor',{position:v.currentTime,next:s.next,knownCount:s.times.length,knownComplete:s.complete,
        preparingOnly:!s.intent,audible:!v.paused&&!v.seeking&&!v.ended&&v.readyState>=3&&!ad(),
        buffering:s.holding&&s.intent&&!v.seeking&&!v.ended&&!ad(),volume:v.muted?0:v.volume});
      s.cursorRetries=0;
      if(active!==s||revision!==s.version)return;
      if(info.error)throw Error(info.error);
      s.progress=info.output;
      if(info.times)s.times=info.times;
      s.complete=info.complete;
      if(ad()){silence(s,true);say('广告结束后继续配音。');return}
      if(info.sceneReady===false){hold(s);say('正在准备原片环境音和人物声线…');return}
      if(!s.times.length){say(info.message||'正在读取英文字幕…');return}
      if(s.next===null){
        const position=s.seek??v.currentTime;
        if(!info.complete&&position>=s.times[s.times.length-1][1]){
          hold(s);say('正在读取当前位置的英文字幕…');return;
        }
        s.next=nextAt(s.times,position);
      }
      if(s.playing!==null&&info.output?.index===s.playing&&info.output.ended){
        s.lastDone={index:s.playing,at:performance.now(),picture:v.currentTime};
        event(s,'cue_end',s.playing);s.next=s.playing+1;s.playing=null;s.seek=null;setCue('');
      }
      if(s.playing!==null)return;
      if(!s.intent){
        const ready=info.ready[s.next]||info.streams[s.next];
        say(ready?'中文配音已就绪，点视频的播放键继续。':'已暂停，正在准备当前位置的配音。');return;
      }
      const slot=s.times[s.next];
      const clip=info.ready[s.next]||info.streams[s.next];
      const continuous=s.lastDone?.index===s.next-1 && s.seek===null && !s.resume;
      let start=clip?.start??slot?.[0];
      if(continuous&&clip?.join){
        const {earliest,latest,breath}=clip.join;
        start=Math.min(latest,Math.max(earliest,s.lastDone.picture+breath));
      }
      const estimated=continuous&&clip?.earlyBy>0&&performance.now()-s.lastDone.at>=240;
      const due=slot&&start<=v.currentTime+(estimated?clip.earlyBy:(s.holding ? .12 : .035));
      if((due&&!clip)||(!slot&&!info.complete)){hold(s);say(info.message);return}
      const resume=s.resume?.index===s.next;
      const offset=resume?s.resume.offset:slot&&s.seek!==null?Math.max(0,s.seek-start):0;
      if(due&&offset>0){
        if(clip.live&&clip.bufferedSeconds<offset+.6){hold(s);say('正在准备当前位置的中文配音…');return}
        if(!clip.live&&offset>=clip.duration){s.next++;s.seek=null;s.resume=null;return}
      }
      if(!slot&&info.complete&&v.ended){stop('本段视频已结束。',false);return}
      if(s.holding&&!v.ended){
        s.holding=false;
        try{await v.play()}catch(e){
          if(e.name!=='NotAllowedError')throw e;
          if(active===s){s.intent=false;s.needsPlay=true;say('中文配音已就绪，点视频的播放键继续。')}
          return;
        }
        if(active!==s||s.version!==revision)return;
      }
      if(!due||(!v.ended&&(v.paused||v.seeking||v.readyState<3))){say('中文配音已开启');return}
      const index=s.next;
      s.resume=null;s.offset=offset;
      s.playing=index;s.seek=null;
      const result=await rpc(s,'speaker',{seq:++s.seq,index,live:!!clip.live,resume,offset,
        picture:v.currentTime,volume:v.muted?0:v.volume});
      if(active!==s||s.version!==revision)return;
      if(!result||!s.intent)return;
      setCue(clip.text||'');say(v.muted?'视频音量已静音':'正在播放中文');event(s,resume?'cue_resume':'cue_start',index);
    }catch(e){
      if(active!==s)return;
      // Windows can still be closing the previous output stream after an audio switch.
      // Re-read the current cursor on the next poll. Never replay a speaker command.
      if(e.retryCursor && s.cursorRetries<4){
        retryDelay=150*(2**s.cursorRetries);
        s.cursorRetries++;
        say('正在连接本机音频设备…');
      }else stop(e.retryCursor?'本机播放器暂未就绪，请再点一次「使用中文配音」。':e.message);
    }finally{
      if(active===s)s.timer=setTimeout(()=>poll(s),retryDelay||(s.playing===null?110:85));
    }
  }
  function start(prepareOnly=false){
    if(!enabled()){say('请在 Ego Lite 扩展菜单中开启「YouTube 本机中文配音」。');return}
    const id=videoId(),v=movie();
    if(!id||!v||!Number.isFinite(v.duration)||v.duration<=0||ad()){
      say('请等正片出现后再开启中文配音。');return;
    }
    if(v.playbackRate!==1){say('请先把播放速度设为正常。');return}
    const s=active={id,v,port:chrome.runtime.connect({name:'on-page-dub'}),events:new AbortController(),
      seq:0,request:0,version:0,cursorRetries:0,pending:new Map(),next:null,playing:null,seek:v.currentTime,
      intent:!prepareOnly,holding:false,times:[],complete:false,job:null};
    const on=(name,fn)=>v.addEventListener(name,fn,{signal:s.events.signal});
    if(!prepareOnly)hold(s);
    say('正在连接本机配音…');
    on('pause',()=>{
      if(s.holding||v.ended||ad())return;
      s.intent=false;silence(s);say('已暂停');if(s.job)event(s,'pause');
    });
    on('play',()=>{s.intent=true;s.needsPlay=false;if(s.holding&&!ad())v.pause()});
    on('seeking',()=>{silence(s,true);if(s.job)event(s,'seek')});
    on('ended',()=>setCue(''));
    on('seeked',()=>{s.seek=v.currentTime;s.next=null});
    on('waiting',()=>{if(s.playing!==null)silence(s)});
    on('volumechange',()=>{if(s.job)rpc(s,'volume',{volume:v.muted?0:v.volume}).catch(()=>{})});
    s.port.onDisconnect.addListener(()=>{
      if(active===s)stop('连接已断开，请重新开启中文配音。');
    });
    s.port.onMessage.addListener(msg=>{
      if(active!==s)return;
      if(msg.deferred){deferred=s.id;stop('',false,false);return}
      if(msg.superseded){if(s.id===videoId()&&v===movie())v.pause();stop('已切换到另一个视频。',false);return}
      if(msg.fatal){stop(msg.fatal);return}
      if(msg.started){s.job=msg.job;following=true;say('正在准备英文字幕和中文语音…');poll(s);return}
      const p=s.pending.get(msg.id);
      if(!p)return;
      s.pending.delete(msg.id);
      if(msg.error)p.reject(Object.assign(Error(msg.error),{retryCursor:msg.retryCursor===true}));
      else p.resolve(msg.body);
    });
    s.port.postMessage({action:'start',video:id,position:v.currentTime,prepareOnly});
  }
  window.addEventListener('message',e=>{
    const s=active,m=e.data;
    if(!s?.job||e.source!==window||e.origin!==location.origin||m?.job!==s.job)return;
    if(m.type==='local-dub-meta'&&m.meta?.video===s.id)s.port.postMessage({action:'meta',meta:m.meta});
    if(m.type==='local-dub-prefix'&&Array.isArray(m.batch))s.port.postMessage({action:'prefix',offset:m.offset,batch:m.batch});
  });
  function panelState(){
    const id=videoId(), v=movie();
    const unavailable=navigating||!v||v.readyState<1?'正在等待视频载入。':
      ad()?'广告结束后可用。':!Number.isFinite(v.duration)||v.duration<=0?'目前支持有英文字幕的录播视频。':
      v.ended?'视频已结束。':v.playbackRate!==1?'请把播放速度设为正常。':'';
    const current=active?.id===id && active.v===v;
    return {video:id,active:current,canSwitch:enabled()&&(current||!unavailable),
      message:current?message:unavailable||(seen===id&&message)||'正在等待视频播放。',cue:current?cue:''};
  }
  chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
    if(msg?.kind==='dub-power-change'){powerChanged(msg.state);return}
    if(sender.url!==chrome.runtime.getURL('popup.html')||!videoId()||msg?.video!==videoId())return;
    if(msg.kind==='dub-video-set'){
      if(!panelState().canSwitch)return reply(panelState());
      if(msg.enabled===false && active)stop('这条视频正在使用原声。');
      if(msg.enabled===true && !active)start(movie().paused);
    }else if(msg.kind!=='dub-video-state')return;
    reply(panelState());
  });
  chrome.runtime.sendMessage({kind:'dub-power-state'}).then(powerChanged).catch(()=>{});
  document.addEventListener('playing',consider,true);
  document.addEventListener('loadedmetadata',consider,true);
  document.addEventListener('visibilitychange',consider);
  document.addEventListener('yt-navigate-start',()=>{navigating=true;if(active)stop('',false,false)});
  document.addEventListener('yt-navigate-finish',()=>{navigating=false;syncVideo()});
  window.addEventListener('pagehide',()=>{if(active)stop('',false)});
  syncVideo();setInterval(syncVideo,750);
})();
