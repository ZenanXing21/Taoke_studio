import {studioFetch,studioPath} from './web-paths.js';

export function videoEditorURL(id, mode, copilot = false) {
  const params = new URLSearchParams({project:id});
  if(mode)params.set('imported',mode);
  if(copilot)params.set('copilot','1');
  return studioPath('/editor?' + params);
}

export async function recreateVideo(asset, folder, subtitle, target = window) {
  const response = await studioFetch(studioPath('/api/video-recreate'), {method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({asset,folder,subtitle})});
  const data = await response.json();
  if (!response.ok) throw Error(data.error || '视频复刻失败');
  target.location.assign(videoEditorURL(data.id,data.mode));
}
