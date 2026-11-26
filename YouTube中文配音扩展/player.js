(() => {
  const build=chrome.runtime.getManifest().version;
  if(globalThis.localDubContext?.build===build&&globalThis.localDubContext.alive())return;
  globalThis.localDubContext={build,alive:()=>Boolean(chrome.runtime?.id)};
  const videoId = () => location.pathname === '/watch' && new URL(location.href).searchParams.get('v');
  const movie = () => document.querySelector('#movie_player video.html5-main-video');
  const ad = () => document.querySelector('#movie_player')?.classList.contains('ad-showing');
  const sourceUnavailable='YouTube 原片暂时无法播放。原片恢复播放后，中文配音会继续。';
  function failedSource(v){
    if(!v||ad())return false;
    if(v.error && v.error.code!==1)return true;
    if(v.readyState>=2)return false;
    const notice=document.querySelector('#movie_player .ytp-error-content');
    return Boolean(notice?.innerText?.trim() && notice.getClientRects().length);
  }
  const volume = s => (s.tabMuted || s.v.getAttribute('data-dub-lite-user-muted') === 'true') ? 0 : s.v.volume;
  let message='',cue='';
  let active=null,power={phase:'off',epoch:0},skipped=null,deferred=null,seen=null,navigating=false,following=false;
  let replacedOpening=null;
  let reconnect=null;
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
  const enabled=()=>!power.recovering&&['warming','ready'].includes(power.phase);
  const say=text=>{message=text||''};
  function syncVideo(){
    const id=videoId();
    if(active&&(active.id!==id||movie()!==active.v)){
      if(active.id===id && active.opening && active.anchor!==null){
        replacedOpening={id,anchor:active.anchor,intent:active.intent};
      }
      stop('',false,false);
    }
    if(seen!==id){seen=id;skipped=null;deferred=null;replacedOpening=null;say('')}
    renderSubtitles();
    consider();
  }
  function consider(){
    const id=videoId(),v=movie();
    const presented=document.querySelector('ytd-watch-flexy:not([hidden])')?.getAttribute('video-id');
    if(!enabled()||navigating||active||!id||(presented&&presented!==id)||skipped===id||
       (document.visibilityState!=='visible'&&!following)||
       !v||v.ended||v.seeking||v.readyState<1||failedSource(v)||!Number.isFinite(v.duration)||
       v.duration<=0||v.playbackRate!==1||ad())return;
    if(v.paused&&(document.visibilityState!=='visible'||deferred===id))return;
    start(v.paused && !replacedOpening?.intent);
  }
  function rememberPlayback(s,epoch){
    const position=s.v.currentTime,index=s.next,slot=s.times[index];
    let cue=null;
    if(s.intent && !s.v.seeking && slot && position>=slot[0]-.12 &&
       (position<=slot[1]+.2 || s.resume?.index===index || s.playing===index) &&
       s.lastDone?.index!==index){
      const offset=s.resume?.index===index?s.resume.offset:
        s.playing===index?(s.progress?.index===index?s.progress.position:s.offset):0;
      cue={slot,offset,position};
    }
    return {id:s.id,v:s.v,intent:s.intent,epoch,cue};
  }
  function powerChanged(next){
    if(next.epoch!==power.epoch){skipped=null;deferred=null}
    power=next;
    if(next.recovering){
      // The switch and the audio use separate connections. A replacement switch
      // can attach to the same running companion while the current cue keeps playing.
      if(next.phase==='warming' && active && !active.recoveringSession){
        const s=active;
        reconnect=rememberPlayback(s,next.epoch);
        stop('正在恢复本机配音。',false,false);
        s.v.pause();
      }
      if(next.phase==='warming' && reconnect){
        const saved=reconnect;
        if(saved.epoch===next.epoch && saved.id===videoId() && saved.v===movie() &&
           !navigating && !saved.v.ended && !ad()){
          reconnect=null;
          start(!saved.intent,true,saved.cue);
        }
      }
      return;
    }
    if(reconnect){
      const saved=reconnect;
      reconnect=null;
      if(saved.id===videoId()&&saved.v===movie()&&!navigating&&!saved.v.ended&&!ad()){
        if(next.phase==='ready'&&saved.epoch===next.epoch){
          start(!saved.intent,false,saved.cue);
          return;
        }
        if(next.phase==='error'){
          skipped=saved.id;
          say('本机配音连接中断，已暂停视频。重新开启配音可继续，点播放可听原声。');
          return;
        }
        if(saved.intent && saved.v.paused)saved.v.play().catch(()=>{});
      }
    }
    if(!enabled()){
      following=false;replacedOpening=null;
      if(active && next.phase==='error'){
        const v=active.v;
        stop('本机配音连接中断，已暂停视频。重新开启配音可继续，点播放可听原声。',false);
        v.pause();
      }else if(active)stop('已切回原声。',true,false);
    }else{
      if(next.phase==='ready' && active)active.recoveringSession=false;
      consider();
    }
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
      s.v.dispatchEvent(new Event('dub-lite-source-restore'));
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
    s.holding=true;
    if(!s.v.paused){s.ownPauses++;s.v.pause()}
  }
  function viewerPaused(s){
    if(active!==s||!s.intent)return;
    s.intent=false;silence(s);say('已暂停');if(s.job)event(s,'pause');
  }
  function atPlainOpening(){
    const url=new URL(location.href);
    return !url.hash && !['t','start','time_continue'].some(key=>url.searchParams.has(key));
  }
  function tracksOpening(s){
    if(!s.opening || s.anchor===null || ad())return false;
    // A restored watch position or a new time-linked navigation belongs to the viewer.
    if(!atPlainOpening() || Math.abs(s.v.currentTime-s.anchor)>1.5){s.anchor=null;return false}
    return true;
  }
  function restoreOpening(s){
    if(!tracksOpening(s) || !s.holding)return false;
    const v=s.v;
    if(!v.paused)hold(s);
    if(v.seeking)return true;
    if(Math.abs(v.currentTime-s.anchor)<=.035)return false;
    if(v.readyState<2)return true;
    if(v.seekable?.length && v.seekable.start(0)>s.anchor+.035){s.anchor=null;return false}
    if(s.job)event(s,'opening_picture_drift');
    v.currentTime=s.anchor;
    return true;
  }
  async function releasePicture(s,revision){
    const {opening,anchor}=s;
    s.holding=false;s.opening=false;s.anchor=null;
    try{await s.v.play()}catch(e){
      if(active!==s||revision!==s.version)return false;
      if(s.playing!==null)silence(s);
      if(e.name!=='NotAllowedError')throw e;
      s.opening=opening;s.anchor=anchor;s.holding=true;
      s.intent=false;s.needsPlay=true;say('中文配音已就绪，点视频的播放键继续。');return false;
    }
    return active===s && revision===s.version;
  }
  async function poll(s){
    if(active!==s)return;
    const v=s.v;
    let retryDelay=0;
    try{
      if(s.id!==videoId()||movie()!==v){syncVideo();return}
      if(failedSource(v)){
        deferred=s.id;
        stop(sourceUnavailable,false,false);
        return;
      }
      if(!ad()&&v.playbackRate!==1){stop('请将 YouTube 播放速度设为正常，再开启配音。');return}
      const revision=s.version;
      const info=await rpc(s,'cursor',{position:v.currentTime,next:s.next,knownCount:s.times.length,knownComplete:s.complete,
        preparingOnly:!s.intent,audible:!v.paused&&!v.seeking&&!v.ended&&v.readyState>=3&&!ad(),
        buffering:s.holding&&s.intent&&!v.seeking&&!v.ended&&!ad(),volume:volume(s)});
      if(active!==s||revision!==s.version)return;
      s.cursorRetries=0;
      if(info.error)throw Error(info.error);
      s.progress=info.output;
      if(info.times)s.times=info.times;
      s.complete=info.complete;
      if(ad()){silence(s,true);say('广告结束后继续配音。');return}
      if(restoreOpening(s))return;
      if(s.playing!==null&&info.output?.index===s.playing&&info.output.ended){
        s.lastDone={index:s.playing,at:performance.now(),picture:v.currentTime};
        event(s,'cue_end',s.playing);s.next=s.playing+1;s.playing=null;s.seek=null;setCue('');
      }
      if(info.sceneReady===false){
        if(!s.waitingScene && s.intent && !s.opening){
          s.waitingScene=true;
          event(s,'background_wait',s.playing??s.next);
        }
        if(s.playing!==null)silence(s);
        hold(s);say('正在准备原片环境音和人物声线…');return;
      }
      if(s.waitingScene){s.waitingScene=false;event(s,'background_ready',s.next)}
      if(!s.times.length){if(s.intent)hold(s);say(info.message||'正在读取英文字幕…');return}
      if(s.recoverCue){
        const saved=s.recoverCue;
        s.recoverCue=null;
        const index=nextAt(s.times,saved.slot[0]);
        const slot=s.times[index];
        if(slot && Math.abs(slot[0]-saved.slot[0])<.05 && Math.abs(slot[1]-saved.slot[1])<.05 &&
           Math.abs(v.currentTime-saved.position)<1.5){
          // A short translated cue may end before its English subtitle. Recover
          // from the audio we actually played, including zero for an unheard cue.
          s.next=index;s.seek=null;s.resume={index,offset:saved.offset,fresh:true};
        }
      }
      if(s.next===null){
        const position=s.seek??v.currentTime;
        if(!info.complete&&position>=s.times[s.times.length-1][1]){
          hold(s);say('正在读取当前位置的英文字幕…');return;
        }
        s.next=nextAt(s.times,position);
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
      const resume=s.resume?.index===s.next;
      const continueSpeaker=resume&&!s.resume.fresh;
      const due=slot&&(resume||start<=v.currentTime+(estimated?clip.earlyBy:(s.holding ? .12 : .035)));
      if((due&&!clip)||(!slot&&!info.complete)){hold(s);say(info.message);return}
      const offset=resume?s.resume.offset:slot&&s.seek!==null?Math.max(0,s.seek-start):0;
      if(due&&offset>0){
        if(clip.live&&clip.bufferedSeconds<offset+.6){hold(s);say('正在准备当前位置的中文配音…');return}
        if(!clip.live&&offset>=clip.duration){s.next++;s.seek=null;s.resume=null;return}
      }
      if(!slot&&info.complete&&v.ended){stop('本段视频已结束。',false);return}
      const startTogether=due && s.holding && tracksOpening(s) && !v.ended;
      if(startTogether && (v.seeking||v.readyState<3))return;
      if(startTogether && !clip.live && s.primed!==s.next){
        // Prime the Windows decoder at zero gain while the opening frame is held.
        // Stop it before requesting play. The audible command restarts from the
        // original offset only after Chrome grants play and intent is still current.
        await rpc(s,'speaker',{seq:++s.seq,index:s.next,offset,picture:v.currentTime,volume:0});
        if(active!==s||s.version!==revision)return;
        await rpc(s,'speaker',{seq:++s.seq,index:null});
        if(active!==s||s.version!==revision||!s.intent)return;
        s.primed=s.next;
        if(restoreOpening(s))return;
      }
      if(s.holding&&!v.ended){
        if(!await releasePicture(s,revision))return;
      }else{s.opening=false;s.anchor=null}
      if(!due||(!v.ended&&(v.paused||v.seeking||v.readyState<3))){say('中文配音已开启');return}
      const index=s.next;
      s.resume=null;s.offset=offset;
      s.playing=index;s.seek=null;
      const result=await rpc(s,'speaker',{seq:++s.seq,index,live:!!clip.live,resume:continueSpeaker,offset,
        picture:v.currentTime,volume:volume(s)});
      if(active!==s||s.version!==revision)return;
      if(!result||!s.intent)return;
      setCue(clip.text||'');say(volume(s)===0?'视频音量已静音':'正在播放中文');event(s,resume&&offset>0?'cue_resume':'cue_start',index);
    }catch(e){
      if(active!==s)return;
      // Windows can still be closing the previous output stream after an audio switch.
      // Re-read the current cursor on the next poll. Never replay a speaker command.
      if(e.transport && (performance.now()-(s.transportSince??=performance.now()))<15000){
        hold(s);
        if(s.playing!==null)silence(s);
        retryDelay=450;
        say('正在恢复本机配音连接…');
      }else if(e.retryCursor && s.cursorRetries<4){
        retryDelay=150*(2**s.cursorRetries);
        s.cursorRetries++;
        say('正在连接本机音频设备…');
      }else stop(e.retryCursor?'本机播放器暂未就绪，请再点一次「使用中文配音」。':e.message);
    }finally{
      if(!retryDelay)s.transportSince=null;
      if(active===s)s.timer=setTimeout(()=>poll(s),retryDelay||(s.playing===null?110:85));
    }
  }
  function start(prepareOnly=false,recovering=false,recoverCue=null){
    if(!enabled() && !(recovering && power.recovering && power.phase==='warming')){
      say('请在 Ego Lite 扩展菜单中开启「YouTube 本机中文配音」。');return;
    }
    const id=videoId(),v=movie();
    if(!id||!v||!Number.isFinite(v.duration)||v.duration<=0||ad()){
      say('请等正片出现后再开启中文配音。');return;
    }
    if(v.playbackRate!==1){say('请先把播放速度设为正常。');return}
    const anchor=replacedOpening?.id===id ? replacedOpening.anchor :
      (atPlainOpening() && v.currentTime<=.035 ? v.currentTime : null);
    replacedOpening=null;
    const s=active={id,v,anchor,recoverCue,recoveringSession:recovering,port:chrome.runtime.connect({name:'on-page-dub'}),events:new AbortController(),
      seq:0,request:0,version:0,cursorRetries:0,transportSince:null,pending:new Map(),next:null,playing:null,seek:anchor??v.currentTime,
      intent:!prepareOnly,ownPauses:0,holding:false,opening:true,tabMuted:true,times:[],complete:false,job:null};
    const on=(name,fn)=>v.addEventListener(name,fn,{signal:s.events.signal});
    say('正在连接本机配音…');
    on('pause',()=>{
      if(s.ownPauses){s.ownPauses--;return}
      if(!v.paused||v.ended||ad())return;
      viewerPaused(s);
    });
    on('play',()=>{
      s.intent=true;s.needsPlay=false;
      if(!ad()&&(s.holding||s.opening))hold(s);
    });
    on('playing',()=>{if(s.opening&&s.holding&&!ad())hold(s)});
    on('timeupdate',()=>{if(s.opening&&s.holding)restoreOpening(s)});
    on('seeking',()=>{if(tracksOpening(s))return;s.recoverCue=null;silence(s,true);if(s.job)event(s,'seek')});
    on('ended',()=>setCue(''));
    on('seeked',()=>{if(tracksOpening(s)){restoreOpening(s);return}s.seek=v.currentTime;s.next=null});
    on('waiting',()=>{if(s.playing!==null)silence(s)});
    on('volumechange',()=>{if(s.job&&s.playing!==null)rpc(s,'volume',{volume:volume(s)}).catch(()=>{})});
    s.port.onDisconnect.addListener(()=>{
      if(active!==s)return;
      if(power.recovering){
        reconnect=rememberPlayback(s,power.epoch);
        stop('正在恢复本机配音。',false,false);
        s.v.pause();
      }else stop('连接已断开，请重新开启中文配音。');
    });
    s.port.onMessage.addListener(msg=>{
      if(active!==s)return;
      if(msg.deferred){deferred=s.id;stop('',false,false);return}
      if(msg.superseded){if(s.id===videoId()&&v===movie())v.pause();stop('已切换到另一个视频。',false);return}
      if(msg.fatal){stop(msg.fatal);return}
      if(typeof msg.tabMuted==='boolean'){
        s.tabMuted=msg.tabMuted;
        if(s.job&&s.playing!==null)rpc(s,'volume',{volume:volume(s)}).catch(()=>{});
      }
      if(msg.started){
        v.dispatchEvent(new Event('dub-lite-source-mute',{bubbles:true}));
        if(!v.hasAttribute('data-dub-lite-user-muted')){
          stop('无法接管当前视频的原声，请刷新视频后重试。');return;
        }
        s.job=msg.job;following=true;say('正在准备英文字幕和中文语音…');poll(s);return;
      }
      const p=s.pending.get(msg.id);
      if(!p)return;
      s.pending.delete(msg.id);
      if(msg.error)p.reject(Object.assign(Error(msg.error),{retryCursor:msg.retryCursor===true,transport:msg.transport===true}));
      else p.resolve(msg.body);
    });
    if(!prepareOnly)hold(s);
    s.port.postMessage({action:'start',video:id,position:s.seek,prepareOnly});
  }
  window.addEventListener('message',e=>{
    const s=active,m=e.data;
    if(!s?.job||e.source!==window||e.origin!==location.origin||m?.job!==s.job)return;
    if(m.type==='local-dub-meta'&&m.meta?.video===s.id)s.port.postMessage({action:'meta',meta:m.meta});
    if(m.type==='local-dub-prefix'&&Array.isArray(m.batch))s.port.postMessage({action:'prefix',offset:m.offset,batch:m.batch});
  });
  function panelState(){
    const id=videoId(), v=movie();
    const failed=failedSource(v);
    const unavailable=failed?sourceUnavailable:navigating||!v||v.readyState<1?'正在等待视频载入。':
      ad()?'广告结束后可用。':!Number.isFinite(v.duration)||v.duration<=0?'目前支持有英文字幕的录播视频。':
      v.ended?'视频已结束。':v.playbackRate!==1?'请把播放速度设为正常。':'';
    const current=active?.id===id && active.v===v;
    return {video:id,active:current,canSwitch:enabled()&&(current||!unavailable),
      message:failed?sourceUnavailable:current?message:unavailable||(seen===id&&message)||'正在等待视频播放。',cue:current&&!failed?cue:''};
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
  // Calling pause() on an already-held element doesn't emit a media pause event.
  // Honor the viewer's explicit pause command even in that interval.
  document.addEventListener('click',e=>{
    if(!e.isTrusted||!active?.holding)return;
    const button=e.target.closest?.('.ytp-play-button');
    if(button && /^(pause\b|暂停|暫停)/i.test(button.getAttribute('aria-label')||button.title||''))viewerPaused(active);
  },true);
  document.addEventListener('pointerdown',e=>{
    if(e.isTrusted && active?.opening && e.target.closest?.('.ytp-progress-bar-container,.ytp-progress-bar,[role="slider"],a[href*="t="]')){
      active.anchor=null;
    }
  },true);
  document.addEventListener('keydown',e=>{
    if(e.isTrusted && active?.holding && e.key==='MediaPause')viewerPaused(active);
    if(e.isTrusted && active?.opening && /^(ArrowLeft|ArrowRight|Home|End|[0-9jl,.])$/i.test(e.key))active.anchor=null;
  },true);
  document.addEventListener('play',consider,true);
  document.addEventListener('playing',consider,true);
  document.addEventListener('loadedmetadata',consider,true);
  document.addEventListener('visibilitychange',consider);
  document.addEventListener('yt-navigate-start',()=>{navigating=true;replacedOpening=null;if(active)stop('',false,false)});
  document.addEventListener('yt-navigate-finish',()=>{navigating=false;syncVideo()});
  window.addEventListener('pagehide',()=>{if(active)stop('',false)});
  syncVideo();setInterval(syncVideo,750);
})();
