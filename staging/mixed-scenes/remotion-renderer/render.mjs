import {readFile, mkdir, rename, unlink} from 'node:fs/promises';
import {resolve, dirname, join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle} from '@remotion/bundler';
import {selectComposition, renderMedia, openBrowser} from '@remotion/renderer';
const here=dirname(fileURLToPath(import.meta.url));
const jobs=JSON.parse(await readFile(process.argv[2],'utf8'));
const kinds=new Set(['title','text','steps','comparison','diagram','timeline','statistic','checklist']);
if(!Array.isArray(jobs)||!jobs.length||jobs.length>300)throw Error('Invalid graphic batch');
const outdir=resolve(process.argv[3]); await mkdir(outdir,{recursive:true});
for(const j of jobs){
  if(typeof j.id!=='string'||!(/^[a-z0-9_-]{1,80}$/).test(j.id)||!kinds.has(j.template)||!Array.isArray(j.labels)||
      j.labels.length<1||j.labels.length>4||j.labels.some(x=>typeof x!=='string'||!x.trim()||x.length>110)||
      !Number.isInteger(j.frames)||j.frames<1||j.frames>120||j.fps!==30||
      ![360,480,540,640,720,960,1080,1280,1920].includes(j.width)||![360,480,540,640,720,960,1080,1280,1920].includes(j.height))throw Error('Invalid graphic spec');
}
if(new Set(jobs.map(j=>j.id)).size!==jobs.length)throw Error('Duplicate graphic id');
const serveUrl=await bundle({entryPoint:join(here,'src/index.jsx')});
const browserExecutable=process.env.FF_REMOTION_BROWSER||undefined;
const browser=await openBrowser('chrome',{browserExecutable,logLevel:'error'});
try{
 for(const j of jobs){
  const outputLocation=join(outdir,j.id+'.tmp.mp4'), final=join(outdir,j.id+'.mp4');
  const inputProps={template:j.template,labels:j.labels,frames:j.frames,fps:j.fps,width:j.width,height:j.height,illustrative:j.illustrative===true};
  await unlink(outputLocation).catch(()=>{});
  const composition=await selectComposition({serveUrl,id:'FacelessForgeGraphic',inputProps,puppeteerInstance:browser,logLevel:'error'});
  await renderMedia({serveUrl,composition,inputProps,codec:'h264',pixelFormat:'yuv420p',outputLocation,concurrency:1,muted:true,
    puppeteerInstance:browser,logLevel:'error',timeoutInMilliseconds:30000,overwrite:true});
  await rename(outputLocation,final);
  process.stdout.write(JSON.stringify({id:j.id,frames:j.frames,width:j.width,height:j.height,engine:'remotion'})+'\n');
 }
}finally{await browser.close({silent:true});}
