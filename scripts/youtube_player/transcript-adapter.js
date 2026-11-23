/* Research adapter: read the public page's own transcript parameters and audio
   buffers. Bounded copies only; no full-video downloads or request signing. */
(() => {
  const state=window.__routeAIngest={started_ms:performance.now(),streams:[],errors:[],caption_route:null,panel_attempts:[]};
  const original=MediaSource.prototype.addSourceBuffer;
  if(!window.__routeATestOptions?.captionsOnly)MediaSource.prototype.addSourceBuffer=function(type){
    const sb=original.apply(this,arguments);
    const row={id:state.streams.length,type,created_ms:performance.now(),chunks:[],bytes:0,appends:[],ranges:[],coverage_ms:{}};
    state.streams.push(row);
    if(type.startsWith('audio/')){
      const append=sb.appendBuffer;
      sb.appendBuffer=function(data){
        const bytes=ArrayBuffer.isView(data)?new Uint8Array(data.buffer,data.byteOffset,data.byteLength):new Uint8Array(data);
        const copy=row.bytes+bytes.length<=4*1024*1024?bytes.slice():null;
        const result=append.apply(this,arguments);
        if(copy){row.chunks.push(copy);row.bytes+=copy.length;}else row.limit_reached=true;
        row.appends.push({ms:performance.now(),bytes:bytes.length,video_time:document.querySelector('video')?.currentTime});
        return result;
      };
      sb.addEventListener('updateend',()=>{
        row.ranges=Array.from({length:sb.buffered.length},(_,i)=>[sb.buffered.start(i),sb.buffered.end(i)]);
        for(let sec=1;sec<=30;sec++)if(!row.coverage_ms[sec]&&row.ranges.some(([a,b])=>a<=.1&&b>=sec))row.coverage_ms[sec]=performance.now();
      });
    }
    return sb;
  };
  state.restore=()=>{MediaSource.prototype.addSourceBuffer=original;};
  const walk=(x,visit,depth=0)=>{if(!x||typeof x!=='object'||depth>45)return;for(const[k,v]of Object.entries(x)){visit(k,v,x);if(typeof v==='object')walk(v,visit,depth+1);}};
  const seconds=label=>String(label).split(':').reduce((a,b)=>a*60+Number(b),0);
  const normalize=rows=>rows.map((x,index)=>({...x,index,start_s:seconds(x.start_label)}));
  const parse=result=>{
    const rows=[];
    walk(result,(k,v)=>{
      if(k==='transcriptSegmentViewModel')rows.push({start_label:v.timestamp,text:v.simpleText});
      if(k==='transcriptSegmentRenderer')rows.push({start_label:v.startTimeText?.simpleText,text:v.snippet?.runs?.map(y=>y.text).join('')});
    });
    return normalize(rows.filter(x=>x.start_label&&Number.isFinite(seconds(x.start_label))).map(x=>({...x,text:x.text||null})));
  };

  // User-supplied observed wire shape, explicitly experimental, not a stable API.
  const selectedId=new URL(location.href).searchParams.get('v');
  const validId=/^[A-Za-z0-9_-]{11}$/.test(selectedId||'');
  if(validId)state.video_id=selectedId;
  const options=window.__routeATestOptions||{};
  const earlyParams=validId?btoa(String.fromCharCode(0xaa,0x09,0x0f,0x0a,0x0b)+selectedId+String.fromCharCode(0x18,0x01)):null;
  let earlySent=false,pageSent=false,pageScanAfter=0;
  const fetchPanel=async(params,kind)=>{
    const attempt={kind,started_ms:performance.now(),status:null,finished_ms:null};
    state.panel_attempts.push(attempt);
    if(!state.panel_request_ms)state.panel_request_ms=attempt.started_ms;
    try{
      if(options.forcePanelFailure||(kind==='generated_early'&&options.forceEarlyFailure))
        throw Error('Controlled get_panel failure for '+kind+' fallback verification');
      const ctx=window.ytcfg.get('INNERTUBE_CONTEXT');
      const visitor=ctx.client.visitorData||window.ytcfg.get('VISITOR_DATA');
      const headers={'Content-Type':'application/json','X-Youtube-Client-Name':String(window.ytcfg.get('INNERTUBE_CONTEXT_CLIENT_NAME')||1),
        'X-Youtube-Client-Version':ctx.client.clientVersion};
      if(visitor)headers['X-Goog-Visitor-Id']=visitor;
      const r=await fetch('/youtubei/v1/get_panel?prettyPrint=false',{
        method:'POST',credentials:'same-origin',signal:AbortSignal.timeout(8000),headers,
        body:JSON.stringify({context:ctx,panelId:'PAmodern_transcript_view',params})
      });
      attempt.status=r.status;
      if(!r.ok)throw Error('get_panel HTTP '+r.status);
      const rows=parse(await r.json());
      if(rows.length<2)throw Error('get_panel returned no usable transcript');
      attempt.cue_count=rows.length;attempt.success=true;
      if(!state.captions_ms){state.cues=rows;state.captions_ms=performance.now();state.caption_route=kind==='generated_early'?'get_panel_early':'get_panel_page_params';}
      state.api_cues=rows;
    }catch(e){attempt.error=String(e);attempt.success=false;state.errors.push({stage:kind,message:String(e),ms:performance.now()});}
    finally{attempt.finished_ms=performance.now();}
  };
  const timer=setInterval(()=>{
    const video=document.querySelector('video');
    if(!options.captionsOnly || !document.querySelector('#movie_player')?.classList.contains('ad-showing')){
      if(video){video.muted=true;video.pause();}
    }
    const info=document.querySelector('#movie_player')?.getPlayerResponse?.()||window.ytInitialPlayerResponse;
    if(!state.metadata_ms&&info?.videoDetails){
      state.metadata_ms=performance.now();state.player_video_id=info.videoDetails.videoId;state.title=info.videoDetails.title;
      if(state.player_video_id!==state.video_id){state.errors.push({stage:'identity',message:'Player video does not match selected URL'});clearInterval(timer);return;}
    }
    const ctx=window.ytcfg?.get('INNERTUBE_CONTEXT');
    if(ctx?.client?.clientVersion){
      if(!state.config_ms)state.config_ms=performance.now();
      if(!earlySent&&!options.disableEarly&&earlyParams){earlySent=true;fetchPanel(earlyParams,'generated_early');}
      // Only read the heavier page data if early retrieval has failed or stalled.
      const first=state.panel_attempts.find(x=>x.kind==='generated_early');
      const needPage=options.disableEarly||!earlyParams||first?.success===false||(first&&performance.now()-first.started_ms>1500);
      if(!state.captions_ms&&!pageSent&&needPage&&performance.now()>pageScanAfter&&window.ytInitialData){
        pageScanAfter=performance.now()+160;
        let params;
        walk(window.ytInitialData,(k,v)=>{if(k==='videoDescriptionTranscriptSectionRenderer')walk(v,(key,value)=>{if(key==='globalConfiguration'&&value?.params&&!params)params=value.params;});});
        if(params){pageSent=true;fetchPanel(params,'page_params');}
      }
    }
    const completedFailures=state.panel_attempts.length&&state.panel_attempts.every(x=>x.success===false);
    const timedOut=performance.now()-(state.panel_request_ms||state.started_ms)>3500;
    if(!state.captions_ms&&!state.caption_button_ms&&((pageSent&&completedFailures)||timedOut)){
      const button=document.querySelector('ytd-video-description-transcript-section-renderer button');
      if(button){state.caption_button_ms=performance.now();button.click();}
    }
    if(!state.captions_ms&&state.caption_button_ms){
      const rows=[...document.querySelectorAll('transcript-segment-view-model,ytd-transcript-segment-renderer')];
      if(rows.length>2){state.captions_ms=performance.now();state.caption_route='native_panel_fallback';state.cues=normalize(rows.map(x=>({start_label:x.querySelector('[aria-hidden="true"],.segment-timestamp')?.textContent,text:x.querySelector('span[role="text"],.segment-text')?.textContent||null})));}
    }
    if(options.captionsOnly&&state.captions_ms&&state.player_video_id){clearInterval(timer);state.finished_ms=performance.now();}
    if(performance.now()>30000||(state.captions_ms&&state.streams.some(x=>x.coverage_ms[27]))){clearInterval(timer);state.finished_ms=performance.now();}
  },40);
})();
