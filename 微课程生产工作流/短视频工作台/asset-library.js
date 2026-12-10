import {studioFetch,studioPath} from './web-paths.js';

export const assetKinds = ['图片','视频','音频','字幕','文档','动效'];

export function chooseAssetDirectory(){
  const input=document.createElement('input');
  if(!('webkitdirectory' in input))throw Error('此浏览器暂不支持选择文件夹，可使用上传素材。');
  input.type='file';
  input.multiple=true;
  input.webkitdirectory=true;
  input.hidden=true;
  document.body.append(input);
  return new Promise((resolve,reject)=>{
    input.addEventListener('cancel',()=>{input.remove();resolve(null);},{once:true});
    input.addEventListener('change',()=>{
      const selected=[...input.files];
      input.remove();
      const files=selected.filter(file=>/\.(png|jpe?g|webp|mp4|webm|mp3|wav|m4a|aac|ogg|txt|md|markdown|json|docx|pptx|pdf|srt)$/i.test(file.name));
      if(!files.length){reject(Error('文件夹里没有支持的素材文件。'));return;}
      resolve({files,skipped:selected.length-files.length});
    },{once:true});
    input.click();
  });
}

export async function uploadAsset(file,folder){
  const query=new URLSearchParams({folder,name:file.name});
  if(file.webkitRelativePath)query.set('relative_path',file.webkitRelativePath);
  const response=await studioFetch(studioPath('/api/upload?'+query),{method:'POST',body:file});
  const item=await response.json();
  if(!response.ok)throw Error(item.error);
  return item;
}

export function assetFolders(assets){
  const paths=new Set();
  for(const asset of assets){
    for(const path of asset.directories||[]){
      const parts=path.split('/');
      for(let depth=1;depth<=parts.length;depth++)paths.add(parts.slice(0,depth).join('/'));
    }
  }
  return [...paths].sort((a,b)=>a.localeCompare(b,'zh-CN'));
}

export function assetInFolder(item,folder){
  return !folder||(item.directories||[]).some(path=>path===folder||path.startsWith(folder+'/'));
}
