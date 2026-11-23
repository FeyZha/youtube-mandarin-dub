// Installed at document start in the private subtitle reader. Leave the original
// response available to the existing whole-track validator and fallback logic.
export function observeCaptionStream(fixedJob,relayVideo=null){
  if(location.origin!=='https://www.youtube.com'||top!==self)return;
  const original=window.fetch;
  async function observe(response,job){
    const reader=response.body.getReader(), decoder=new TextDecoder();
    const stream=crypto.randomUUID();
    let buffer='',at=0,quote=-1,escaped=false,key=false,colon=false,start=-1,depth=0,count=0,metadataSent=false;
    try{
      for(;;){
        const {value,done}=await reader.read();
        if(done)break;
        buffer+=decoder.decode(value,{stream:true});
        const batch=[];
        for(;at<buffer.length;at++){
          const c=buffer[at];
          if(quote>=0){
            if(escaped){escaped=false;continue}
            if(c==='\\'){escaped=true;continue}
            if(c==='"'){
              if(start<0){
                const token=buffer.slice(quote+1,at);
                key=token==='transcriptSegmentViewModel'||token==='transcriptSegmentRenderer';
                colon=false;
              }
              quote=-1;
            }
            continue;
          }
          if(c==='"'){quote=at;continue}
          if(start>=0){
            if(c==='{')depth++;
            if(c==='}'&&--depth===0){
              const v=JSON.parse(buffer.slice(start,at+1)), label=v.timestamp??v.startTimeText?.simpleText;
              if(/^(?:\d+:)*\d+$/.test(label??'')){
                const text=v.simpleText??v.snippet?.runs?.map(run=>run.text).join('');
                batch.push({start_s:label.split(':').reduce((s,n)=>s*60+Number(n),0),text:typeof text==='string'?text:null});
              }
              start=-1;
            }
          }else if(/\s/.test(c)){continue}
          else if(key&&c===':'){colon=true;key=false}
          else if(colon&&c==='{'){start=at;depth=1;colon=false}
          else{key=false;colon=false}
        }
        const keep=start>=0?start:quote>=0?quote:at;
        buffer=buffer.slice(keep);at-=keep;
        if(start>=0)start-=keep;
        if(quote>=0)quote-=keep;
        if(batch.length){
          if(fixedJob&&!relayVideo&&!metadataSent){
            const p=window.ytInitialPlayerResponse, d=p?.videoDetails;
            if(p?.playabilityStatus?.status==='OK'&&d?.videoId===new URL(location.href).searchParams.get('v')){
              metadataSent=true;
              window.noteDubCaptionMetadata?.({job,meta:{video:d.videoId,title:d.title,duration:Number(d.lengthSeconds),
                live:!!d.isLive,languages:(p.captions?.playerCaptionsTracklistRenderer?.captionTracks||[]).map(t=>t.languageCode)}})?.catch(()=>{});
            }
          }
          const offset=count;count+=batch.length;
          if(relayVideo)window.postMessage({type:'local-dub-prefix',job,offset,batch},location.origin);
          else await window.sendDubCaptionChunk({job,stream,offset,batch});
        }
      }
    }finally{reader.releaseLock()}
  }
  const wrapped=async function(...args){
    const response=await original.apply(this,args);
    const job=fixedJob||window.dubCaptionRequest?.job;
    if(job&&response.ok&&response.body&&new URL(response.url,location.href).pathname==='/youtubei/v1/get_panel'){
      try{
        const body=JSON.parse(args[1]?.body);
        if(body.panelId==='PAmodern_transcript_view'&&(!relayVideo||
           body.params===btoa(String.fromCharCode(0xaa,9,15,10,11)+relayVideo+String.fromCharCode(24,1)))){
          if(relayVideo)restore();
          observe(response.clone(),job).catch(()=>{});
        }
      }catch{}
    }
    return response;
  };
  function restore(){if(window.fetch===wrapped)window.fetch=original}
  window.fetch=wrapped;
  if(relayVideo)setTimeout(restore,18000);
}
