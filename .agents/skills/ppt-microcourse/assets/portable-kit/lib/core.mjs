import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {spawn} from 'node:child_process';
import {createRequire} from 'node:module';
import http from 'node:http';
const require = createRequire(import.meta.url);
export const sha = p => crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
export const save = (p, obj) => fs.writeFileSync(p, JSON.stringify(obj, null, 2));
export function inside(root, rel) {
  if (typeof rel !== 'string' || !rel || path.isAbsolute(rel) || /^[A-Za-z]:/.test(rel) || rel.includes('\\')) throw Error(`项目路径必须为相对路径，使用 /：${rel}`);
  const result = path.resolve(root, rel), sub = path.relative(root, result);
  if (sub === '..' || sub.startsWith('..' + path.sep)) throw Error(`路径超出项目目录：${rel}`);
  if (fs.existsSync(result)) {
    const real = path.relative(fs.realpathSync(root), fs.realpathSync(result));
    if (real === '..' || real.startsWith('..' + path.sep)) throw Error(`符号链接超出项目目录：${rel}`);
  }
  return result;
}
export function run(bin, args, timeout=60000) {
  return new Promise((resolve,reject) => {
    const child = spawn(bin,args,{windowsHide:true,stdio:['ignore','pipe','pipe']});
    let out='',err='';
    const timer=setTimeout(()=>{child.kill();reject(Error(`执行超时：${path.basename(bin)}`));},timeout);
    child.stdout.on('data',b=>out+=b); child.stderr.on('data',b=>err=(err+b).slice(-16000));
    child.on('error',e=>{clearTimeout(timer);reject(e);});
    child.on('close',code=>{clearTimeout(timer);code===0?resolve(out||err):reject(Error(`${path.basename(bin)} 退出 ${code}\n${err.slice(-3000)}`));});
  });
}
export function binaries() {
  return {ffmpeg:process.env.MICROCOURSE_FFMPEG || require('@ffmpeg-installer/ffmpeg').path,
    ffprobe:process.env.MICROCOURSE_FFPROBE || require('@ffprobe-installer/ffprobe').path};
}
export async function probe(file) {
  return JSON.parse(await run(binaries().ffprobe,['-v','error','-show_streams','-show_format','-of','json',file]));
}
export function subtitles(s, duration) {
  const blocks=s.replace(/^\uFEFF/,'').trim().split(/\r?\n\s*\r?\n/);let end=0;
  const seconds=a=>+a[0]*3600 + +a[1]*60 + +a[2] + +a[3]/1000;
  for (const b of blocks) {
    const lines=b.split(/\r?\n/),m=lines[1]?.match(/^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$/);
    if (!/^\d+$/.test(lines[0]) || !m || !lines.slice(2).join('').trim()) throw Error('SRT格式或字幕正文不完整');
    const start=seconds(m.slice(1,5)),stop=seconds(m.slice(5,9));
    if (!(start>=end && stop>start && stop<=duration+0.05)) throw Error('SRT时间重叠或超出成片');
    end=stop;
  }
  return blocks.length;
}
export function loadProject(configPath) {
  const root=path.dirname(path.resolve(configPath));const c=JSON.parse(fs.readFileSync(configPath,'utf8'));
  if (c.schema_version!==1 || c.engine!=='html_seek') throw Error('仅支持 schema_version:1 / engine:html_seek');
  for (const key of ['html','audio','srt']) if (!fs.statSync(inside(root,c[key])).isFile()) throw Error(`缺少 ${key}`);
  if (!Number.isInteger(c.width) || !Number.isInteger(c.height) || c.width<160 || c.height<90 || c.width%2 || c.height%2 || c.width>3840 || c.height>2160) throw Error('画布尺寸须为合理的偶数像素');
  if (!Number.isInteger(c.fps) || c.fps<1 || c.fps>60 || !Number.isFinite(c.duration) || c.duration<=0 || c.duration>7200) throw Error('时长或帧率无效');
  if (!['approved','technical_test'].includes(c.content_status)) throw Error('须记录口播已审核 approved；技术样例用 technical_test');
  if (c.audio_sha256 !== sha(inside(root,c.audio))) throw Error('音频指纹不符：检查是否误用了其他内容的音频');
  if (!Array.isArray(c.fonts) || !c.fonts.length) throw Error('需要随包字体，防止跨机器字体替换');
  for (const f of c.fonts) {
    if (!f.family || !fs.statSync(inside(root,f.file)).isFile()) throw Error('字体声明无效');
  }
  const cues=subtitles(fs.readFileSync(inside(root,c.srt),'utf8'),c.duration);
  return {root,c,cues};
}
export async function doctor() {
  const major=+process.versions.node.split('.')[0];
  if (![22,24].includes(major)) throw Error('请使用独立安装的 Node.js 22 或 24 LTS');
  const bins=binaries();
  const encoders=await run(bins.ffmpeg,['-hide_banner','-encoders']);
  if (!encoders.includes('libx264') || !encoders.includes(' aac ')) throw Error('FFmpeg必须包含libx264和AAC编码器');
  const {chromium}=await import('playwright');
  const b=await chromium.launch({headless:true,timeout:60000});
  let browserVersion;try {browserVersion=b.version();const p=await b.newPage();await p.setContent('<b>OK</b>');await p.screenshot();} finally {await b.close();}
  return {platform:process.platform,arch:process.arch,node:process.version,playwright:require('playwright/package.json').version,browser:browserVersion,
    ffmpeg:(await run(bins.ffmpeg,['-version'])).split('\n')[0],ffprobe:(await run(bins.ffprobe,['-version'])).split('\n')[0],checked_at:new Date().toISOString()};
}
function serve(root) {
  const types={'.html':'text/html; charset=utf-8','.js':'text/javascript','.css':'text/css','.json':'application/json','.svg':'image/svg+xml','.ttf':'font/ttf','.woff2':'font/woff2','.png':'image/png','.mp3':'audio/mpeg','.wav':'audio/wav'};
  const server=http.createServer((req,res)=>{
    try {const rel=decodeURIComponent(new URL(req.url,'http://localhost').pathname).slice(1);const file=inside(root,rel);
      if (!fs.statSync(file).isFile()) throw Error('not file');res.setHeader('Content-Type',types[path.extname(file)]||'application/octet-stream');fs.createReadStream(file).pipe(res);
    } catch {res.statusCode=404;res.end('Not found');}
  });
  return new Promise(resolve=>server.listen(0,'127.0.0.1',()=>resolve({server,origin:`http://127.0.0.1:${server.address().port}`})));
}
export async function render(configPath, outputDir) {
  const started=Date.now(),{root,c,cues}=loadProject(configPath);
  if (fs.existsSync(outputDir)) throw Error('输出目录已存在，请使用新目录，防止覆盖旧版本');
  const env=await doctor();
  const audioInfo=await probe(inside(root,c.audio)),audioStream=audioInfo.streams.find(s=>s.codec_type==='audio');
  const audioSeconds=Number(audioInfo.format.duration);
  if (!audioStream || !Number.isFinite(audioSeconds) || c.duration+0.08<audioSeconds || c.duration-audioSeconds>2) throw Error('音频与成片时长不符；不能截断口播或用长尾凑时长');
  fs.mkdirSync(outputDir,{recursive:true});save(path.join(outputDir,'environment.json'),env);
  const {server,origin}=await serve(root);let browser,encoder,closed,log;
  const errors=[];const out=path.join(outputDir,'video.mp4'),part=path.join(outputDir,'video.partial.mp4');
  try {
    const {chromium}=await import('playwright');browser=await chromium.launch({headless:true,timeout:60000});
    const page=await browser.newPage({viewport:{width:c.width,height:c.height},deviceScaleFactor:1});
    page.on('pageerror',e=>errors.push(e.message));
    page.on('response',r=>{if(r.status()>=400)errors.push(`资源读取失败 ${r.status()} ${new URL(r.url()).pathname}`);});
    await page.route('**/*',route=>{const u=route.request().url();if(u.startsWith(origin+'/')||u.startsWith('data:')||u.startsWith('blob:'))return route.continue();errors.push('禁止外部资源：'+u);return route.abort();});
    await page.goto(origin+'/'+c.html.split('/').map(encodeURIComponent).join('/'),{waitUntil:'load'});
    await page.evaluate(async fonts=>{
      document.body.classList.add('render');
      await document.fonts.ready;await Promise.all([...document.images].map(i=>i.decode()));
      for(const f of fonts){const loaded=await document.fonts.load(`24px "${f.family}"`,'微课程');if(!loaded.length)throw Error('随包字体未加载：'+f.family);}
      if(typeof window.__hf?.seek!=='function')throw Error('HTML必须提供window.__hf.seek(seconds)');
    },c.fonts);
    const seek=async t=>{await page.evaluate(async t=>{await window.__hf.seek(t);await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));},t);if(errors.length)throw Error(errors.join('\n'));};
    for(const t of [0,c.duration/2,Math.max(0,c.duration-1/c.fps)]) {await seek(t);await page.screenshot({path:path.join(outputDir,`preview-${t.toFixed(2)}.png`)});}
    log=fs.createWriteStream(path.join(outputDir,'ffmpeg.log'));
    encoder=spawn(binaries().ffmpeg,['-hide_banner','-y','-f','image2pipe','-vcodec','mjpeg','-framerate',String(c.fps),'-i','pipe:0','-i',inside(root,c.audio),'-map','0:v:0','-map','1:a:0','-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-r',String(c.fps),'-c:a','aac','-b:a','160k','-ar','48000','-ac','2','-t',String(c.duration),'-movflags','+faststart',part],{windowsHide:true,stdio:['pipe','ignore','pipe']});
    let pipeError;encoder.stdin.on('error',e=>{pipeError=e;});encoder.stderr.pipe(log);
    closed=new Promise(resolve=>{encoder.on('error',e=>{pipeError=e;resolve(-1);});encoder.on('close',resolve);});
    const frames=Math.ceil(c.duration*c.fps);
    for(let i=0;i<frames;i++) {
      if(pipeError)throw pipeError;await seek(i/c.fps);const data=await page.screenshot({type:'jpeg',quality:94});
      await new Promise((resolve,reject)=>encoder.stdin.write(data,e=>e?reject(e):resolve()));
      if(i%c.fps===0 && i%(c.fps*10)===0)console.log(`渲染 ${i}/${frames}`);
    }
    encoder.stdin.end();if(await closed!==0)throw Error('编码失败，查看ffmpeg.log');encoder=null;
    const media=await probe(part),v=media.streams.find(s=>s.codec_type==='video'),a=media.streams.find(s=>s.codec_type==='audio');
    const duration=Number(media.format.duration);
    const rate=v?.r_frame_rate?.split('/').map(Number);
    if(!v||!a||v.codec_name!=='h264'||a.codec_name!=='aac'||v.pix_fmt!=='yuv420p'||v.width!==c.width||v.height!==c.height||Math.abs(duration-c.duration)>0.15||!rate||Math.abs(rate[0]/rate[1]-c.fps)>0.01||Number(a.sample_rate)!==48000||a.channels!==2)throw Error('成片媒体参数检查失败');
    await run(binaries().ffmpeg,['-v','error','-i',part,'-f','null','-'],Math.max(60000,c.duration*2000));
    const diagnostics=await run(binaries().ffmpeg,['-hide_banner','-i',part,'-af','volumedetect','-vf','blackdetect=d=0.4:pix_th=0.08','-f','null','-'],Math.max(60000,c.duration*2000));
    fs.writeFileSync(path.join(outputDir,'media-check.log'),diagnostics);
    const volume=diagnostics.match(/max_volume: ([\w.+-]+) dB/),black=diagnostics.match(/black_start:[^\r\n]+/g)||[];
    if(!volume || volume[1]==='-inf')throw Error('音轨无有效音量');
    if(black.length)throw Error('检测到持续黑帧，请检查media-check.log');
    for(const [index,t] of [0,c.duration/2,Math.max(0,c.duration-0.1)].entries())await run(binaries().ffmpeg,['-v','error','-ss',String(t),'-i',part,'-frames:v','1',path.join(outputDir,`encoded-${index}.png`)]);
    fs.renameSync(part,out);fs.copyFileSync(inside(root,c.srt),path.join(outputDir,'subtitles.srt'));
    const report={success:true,technical_only:c.content_status==='technical_test',elapsed_seconds:(Date.now()-started)/1000,frames,duration,width:v.width,height:v.height,fps:v.r_frame_rate,video_codec:v.codec_name,pixel_format:v.pix_fmt,audio_codec:a.codec_name,sample_rate:a.sample_rate,channels:a.channels,cues,audio_sha256:sha(inside(root,c.audio)),video_sha256:sha(out),decode_ok:true,black_intervals:black,max_volume_db:volume[1],manual_listening_done:false,visual_review:'pending',errors};
    save(path.join(outputDir,'report.json'),report);return report;
  } catch(e){save(path.join(outputDir,'failure.json'),{success:false,error:e.message,errors});throw e;}
  finally {if(encoder){encoder.kill();await closed;}if(browser)await browser.close();server.close();if(log)log.end();}
}
