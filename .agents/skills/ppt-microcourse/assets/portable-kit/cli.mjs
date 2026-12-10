import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {doctor,render,loadProject,sha,save} from './lib/core.mjs';
const home=path.dirname(fileURLToPath(import.meta.url));
const [command,...args]=process.argv.slice(2);
async function main(){
  if(command==='doctor'){console.log(JSON.stringify(await doctor(),null,2));return;}
  if(command==='render'){
    if(args.length!==2)throw Error('用法：node cli.mjs render 项目/project.json 新输出目录');
    console.log(JSON.stringify(await render(path.resolve(args[0]),path.resolve(args[1])),null,2));return;
  }
  if(command==='smoke'){
    const output=path.resolve(args[0]||path.join(home,'output','smoke-'+new Date().toISOString().replace(/[:.]/g,'-')));
    console.log(JSON.stringify(await render(path.join(home,'examples/smoke/project.json'),output),null,2));return;
  }
  if(command==='pack'){
    if(args.length!==2)throw Error('用法：node cli.mjs pack 项目/project.json 新文件.zip');
    const config=path.resolve(args[0]),{root}=loadProject(config),dest=path.resolve(args[1]);
    const sub=path.relative(root,dest);
    if(sub!== '..' && !sub.startsWith('..'+path.sep) && !path.isAbsolute(sub))throw Error('ZIP须放在项目目录外');
    if(fs.existsSync(dest))throw Error('目标ZIP已存在');
    const files={},manifest=[];let total=0;
    const walk=(dir)=>{for(const ent of fs.readdirSync(dir,{withFileTypes:true})){
      const p=path.join(dir,ent.name),rel=path.relative(root,p).split(path.sep).join('/');
      if(ent.isSymbolicLink())throw Error('请把符号链接替换为实际文件：'+rel);
      if(ent.name==='node_modules'||ent.name==='.git'||ent.name==='.DS_Store')continue;
      if(ent.isDirectory())walk(p);else{const data=fs.readFileSync(p);total+=data.length;if(total>512*1024*1024)throw Error('项目超过512MB，请用系统ZIP工具打包并保留清单');files[rel]=data;manifest.push({file:rel,bytes:data.length,sha256:sha(p)});}
    }};walk(root);
    files['PACKAGE-MANIFEST.json']=Buffer.from(JSON.stringify({project:path.relative(root,config).split(path.sep).join('/'),files:manifest},null,2));
    const {zipSync,unzipSync}=await import('fflate');const zip=zipSync(files,{level:6});
    const check=unzipSync(zip);for(const rel of Object.keys(files))if(!Buffer.from(check[rel]).equals(files[rel]))throw Error('ZIP内容校验失败：'+rel);
    fs.mkdirSync(path.dirname(dest),{recursive:true});fs.writeFileSync(dest,zip);console.log(`已打包并逐文件校验：${dest}`);return;
  }
  console.log('微课程工具包：doctor 检查环境；smoke [新输出目录] 验证短片；render <project.json> <新输出目录>；pack <project.json> <新ZIP>');
}
main().catch(e=>{console.error('\n未通过：'+e.message+'\n先运行 npm run doctor。浏览器缺失时运行 npm run browsers；不要原样反复重试。');process.exitCode=1;});
