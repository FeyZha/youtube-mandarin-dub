// Runs inside the anonymous YouTube reader tab. The tab is prepared without a video.
export async function directCaptions({video,job,fromPlayer=false,relay=false}){
  const cfg=window.ytcfg, context=cfg?.get('INNERTUBE_CONTEXT');
  if(!context?.client?.clientVersion)throw Error('YouTube context unavailable');
  const controller=new AbortController();
  window.dubCaptionRequest?.controller.abort();
  window.dubCaptionRequest={job,controller};
  const timeout=setTimeout(()=>controller.abort(),16000);
  const now=()=>(performance.timeOrigin+performance.now())/1000;
  const timing={request:now(),route:'get_panel_prepared'};

  async function transcript(){
    // Observed public watch-page parameter format. The normal page is the fallback.
    const params=btoa(String.fromCharCode(0xaa,9,15,10,11)+video+String.fromCharCode(24,1));
    const headers={'Content-Type':'application/json','X-Youtube-Client-Version':context.client.clientVersion,
      'X-Youtube-Client-Name':String(cfg.get('INNERTUBE_CONTEXT_CLIENT_NAME')||1)};
    const visitor=context.client.visitorData||cfg.get('VISITOR_DATA');
    if(visitor)headers['X-Goog-Visitor-Id']=visitor;
    // Select English for the transcript request even when the watch page UI is Chinese.
    const englishContext={...context,client:{...context.client,hl:'en'}};
    const r=await fetch('/youtubei/v1/get_panel?prettyPrint=false',{method:'POST',headers,credentials:'same-origin',
      body:JSON.stringify({context:englishContext,panelId:'PAmodern_transcript_view',params}),signal:controller.signal});
    if(!r.ok)throw Error('Transcript HTTP '+r.status);
    const cues=[];
    function visit(obj){
      if(!obj||typeof obj!=='object')return;
      const v=obj.transcriptSegmentViewModel||obj.transcriptSegmentRenderer;
      if(v){
        const label=v.timestamp??v.startTimeText?.simpleText;
        if(!/^(?:\d+:)*\d+$/.test(label??''))return;
        const text=v.simpleText??v.snippet?.runs?.map(run=>run.text).join('');
        cues.push({start_label:label,text:text||null,index:cues.length,
          start_s:label.split(':').reduce((s,n)=>s*60+Number(n),0)});
        return;
      }
      for(const item of Object.values(obj))visit(item);
    }
    const data=await r.json();
    visit(data);
    if(cues.length<2||!cues.some(c=>c.text))throw Error('No usable transcript');
    timing.rows=now();
    return cues;
  }

  function playerMetadata(response){
    const details=response?.videoDetails,duration=Number(details?.lengthSeconds);
    if(response?.playabilityStatus?.status!=='OK'||details?.videoId!==video||!Number.isFinite(duration)||duration<=0)return null;
    return {video:details.videoId,title:details.title,duration,live:!!details.isLive,
      languages:(response.captions?.playerCaptionsTracklistRenderer?.captionTracks||[]).map(t=>t.languageCode)};
  }
  async function metadata(){
    // Read the site's own embedded player JSON as data; no page scripts or video media run.
    const r=await fetch('/watch?v='+video,{credentials:'same-origin',signal:controller.signal});
    if(!r.ok||new URL(r.url).searchParams.get('v')!==video)throw Error('Watch page unavailable');
    timing.response=now();
    const reader=r.body.getReader(),decoder=new TextDecoder();
    let html='', objectAt=-1, cursor=0, depth=0, inString=false, escaped=false;
    try{
      while(html.length<4_000_000){
        const {value,done}=await reader.read();
        if(done)break;
        html+=decoder.decode(value,{stream:true});
        if(objectAt<0){
          const start=/\bvar\s+ytInitialPlayerResponse\s*=\s*(?=\{)/.exec(html);
          if(!start)continue;
          objectAt=cursor=start.index+start[0].length;
        }
        // Only this JSON object belongs to the player. Later statements can
        // arrive in another packet and are not part of its metadata.
        let end=0;
        for(;cursor<html.length;cursor++){
          const ch=html[cursor];
          if(inString){
            if(escaped)escaped=false;
            else if(ch==='\\')escaped=true;
            else if(ch==='"')inString=false;
          }else if(ch==='"')inString=true;
          else if(ch==='{')depth++;
          else if(ch==='}'&&--depth===0){end=cursor+1;break}
        }
        if(!end)continue;
        const meta=playerMetadata(JSON.parse(html.slice(objectAt,end)));
        if(!meta)throw Error('Unconfirmed video metadata');
        return meta;
      }
      throw Error('Missing embedded player data');
    }finally{reader.cancel().catch(()=>{})}
  }
  async function selectMetadata(){
    let meta, source='watch_html';
    if(fromPlayer){
      // Keep listening to the native player when its HTML backup starts.
      let poll,backup;
      const native=new Promise((resolve,reject)=>{
        function check(){
          if(controller.signal.aborted){reject(Error('Player metadata cancelled'));return}
          if(new URL(location.href).searchParams.get('v')===video){
            const value=playerMetadata(document.querySelector('#movie_player')?.getPlayerResponse?.())
              ||playerMetadata(document.querySelector('ytd-watch-flexy')?.playerData)
              ||playerMetadata(window.ytInitialPlayerResponse);
            if(value){resolve({meta:value,source:'watch_player'});return}
          }
          poll=setTimeout(check,25);
        }
        check();
      });
      const html=new Promise((resolve,reject)=>{
        backup=setTimeout(()=>metadata().then(value=>resolve({meta:value,source:'watch_html'}),reject),1800);
      });
      try{({meta,source}=await Promise.any([native,html]))}
      finally{clearTimeout(poll);clearTimeout(backup)}
    }else meta=await metadata();
    timing.metadataSource=source;
    timing.metadata=now();
    if(relay)window.postMessage({type:'local-dub-meta',job,meta},location.origin);
    else window.noteDubCaptionMetadata?.({job,meta})?.catch(()=>{});
    return meta;
  }
  try{
    const [cues,meta]=await Promise.all([transcript(),selectMetadata()]);
    return {result:{...meta,cues,route:timing.route},timing};
  }catch(e){
    throw Error(String(e)+' '+JSON.stringify(timing));
  }finally{
    clearTimeout(timeout);controller.abort();
    if(window.dubCaptionRequest?.job===job)delete window.dubCaptionRequest;
  }
}
