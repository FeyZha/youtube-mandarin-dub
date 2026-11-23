// Read the same public transcript in the normal browser and the headless test.
export async function captionScript() {
  const fs = await import('node:fs/promises');
  const root = new URL('.', import.meta.url);
  const adapter = await fs.readFile(new URL('transcript-adapter.js',root),'utf8');
  return "if(location.hostname==='www.youtube.com' && top===self){window.__routeATestOptions={captionsOnly:true};"+adapter+"\n}";
}
export function captionsReady(id) {
  const s=window.__routeAIngest;
  return s?.video_id===id && s.player_video_id===id && s.captions_ms &&
    (window.ytInitialPlayerResponse?.videoDetails?.lengthSeconds || document.querySelector('#movie_player')?.getDuration?.());
}
export function extractCaptions() {
  const s=window.__routeAIngest, p=document.querySelector('#movie_player');
  const response=p?.getPlayerResponse?.()||window.ytInitialPlayerResponse;
  return {video:s.player_video_id,title:s.title,cues:s.cues,route:s.caption_route,
    duration:Number(response?.videoDetails?.lengthSeconds||p.getDuration()),
    live:!!response?.videoDetails?.isLive, languages:(response?.captions?.playerCaptionsTracklistRenderer?.captionTracks||[]).map(t=>t.languageCode)};
}
export async function collect(folderURL) {
  const fs = await import('node:fs/promises');
  const folder = new URL(folderURL);
  const settings = JSON.parse(await fs.readFile(new URL('capture-request.json',folder),'utf8'));
  const shared = Number.isInteger(settings.test_space);
  const task = await taskSpace(shared ? settings.test_space : '视频字幕 ' + settings.job);
  const page = shared ? await task.newPage() : task.page('p1');
  let registration;
  try {
    registration = await page.cdp('Page.addScriptToEvaluateOnNewDocument',{source:await captionScript()});
    await page.goto('https://www.youtube.com/watch?v='+settings.video,{waitUntil:'commit',timeout:25000});
    await page.waitForFunction(captionsReady,settings.video,{timeout:38000});
    const result=await page.evaluate(extractCaptions);
    if(result.video!==settings.video||!result.cues?.length)throw Error('字幕与当前视频不匹配');
    await fs.writeFile(new URL('captions.tmp',folder),JSON.stringify(result));
    await fs.rename(new URL('captions.tmp',folder),new URL('captions.json',folder));
  } finally {
    if(task.ownership==='agent'){
      if(registration)await page.cdp('Page.removeScriptToEvaluateOnNewDocument',{identifier:registration.identifier}).catch(()=>{});
      if(shared)await page.close();else await task.finish({keep:[]});
    }
  }
}
