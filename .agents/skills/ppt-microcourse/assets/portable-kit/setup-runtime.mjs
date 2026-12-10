import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import {spawnSync} from 'node:child_process';
const require=createRequire(import.meta.url);
try {
  if(process.platform!=='win32')for(const name of ['@ffmpeg-installer/ffmpeg','@ffprobe-installer/ffprobe']) {
    const file=require(name).path;fs.chmodSync(file,fs.statSync(file).mode|0o100);
  }
  if(!process.argv.includes('--permissions-only')){
    const cli=path.join(path.dirname(require.resolve('playwright/package.json')),'cli.js');
    const result=spawnSync(process.execPath,[cli,'install','chromium'],{stdio:'inherit',windowsHide:true});
    if(result.error)throw result.error;if(result.status!==0)process.exitCode=result.status||1;
  }
}catch(e){console.error('初始化失败：'+e.message);process.exitCode=1;}
