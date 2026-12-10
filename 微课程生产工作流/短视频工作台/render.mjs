import fs from 'node:fs';
import path from 'node:path';
import {once} from 'node:events';
import {spawn} from 'node:child_process';
import {chromium} from '../../.agents/skills/ppt-microcourse/assets/portable-kit/node_modules/playwright/index.mjs';
import {inside,run,sha} from '../../.agents/skills/ppt-microcourse/assets/portable-kit/lib/core.mjs';
import {duration} from './scene.js';

const folder = path.resolve(process.argv[2]);
const output = path.resolve(process.argv[3] ?? folder);
const {project, assets, workflow_release, asset_sha256} = JSON.parse(fs.readFileSync(path.join(folder, 'snapshot.json'), 'utf8'));
const fps = 30;
const seconds = duration(project);
const frames = Math.ceil(seconds * fps - 1e-7);
const dims = project.ratio === '9:16' ? {width: 1080, height: 1920} : {width: 1920, height: 1080};
const ffmpeg = process.env.MICROCOURSE_FFMPEG || 'ffmpeg';
const ffprobe = process.env.MICROCOURSE_FFPROBE || 'ffprobe';
const video = path.join(output, 'video.mp4');
const partial = path.join(output, 'video.partial.mp4');
const types = {'.js':'text/javascript','.css':'text/css','.html':'text/html; charset=utf-8','.json':'application/json',
  '.ttf':'font/ttf','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.svg':'image/svg+xml',
  '.mp4':'video/mp4','.webm':'video/webm'};
const allowed = new Set(['scene.js','scene.css','render.html','snapshot.json','font.ttf',...Object.values(assets)]);

function isAnimatedImage(relative) {
  const extension = path.extname(relative);
  if (extension === '.svg') return true;
  if (extension === '.png') return fs.readFileSync(inside(folder,relative)).includes('acTL');
  if (extension === '.webp') {
    const file = fs.openSync(inside(folder,relative),'r');
    try {
      const header = Buffer.alloc(21);
      fs.readSync(file,header,0,header.length,0);
      return header.toString('ascii',12,16) === 'VP8X' && Boolean(header[20] & 0x02);
    } finally {
      fs.closeSync(file);
    }
  }
  return false;
}

const allowReuse = !Object.values(assets).some(isAnimatedImage);
const audioInput = project.audio.flatMap(clip => ['-i', path.relative(folder,inside(folder,assets[clip.asset]))]);
const limitedThreads = Number(process.env.STUDIO_RENDER_THREADS);
const compactEncode = Number.isInteger(limitedThreads) && limitedThreads > 0;
const audioSampleRate = 48000;
const limiterAttackMs = 5;
// The lookahead buffer emits one sample as it fills. Pad and trim the remaining delay on every FFmpeg version.
const limiterDelay = audioSampleRate * limiterAttackMs / 1000 - 1;
const mix = project.audio.map((clip, i) =>
  '[' + (i + 1) + ':a]atrim=start=' + clip.offset + ':duration=' + (clip.end - clip.start).toFixed(3) +
  ',asetpts=PTS-STARTPTS,volume=' + (clip.muted ? 0 : clip.volume) + ',aresample=' + audioSampleRate +
  ',aformat=channel_layouts=stereo,adelay=' +
  Math.round(clip.start * 1000) + ':all=1[a' + i + ']').join(';');
const audioGraph = mix + ';' + project.audio.map((_, i) => '[a' + i + ']').join('') +
  'amix=inputs=' + project.audio.length + ':normalize=0,apad=pad_len=' + limiterDelay +
  ',alimiter=limit=0.95:level=false:attack=' + limiterAttackMs + ',atrim=start_sample=' + limiterDelay +
  ',asetpts=PTS-STARTPTS,apad=whole_len=' + Math.round(frames * audioSampleRate / fps) + '[aout]';

function timestamp(seconds) {
  const ms = Math.round(seconds * 1000);
  return new Date(ms).toISOString().slice(11,23).replace('.',',');
}

const origin = 'https://studio-render.invalid';
let browser, encoder, finished, log;
try {
  const candidates = [
    process.env.STUDIO_CHROMIUM,
    chromium.executablePath(),
    path.join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
    path.join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe')
  ];
  const executablePath = candidates.find(file => file && fs.existsSync(file));
  if (!executablePath) throw new Error('找不到 Chromium。请安装 Playwright Chromium，或设置 STUDIO_CHROMIUM。');
  browser = await chromium.launch({headless:true, executablePath});
  const page = await browser.newPage({viewport:dims,deviceScaleFactor:1});
  const errors = [];
  page.on('pageerror',error => errors.push(error.message));
  page.on('response',response => {if(response.status()>=400) errors.push('资源读取失败 ' + response.url());});
  await page.route('**/*',async route => {
    const url = new URL(route.request().url());
    const name = decodeURIComponent(url.pathname).slice(1);
    if (url.origin !== origin || !allowed.has(name)) return route.abort();
    const file = inside(folder,name);
    await route.fulfill({path:file,contentType:types[path.extname(file)] || 'application/octet-stream'});
  });
  await page.goto(origin + '/render.html');
  await page.waitForFunction(() => window.renderReady, undefined, {timeout:45000});
  log = fs.createWriteStream(path.join(output,'ffmpeg.log'));
  const inputThreads = compactEncode ? ['-filter_threads','1','-filter_complex_threads','1','-threads',String(limitedThreads)] : [];
  const outputThreads = compactEncode ? ['-threads:v',String(limitedThreads),'-tune','zerolatency'] : [];
  let audioFilter=[];
  if (project.audio.length) {
    const graphFile=path.join(output,'mix.filter');
    fs.writeFileSync(graphFile,audioGraph);
    audioFilter=['-filter_complex_script',graphFile,'-map','[aout]','-c:a','aac','-b:a','192k'];
  }
  encoder = spawn(ffmpeg,['-hide_banner','-y',...inputThreads,'-f','image2pipe','-vcodec','mjpeg','-framerate',String(fps),'-i','pipe:0',
    ...audioInput,'-map','0:v:0',...audioFilter,'-t',String(frames/fps),'-vf','scale=in_range=pc:out_range=tv,format=yuv420p',
    '-color_range','tv','-c:v','libx264','-pix_fmt','yuv420p','-preset','fast',...outputThreads,
    '-crf','19','-movflags','+faststart',partial],{cwd:folder,windowsHide:true,stdio:['pipe','ignore','pipe']});
  let inputError;
  encoder.stdin.on('error',error => {inputError = error;});
  encoder.stderr.pipe(log);
  finished = new Promise(resolve => {
    encoder.once('close',resolve);
    encoder.once('error',error => {inputError = error; resolve(-1);});
  });
  const thumbnails = new Set([0, Math.floor(frames / 2), frames - 1]);
  let buffer, captured = 0;
  for (let i=0; i<frames; i++) {
    if (inputError) throw inputError;
    if (errors.length) throw new Error(errors.join('\n'));
    const changed = await page.evaluate(({time,allowReuse}) => window.__hf.seek(time,allowReuse),{time:i/fps,allowReuse});
    if (!buffer || changed !== false) {
      buffer = await page.screenshot({type:'jpeg',quality:94});
      captured++;
    }
    if (thumbnails.has(i)) fs.writeFileSync(path.join(output,'frame-' + i + '.jpg'), buffer);
    if (!encoder.stdin.write(buffer)) {
      try { await once(encoder.stdin,'drain'); }
      catch (error) { throw new Error('FFmpeg 提前关闭了画面输入，请查看编码日志', {cause:error}); }
    }
    if (i % 15 === 0) console.log('PROGRESS ' + i + ' ' + frames);
  }
  encoder.stdin.end();
  await browser.close();
  browser = null;
  if (await finished !== 0) throw new Error('FFmpeg 编码失败，查看 ffmpeg.log');
  encoder = null;
  const info = JSON.parse(await run(ffprobe,['-v','error','-show_streams','-show_format','-of','json',partial]));
  const picture = info.streams.find(s => s.codec_type === 'video');
  const sound = info.streams.find(s => s.codec_type === 'audio');
  if (picture?.codec_name !== 'h264' || picture.pix_fmt !== 'yuv420p' || picture.width !== dims.width ||
      picture.height !== dims.height || picture.r_frame_rate !== fps + '/1' ||
      (project.audio.length ? sound?.codec_name !== 'aac' : Boolean(sound)) ||
      Math.abs(Number(info.format.duration) - frames/fps) > .09) {
    throw new Error('输出媒体参数检查失败：' + JSON.stringify({
      width:picture?.width,height:picture?.height,pixelFormat:picture?.pix_fmt,fps:picture?.r_frame_rate,
      videoCodec:picture?.codec_name,audioCodec:sound?.codec_name,duration:info.format.duration
    }));
  }
  await run(ffmpeg,['-v','error','-xerror','-i',partial,'-f','null','-'],180000);
  if (project.captions.length) {
    const srt = project.captions.map((cue,i) => (i + 1) + '\n' + timestamp(cue.start) + ' --> ' +
      timestamp(cue.end) + '\n' + cue.text).join('\n\n');
    fs.writeFileSync(path.join(output,'subtitles.srt'),srt + '\n');
  }
  fs.renameSync(partial,video);
  fs.writeFileSync(path.join(output,'report.json'),JSON.stringify({workflow_release, review:'draft', decode_ok:true, frames, fps,
    captured_frames:captured,
    ...dims, duration:Number(info.format.duration), audio_codec:sound?.codec_name || null, captions:project.captions.length,
    asset_sha256, video_sha256:sha(video)},null,2));
  console.log('PROGRESS ' + frames + ' ' + frames);
} finally {
  if (encoder) {encoder.kill();await finished;}
  if (browser) await browser.close();
  if (log) log.end();
}
