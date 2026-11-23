import {createRequire} from 'node:module';
import {homedir} from 'node:os';
import path from 'node:path';
import * as fs from 'node:fs/promises';
import readline from 'node:readline';
import {captionScript,captionsReady,extractCaptions} from './captions.mjs';
import {directCaptions} from './direct_captions.mjs';
import {observeCaptionStream} from './caption_stream.mjs';

const require=createRequire(import.meta.url);
const root=process.argv[2];
async function browserLibrary(){
  try{return require('playwright-core')}catch{}
  const links=path.join(process.env.LOCALAPPDATA??path.join(homedir(),'AppData/Local'),'ms-playwright','.links');
  for(const file of await fs.readdir(links)){
    try{
      const pkg=(await fs.readFile(path.join(links,file),'utf8')).trim();
      if(require(path.join(pkg,'package.json')).name==='playwright-core')return require(pkg);
    }catch{}
  }
  throw Error('本机找不到 Playwright 的 Chrome 驱动');
}
async function save(dir,name,data){
  const dest=path.join(dir,name);
  await fs.writeFile(dest+'.tmp',JSON.stringify(data));
  await fs.rename(dest+'.tmp',dest);
}
const input=readline.createInterface({input:process.stdin});
input.pause();
let closing=false,browser,active=null;
input.on('close',()=>{closing=true;browser?.close().catch(()=>{})});
try{
  const {chromium}=await browserLibrary();
  browser=await chromium.launch({channel:'chrome',headless:true,args:['--mute-audio','--disable-audio-output']});
  const context=await browser.newContext();
  const adapter=await captionScript(), bootstrap=await context.newPage();
  async function publishMetadata(task){
    const meta=task.metadata.get(task.source);
    if(!meta||task.metaSent)return;
    task.metaSent=true;
    await save(task.dir,'caption-stream-meta.json',meta);
  }
  await context.exposeBinding('noteDubCaptionMetadata',async({page,frame},{job,meta})=>{
    const task=active;
    if(!task||task.job!==job||task.stopped||closing||frame!==page.mainFrame()||
       (page!==bootstrap&&page!==task.page)||meta?.video!==task.video||
       !Number.isFinite(meta.duration)||meta.duration<=0||!Array.isArray(meta.languages))return;
    task.metadata.set(page,meta);
    await publishMetadata(task);
  });
  await context.exposeBinding('sendDubCaptionChunk',async({page,frame},packet)=>{
    const task=active;
    if(!task||task.stopped||closing||task.job!==packet?.job||frame!==page.mainFrame())return;
    if(page!==bootstrap&&page!==task.page)return;
    if(!Array.isArray(packet.batch)||!packet.batch.length)return;
    if(!task.stream&&packet.offset===0){task.stream=packet.stream;task.source=page}
    if(!task.stream||task.stream!==packet.stream||page!==task.source||packet.offset!==task.rows)return;
    task.rows+=packet.batch.length;
    await fs.appendFile(path.join(task.dir,'caption-stream.ndjson'),
      JSON.stringify({video:task.video,epoch:Date.now()/1000,offset:packet.offset,cues:packet.batch})+'\n');
    await publishMetadata(task);
  });
  await bootstrap.addInitScript(observeCaptionStream,null);
  // Only the reader's generic tab needs this filter; the viewer and fallback are separate.
  await bootstrap.route('**/*',route=>{
    const request=route.request(),url=new URL(request.url());
    const documentRequest=request.resourceType()==='document';
    const data=url.origin==='https://www.youtube.com'&&
      ((url.pathname==='/watch'&&request.method()==='GET')||
       (url.pathname==='/youtubei/v1/get_panel'&&request.method()==='POST'));
    return documentRequest||data?route.continue():route.abort();
  });
  let prepared=false, warming, configEpoch=null;
  function prepare(){
    if(!warming&&!prepared)warming=(async()=>{
      try{
        await bootstrap.goto('https://www.youtube.com/',{waitUntil:'commit',timeout:28000});
        await bootstrap.waitForFunction(()=>location.origin==='https://www.youtube.com'&&
          !!window.ytcfg?.get?.('INNERTUBE_CONTEXT')?.client?.clientVersion,null,{timeout:10000});
        // The reader only needs the public client configuration from this document.
        await bootstrap.evaluate(()=>window.stop());
        prepared=true;configEpoch=Date.now()/1000;
      }catch{}finally{warming=null}
    })();
    return warming;
  }
  async function readWatchPage(task){
    const {video}=task;
    const page=await context.newPage();
    const timing={};
    try{
      if(task.stopped)throw Error('字幕任务已结束');
      task.page=page;
      await page.addInitScript({content:adapter});
      await page.addInitScript(observeCaptionStream,task.job);
      timing.navigation=Date.now()/1000;
      await page.goto('https://www.youtube.com/watch?v='+video,{waitUntil:'commit',timeout:35000});
      timing.commit=Date.now()/1000;
      await page.waitForFunction(captionsReady,video,{timeout:40000});
      const result=await page.evaluate(extractCaptions);
      Object.assign(timing,await page.evaluate(()=>{
        const s=window.__routeAIngest,epoch=ms=>ms?(performance.timeOrigin+ms)/1000:null;
        const nav=performance.getEntriesByType('navigation')[0];
        return {response:epoch(nav?.responseStart),config:epoch(s.config_ms),request:epoch(s.panel_request_ms),
          rows:epoch(s.captions_ms),metadata:epoch(s.metadata_ms),route:s.caption_route};
      }));
      return {result,timing};
    }catch(e){
      if(task.stopped||closing||!timing.commit)throw e;
      const status=await page.evaluate(()=>{
        const s=window.__routeAIngest;
        return {matched:s?.player_video_id===s?.video_id&&!!s?.player_video_id,
          rows:s?.cues?.length??0,config:!!s?.config_ms,playability:window.ytInitialPlayerResponse?.playabilityStatus?.status,
          attempts:s?.panel_attempts?.map(a=>({kind:a.kind,status:a.status,success:a.success}))};
      }).catch(()=>null);
      throw Error(String(e)+' '+JSON.stringify(status));
    }finally{if(task.page===page)task.page=null;await page.close().catch(()=>{})}
  }
  function stop(task){
    if(!task||task.stopped)return;
    task.stopped=true;
    clearTimeout(task.timer);
    task.cancelBackup?.();
    task.page?.close().catch(()=>{});
    if(task.direct)bootstrap.evaluate(job=>{
      if(window.dubCaptionRequest?.job===job)window.dubCaptionRequest.controller.abort();
    },task.job).catch(()=>{});
  }
  async function capture({job,video}){
    if(!/^[0-9a-f]{32}$/.test(job)||!/^[A-Za-z0-9_-]{11}$/.test(video))throw Error('无效视频');
    if(closing)return;
    stop(active);
    const dir=path.resolve(root,'../../sessions',job);
    const task=active={job,video,dir,rows:0,metadata:new Map(),received:Date.now()/1000,preparedAtClick:prepared,stopped:false};
    let fallback;
    const normal=()=>fallback??=readWatchPage(task);
    try{
      const quick=(async()=>{
        // If the viewer was selected before its blank player became ready, it is
        // already loading the selected movie. Start both caption paths now.
        if(!prepared)await prepare();
        if(!prepared||task.stopped||closing)throw Error('字幕快捷入口尚未就绪');
        task.direct=true;
        return bootstrap.evaluate(directCaptions,{video,job});
      })();
      const backup=new Promise((resolve,reject)=>{
        task.cancelBackup=()=>reject(Error('字幕任务已结束'));
        const start=()=>{if(!task.stopped)normal().then(resolve,reject)};
        if(task.preparedAtClick)
          task.timer=setTimeout(start,3000);
        else start();
        quick.catch(e=>{task.directError=String(e).slice(0,240);clearTimeout(task.timer);start()});
      });
      const answer=await Promise.any([quick,backup]);
      if(task.stopped||closing)return;
      const {result,timing}=answer;
      if(result.video!==video||!result.cues?.length)throw Error('字幕与视频不匹配');
      await save(dir,'captions.json',result);
      await save(dir,'caption-timing.json',{received:task.received,prepared:task.preparedAtClick,bootstrapConfig:configEpoch,
        fallbackStarted:!!fallback,directError:task.directError,...timing,saved:Date.now()/1000}).catch(console.error);
    }catch(e){if(!task.stopped&&!closing)await save(dir,'caption-error.json',{error:String(e),
      causes:e.errors?.map(String),prepared:task.preparedAtClick,bootstrapConfig:configEpoch})}
    finally{stop(task);if(active===task)active=null}
  }
  input.on('line',line=>{
    const cmd=JSON.parse(line);
    if(cmd.prepare){if(!closing)prepare();return}
    capture(cmd).catch(e=>console.error(e));
  });
  input.resume();
  if(closing)await browser.close();
  else {
    // Start the generic connection with the models. A failed warm-up leaves the
    // normal watch-page fallback available when the user selects a video.
    await prepare();
    if(!closing)await save(root,'reader-ready.json',{epoch_s:Date.now()/1000,pid:process.pid,prepared});
    await new Promise(resolve=>browser.on('disconnected',resolve));
  }
}finally{input.close();await browser?.close().catch(()=>{})}
