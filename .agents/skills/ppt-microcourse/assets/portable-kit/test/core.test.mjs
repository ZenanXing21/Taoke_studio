import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {inside,subtitles,loadProject,render} from '../lib/core.mjs';
const fixture=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../examples/smoke');
test('拒绝越界、Windows绝对路径及不便迁移的分隔符',()=>{
  for(const p of ['../secret','C:/Users/person/audio.mp3','/tmp/audio','assets\\a.png'])assert.throws(()=>inside(fixture,p));
  assert.equal(inside(fixture,'fonts/NotoSansSC.ttf'),path.join(fixture,'fonts/NotoSansSC.ttf'));
});
test('拒绝字幕重叠、空正文和超过成片',()=>{
  assert.equal(subtitles('1\n00:00:00,000 --> 00:00:01,000\n好\n',3),1);
  for(const s of ['1\n00:00:00,000 --> 00:00:04,000\n好','1\n00:00:00,000 --> 00:00:01,000\n','1\n00:00:00,000 --> 00:00:02,000\n好\n\n2\n00:00:01,000 --> 00:00:02,000\n好'])assert.throws(()=>subtitles(s,3));
});
test('拒绝错配音频和缺失资产，保护旧成片',async()=>{
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'microcourse-test-'));
  try{fs.cpSync(fixture,root,{recursive:true});const p=path.join(root,'project.json'),c=JSON.parse(fs.readFileSync(p));
    loadProject(p);await assert.rejects(render(p,root),/输出目录已存在/);
    fs.writeFileSync(path.join(root,c.audio),'different audio');assert.throws(()=>loadProject(p),/音频指纹不符/);
    fs.unlinkSync(path.join(root,c.srt));assert.throws(()=>loadProject(p));
  }finally{fs.rmSync(root,{recursive:true,force:true});}
});
