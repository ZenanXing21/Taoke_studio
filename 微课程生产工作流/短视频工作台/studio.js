import {clamp,duration,shotAt,shotStart,shotWindows,position,paint,makeStage,overrideAt,layerText,paintShape,pathShapes} from './scene.js';
import {rangeController} from './range.js';
import {chatScopeKey,newId as id,setStudioAccount,signOutStudio,studioFetch,studioPath} from './web-paths.js';
import {editableTemplateLayers,mountTemplateBuilder,setTemplateText,templateFieldValue,
  templateLibraryChanged,templateThumbnail,watchTemplateLibrary} from './template-builder.js';
import {showVideoHistory} from './collaboration-ui.js';
import {assetFolders,assetInFolder,chooseAssetDirectory,uploadAsset} from './asset-library.js';

const $ = id => document.getElementById(id);
const copy = value => structuredClone(value);
const round = n => +n.toFixed(3);
const timelineLimits = project => project.episode ? {seconds:3600,shots:360,audio:720} : {seconds:300,shots:30,audio:12};
const timeLabel = t => {
  const cs = Math.round(t * 100);
  return String(Math.floor(cs / 6000)).padStart(2,'0') + ':' + ((cs % 6000) / 100).toFixed(2).padStart(5,'0');
};
const frameTime = seconds => round(Math.round(seconds*30)/30);
const frameLabel = seconds => {
  const count=Math.max(0,Math.round(seconds*30));
  return [Math.floor(count/108000),Math.floor(count/1800)%60,Math.floor(count/30)%60,count%30]
    .map(value=>String(value).padStart(2,'0')).join(':');
};
function parseTimecode(value){
  const text=value.trim();
  if(/^\d+(\.\d+)?$/.test(text))return frameTime(Number(text));
  const parts=text.split(':');
  if(parts.length!==4||parts.some(part=>!/^\d+$/.test(part)))throw Error('请输入秒数，或使用时:分:秒:帧');
  const [hours,minutes,seconds,frame]=parts.map(Number);
  if(minutes>=60||seconds>=60||frame>=30)throw Error('分和秒须小于 60，帧须小于 30');
  return frameTime(hours*3600+minutes*60+seconds+frame/30);
}
const byId = (items, key) => items.find(item => item.id === key);
let project, projectId, projects = [], assets = [], templates = [], providers = {};
let folder = 'taoke';
let fingerprint;
let teamSpace=null, studioUser=null, activeEditor=null, lastInteraction=Date.now();
const canEditTimeline=()=>!teamSpace?.id||(teamSpace.can_edit&&activeEditor?.id===studioUser?.id);
const collapsed = new Set();
let stage, time = 0, selected = '', activeAudio = '', playing = false, startedAt = 0, startTime = 0, animation = 0;
let panel = 'media', mediaKind = '全部', refs = [], draft, undo = [], redo = [], dirty = false, revision = 0, saving;
let shownShot = '', noticeTimer, scrollOffset = 0;
let wanTimer, wanSequence = 0, wanRequest;
let canvasText;
let timelineSelection;
let timelineDragging = false, snapEnabled = true;
let timelineFollow = true;
let copilotReady = false;
let copilotPreview = null;
const sounds = new Map();
const rowWidth = 132;
const shapes = [
  ['rect','矩形',450,180],['pill','胶囊形',420,112],['ellipse','圆形',172,172],
  ['triangle','三角形',180,156],['diamond','菱形',166,166],['hexagon','六边形',210,165],
  ['arrow','箭头',280,75],['line','线段',420,35],['ring','圆环',178,178],
  ['arc','弧形箭头',225,225],['check','对勾',152,120],
];
const motionOptions = [
  ['none','无'],['fade','淡入'],['rise','上移淡入'],['slide','滑入'],['reveal','擦入'],
  ['zoom','缩放聚焦'],['pop','弹性入场'],['flip','翻牌展开'],
];

function node(tag, text, className) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (className) el.className = className;
  return el;
}
function action(text, handler, className = 'small') {
  const button = node('button', text, className);
  button.type = 'button';
  button.onclick = () => Promise.resolve().then(handler).catch(showActionError);
  return button;
}
function notify(text) {
  $('notice').textContent = text;
  $('notice').hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, 6500);
}
function showActionError(error) {
  if (!error?.saveFeedback) notify(error.message);
}
async function api(path, value) {
  const response = await studioFetch(studioPath('/api/' + path), value === undefined ? undefined : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)
  });
  const data = await response.json().catch(error => { if (response.ok) throw error; return null; });
  if (!response.ok) {
    const error = new Error(data?.error || ('请求失败 ' + response.status));
    error.status = response.status;
    throw error;
  }
  return data;
}
function edit(mutator, automatic = false) {
  if(!canEditTimeline()){notify(activeEditor?activeEditor.name+' 正在编辑，可先预览':'请先点「开始编辑」');return;}
  copilotPreview = null;
  const before = copy(project);
  mutator();
  const updated = remember(before,automatic);
  render();
  if (updated && automatic) save({automatic:true}).catch(() => {});
}
function remember(before, automatic = false) {
  if(!canEditTimeline()){project=before;notify('当前为预览模式');return false;}
  if (JSON.stringify(before) === JSON.stringify(project)) return false;
  undo.push({project:before,automatic});
  if (undo.length > 50) undo.shift();
  redo.length = 0;
  changed();
  return true;
}
function changed() {
  dirty = true;
  revision++;
  $('status').textContent = '有未保存修改';
  range.invalidate();
}
function saveStatus(label, message = '') {
  $('status').textContent = label;
  $('save-error').textContent = message;
  $('save-error').hidden = !message;
}
async function writeSave(payload) {
  try {
    return await api('save',payload);
  } catch (error) {
    if (!(error instanceof TypeError || error.status >= 500)) throw error;
    saveStatus('正在重试保存');
    await new Promise(resolve=>setTimeout(resolve,400));
    return api('save',payload);
  }
}
async function flushSave(automatic) {
  const label=automatic?'自动保存':'保存';
  try {
    while (dirty) {
      const version = revision;
      saveStatus('正在'+label);
      const result = await writeSave({id:projectId,project:copy(project),fingerprint});
      fingerprint = result.fingerprint;
      if (version === revision) dirty = false;
    }
    const listItem = byId(projects, projectId);
    if (listItem) listItem.name = project.name;
    drawProjects();
    saveStatus('已'+label);
  } catch (error) {
    saveStatus(label+'失败',label+'失败。'+error.message);
    error.saveFeedback=true;
    throw error;
  }
}
function save({automatic = false} = {}) {
  if (!automatic) finishCanvasText();
  if (!saving && dirty) saving=flushSave(automatic).finally(()=>{saving=undefined;});
  return saving || Promise.resolve();
}
function history(from, to) {
  if(!canEditTimeline())return;
  if (!from.length) return;
  pause();
  const previousScope=timingScope();
  timelineSelection = undefined;activeAudio='';
  const previous = from.pop();
  to.push({project,automatic:previous.automatic});
  project = previous.project;
  if(previousScope?.clip?.id)restoreTimingSelection(previousScope);
  changed();
  time = clamp(time,0,duration(project));
  render();
  publishTimelineSelection();
  if (previous.automatic) save({automatic:true}).catch(() => {});
}
function reset(data) {
  pause();
  if (projectId !== data.id) {
    setCopilot(false);
    copilotReady = false;
    $('copilot-frame').removeAttribute('src');
    delete $('copilot-frame').dataset.video;
  }
  for (const audio of sounds.values()) {audio.removeAttribute('src');audio.load();}
  sounds.clear();
  project = data.project; projectId = data.id; projects = data.projects;
  folder = data.folder || folder;
  fingerprint = data.fingerprint;
  $('back-chat').href = studioPath('/?video=' + encodeURIComponent(projectId));
  time = 0;undo = [];redo = [];dirty = false;
  clearSelection();
  scrollOffset = 0;
  refs = []; draft = undefined;
  $('prompt').value = '';
  drawReferences(); drawDraft();
  saveStatus('已保存');
  collapsed.clear();
  range.reset();
  drawProjects();
  render();
  clearTimeout(wanTimer);
  wanSequence++;
  wanRequest = undefined;
  $('wan-job').replaceChildren();
  $('wan-controls').hidden = !providers.wan_video;
  if (providers.wan_video) {
    $('wan-generate').disabled = true;
    watchWan(wanSequence);
  }
}
function drawProjects() {
  $('projects').replaceChildren(...projects.map(item => new Option(item.name,item.id,item.id === projectId,item.id === projectId)));
}
async function load(key) {
  const state = await api('state' + (key ? '?project=' + encodeURIComponent(key) : ''));
  setStudioAccount(state.account);
  teamSpace=state.space;studioUser=state.account;activeEditor=state.editor;
  if(teamSpace?.id&&teamSpace.can_edit&&!activeEditor){
    try{activeEditor=(await api('edit-control',{id:state.id})).editor;}
    catch{activeEditor=(await api('edit-control?id='+state.id)).editor;}
  }
  $('studio-signout').hidden = !state.account;
  assets = state.assets; templates = state.templates; providers = state.providers;
  $('provider').replaceChildren(new Option('自动','auto'),new Option('本地规则草稿','local'));
  for (const [provider,label] of [['bailian','阿里百炼 · 千问'],['deepseek','DeepSeek'],['ark','火山方舟']]) {
    const option = new Option(label + (providers[provider] ? '' : ' · 未配置'),provider);
    option.disabled = !providers[provider];
    $('provider').append(option);
  }
  $('tts').disabled = !providers.tts;
  $('tts').title = providers.tts ? '' : '请先设置语音服务环境变量';
  reset(state);drawMedia();drawTemplates();drawEditControls();
}
function drawEditControls(){
  const control=$('edit-control'), inTeam=!!teamSpace?.id;
  control.hidden=!inTeam;
  if(!inTeam){$('save').disabled=false;$('export').disabled=false;$('new-project').disabled=false;return;}
  const mine=activeEditor?.id===studioUser?.id;
  control.textContent=mine?'交接编辑':activeEditor?activeEditor.name+' 正在编辑':teamSpace.can_edit?'开始编辑':'审阅模式';
  control.disabled=!teamSpace.can_edit;
  control.title=activeEditor?activeEditor.name+' 正在编辑这份视频':'目前可以开始编辑';
  $('save').disabled=!canEditTimeline();$('export').disabled=!teamSpace.can_edit;$('new-project').disabled=!teamSpace.can_edit;
  if(!canEditTimeline()&&!dirty)$('status').textContent='只看与审阅';
}
async function editControl(){
  if(!teamSpace?.can_edit||!projectId)return;
  if(!activeEditor){
    await load(projectId);return;
  }
  if(activeEditor.id!==studioUser?.id&&teamSpace.role!=='admin'){
    notify('请等 '+activeEditor.name+' 交接后再编辑');return;
  }
  await save();
  const {members}=await api('team-members?'+new URLSearchParams({team:teamSpace.id}));
  const picker=node('select');
  picker.append(new Option('结束编辑，让同事接手',''));
  for(const member of members)if(member.role!=='reviewer'&&member.id!==activeEditor.id)picker.append(new Option(member.name,member.id));
  const values=await inputDialog('把编辑交给同事',[['接手人',picker]],'确认交接');
  if(!values)return;
  const response=await api('edit-control',{id:projectId,target:values[0]||null,release:!values[0]});
  activeEditor=response.editor;drawEditControls();
}
async function refreshEditing(){
  if(!teamSpace?.id||!projectId||document.hidden)return;
  const key=projectId;
  try{
    const owner=await api('edit-control?id='+key);
    if(projectId!==key)return;
    activeEditor=owner.editor;
    if(activeEditor?.id===studioUser?.id&&Date.now()-lastInteraction<90000){
      await api('edit-control',{id:key});
    }
    drawEditControls();
  }catch(error){
    if(key===projectId){activeEditor=null;drawEditControls();}
  }
}
window.addEventListener('pointerdown',()=>{lastInteraction=Date.now();},true);
window.addEventListener('keydown',()=>{lastInteraction=Date.now();},true);
setInterval(refreshEditing,20000);
function showTab(name) {
  panel = name;
  for (const button of document.querySelectorAll('[data-tab]')) {
    button.setAttribute('aria-pressed', String(button.dataset.tab === panel));
    $('tab-' + button.dataset.tab).hidden = button.dataset.tab !== panel;
  }
}
function inputDialog(title, fields, buttonText = '确定', description = '') {
  return new Promise(resolve => {
    const dialog = $('dialog'), body = $('dialog-body');
    $('dialog-title').textContent = title;
    $('dialog-ok').textContent = buttonText;
    body.replaceChildren(...(description?[node('p',description)]:[]),...fields.map(([label,input]) => {
      const field = node('label',undefined,'field');
      field.append(node('span',label),input);
      return field;
    }));
    dialog.returnValue = '';
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok' ? fields.map(([,input]) => input.value) : null), {once:true});
    dialog.showModal();
  });
}
function textInput(value = '') {const el = node('input');el.value = value;return el;}
async function newProject() {
  await save();
  const ratio = node('select');
  ratio.append(new Option('横版 16:9','16:9'),new Option('竖版 9:16','9:16'));
  const values = await inputDialog('新建短视频项目',[['项目名称',textInput('未命名短片')],['画布比例',ratio]],'创建');
  if (values) reset(await api('new',{folder,name:values[0],ratio:values[1]}));
}
function drawMedia() {
  const query = $('search').value.trim().toLowerCase();
  const available = assets.filter(item => item.reusable !== false);
  const directory = $('media-directory');
  const paths = assetFolders(available), selected = directory.value;
  directory.replaceChildren(new Option('全部文件夹',''),...paths.map(path=>new Option(path,path)));
  directory.value = paths.includes(selected)?selected:'';
  directory.hidden = !paths.length;
  const displayed = available.filter(item => (mediaKind === '全部' || item.kind === mediaKind) &&
    assetInFolder(item,directory.value) &&
    [item.title,item.id,item.source,...(item.directories||[])].join(' ').toLowerCase().includes(query));
  $('media-items').replaceChildren(...displayed.map(item => {
    const use = action(undefined, () => useAsset(item), 'asset');
    use.title = item.title + ' · ' + (item.kind === '动效' ? '插入当前镜头' : item.kind === '图片' ? '插入画面' :
      item.kind === '视频' ? '插入时间线' : item.kind === '音频' ? '添加到当前时间' : item.kind === '字幕' ? '导入字幕' : '添加为 @ 引用');
    const thumb = node('span',undefined,'thumb');
    if (item.kind === '图片') {
      const image = node('img');image.alt = '';image.loading = 'lazy';image.src = studioPath(item.url);thumb.append(image);
    } else thumb.textContent = {文档:'文档',视频:'▶',音频:'♫',字幕:'字幕',动效:'MG'}[item.kind];
    use.append(thumb,node('strong',item.title),node('small',item.directories?.join(' · ')||item.source));
    return use;
  }));
  if (!displayed.length) $('media-items').append(node('p','没有匹配素材','muted'));
}
function setAsset(item) {
  assets = [item,...assets.filter(old => old.id !== item.id)];
  drawMedia();
}
async function watchWan(sequence, job) {
  try {
    job ??= await api('wan-video?' + new URLSearchParams({project:projectId,folder}));
    if (sequence !== wanSequence) return;
    const busy = ['queued','submitting','running'].includes(job.status);
    $('wan-generate').disabled = busy || job.status === 'paused';
    const target = $('wan-job');
    target.replaceChildren();
    if (busy) {
      const labels = {queued:'万相任务已排队',submitting:'正在提交万相任务…',running:'万相正在生成…'};
      target.append(node('small',labels[job.status]));
      wanTimer = setTimeout(() => watchWan(sequence),5000);
    } else if (job.status === 'done') {
      setAsset(job.asset);
      const preview = node('video');
      preview.src=studioPath(job.asset.url);preview.controls=true;preview.preload='metadata';
      target.append(preview,action('用作当前镜头主画面',()=>{
        const {shot} = shotAt(project,time);
        if (shot.locked) throw new Error('当前镜头已锁定');
        if (job.asset.seconds + .001 < shot.duration) throw new Error('视频素材短于当前镜头，请生成更长的素材');
        pause();edit(()=>{shot.asset=job.asset.id;shot.offset=0;});
        notify('已应用到当前镜头');
      }));
    } else if (job.error) {
      target.append(node('small',job.error));
      if (job.status === 'paused') target.append(action('继续查询',async()=>{
        const next = await api('wan-video-resume',{project:projectId,folder});
        await watchWan(sequence,next);
      }));
    }
  } catch (error) {
    if (sequence !== wanSequence) return;
    $('wan-job').replaceChildren(node('small',error.message),action('重查任务',()=>watchWan(sequence)));
  }
}
async function generateWan(shot) {
  if ($('wan-generate').disabled) {showTab('media');return;}
  const prompt = node('textarea');
  prompt.maxLength=4000;prompt.value=shot?.name || '';
  const seconds = textInput(String(shot ? clamp(Math.ceil(shot.duration),2,30) : 3));
  seconds.type='number';seconds.min='2';seconds.max='30';seconds.step='1';
  const values = await inputDialog('万相生成镜头 · 480P',[
    ['画面提示词',prompt],['时长（秒）',seconds],['参考图 HTTPS 地址（可留空）',textInput()],
  ],'提交生成');
  if (!values) return;
  showTab('media');
  const sequence = wanSequence;
  const payload = {project:projectId,folder,ratio:project.ratio,prompt:values[0],duration:Number(values[1]),reference:values[2]};
  const signature = JSON.stringify(payload);
  if (wanRequest?.signature !== signature) wanRequest = {signature,id:id()};
  $('wan-generate').disabled = true;
  try {
    const result = await api('wan-video',{...payload,request_id:wanRequest.id});
    if (sequence === wanSequence) wanRequest = undefined;
    await watchWan(sequence,result);
  } catch (error) {
    if (sequence !== wanSequence) return;
    $('wan-generate').disabled = false;
    throw error;
  }
}
async function useAsset(item) {
  if (item.kind === '文档') {addRef(item);return;}
  pause();
  if(item.kind==='动效'){
    await save();
    const original=project, originalRevision=revision, at=time;
    const inserted=await api('motion-place',{folder,asset:item.id,project:projectId,fingerprint,at});
    if(project!==original||revision!==originalRevision)throw Error('工程已更新，请重新插入动效');
    edit(()=>{project=inserted;clearSelection();});
    return;
  }
  if (item.kind === '图片') addLayer('image',item);
  if (item.kind === '视频') {
    const seconds = Math.min(item.seconds,300,timelineLimits(project).seconds-duration(project));
    if (seconds < .1) throw Error('项目已达到时长上限');
    append({ratio:project.ratio,scenes:[{id:id(),asset:item.id,offset:0,name:item.title,bg:'#101b17',duration:seconds,layers:[]}]});
  }
  if (item.kind === '音频') {
    const start = Math.min(round(time), duration(project)-.02);
    const limit=timelineLimits(project).audio;
    if (project.audio.length >= limit) throw new Error(`最多可添加 ${limit} 条音频`);
    const clip = {id:id(),asset:item.id,start,end:round(Math.min(duration(project),start+item.seconds)),offset:0,volume:1};
    edit(() => {project.audio.push(clip);setSelection('audio',clip);});
  }
  if (item.kind === '字幕') {
    if (project.captions_locked) throw Error('校准字幕已锁定，请在制作对话中调整');
    const cues = await api('subtitles',{folder,asset:item.id});
    if (cues.some((cue,index) => cue.end <= cue.start || cue.end > duration(project) || (index && cue.start < cues[index-1].end))) {
      throw new Error('字幕重叠、超出项目时长或时间码无效');
    }
    if (project.captions.length && !(await inputDialog('用新字幕替换当前字幕？',[],'替换'))) return;
    edit(() => {project.captions = cues;});
  }
}
async function upload(files,toFolder=folder,skipped=0) {
  const failures = [];
  let imported=0;
  for (const file of files) {
    try {
      const item=await uploadAsset(file,toFolder);
      if(folder===toFolder)setAsset(item);
      imported++;
    } catch (err) {failures.push(file.name + '：' + err.message);}
  }
  notify([`已导入 ${imported}/${files.length} 项素材`,skipped?`跳过 ${skipped} 个不支持的文件`:'',...failures]
    .filter(Boolean).join(' · '));
}
function drawTemplates() {
  const target = $('templates');
  target.className = 'template-grid';
  if(!templates.length){target.replaceChildren(node('p','暂无模板','muted'));return;}
  target.replaceChildren(...templates.map(item => {
    const card = node('div',undefined,'asset');
    const tools=node('div',undefined,'template-card-actions');
    card.append(templateThumbnail(item,folder,api),node('strong',item.title),action('插入镜头',async () => {
      pause();
      if (project.ratio !== item.ratio) throw new Error('画布比例不同，请新建匹配比例的项目或切换项目画布');
      const source=await templateWithText(item);
      if(source)append(source);
    }),action('套用模板',async () => {
      pause();
      await save();
      location.assign(studioPath('/?'+new URLSearchParams({folder,template:item.id})));
    }),
    action('@ 引用',() => addRef({...item,kind:'模板'})));
    tools.append(action('编辑',()=>editLibraryTemplate(item)),action('删除',()=>deleteLibraryTemplate(item),'small danger'));
    card.append(tools);
    return card;
  }));
}
async function templateWithText(item) {
  const source=await api('template',{folder,id:item.id});
  const fields=editableTemplateLayers(source);
  if(fields.length){
    const originals=fields.map(([layer])=>templateFieldValue(source,layer));
    const values=await inputDialog('填写模板文字',fields.map(([layer],i)=>[layer.name,textInput(originals[i])]),'插入镜头');
    if(!values)return null;
    fields.forEach((layers,i)=>{
      if(values[i]!==originals[i])setTemplateText(layers,values[i]);
    });
  }
  return source;
}
const openTemplateBuilder=mountTemplateBuilder({api,
  async upload(file,sourceFolder){
    const item=await uploadAsset(file,sourceFolder);
    if(sourceFolder===folder)setAsset(item);
    return item;
  },
  onSaved(item,sourceFolder,edited){
    if(sourceFolder===folder){
      updateTemplates(templates.some(record=>record.id===item.id) ?
        templates.map(record=>record.id===item.id?item:record) : [...templates,item]);
    }
    notify(edited?'模板已更新':'已存入模板库');
  }
});
function openMarkdownTemplate(){
  if(project)openTemplateBuilder({folder,ratio:project.ratio,assets});
}
async function saveTemplate(source) {
  const values = await inputDialog('保存到模板库',[['模板名称',textInput(source.name)]],'保存模板');
  if (!values) return;
  const saved = await api('template-save',{folder,name:values[0],project:source});
  templates.push(saved);drawTemplates();templateLibraryChanged(folder);notify('已保存到模板库');
}
async function editLibraryTemplate(item){
  const sourceFolder=folder;
  pause();
  const template=await api('template',{folder:sourceFolder,id:item.id,detail:true});
  if(sourceFolder===folder)openTemplateBuilder({folder,assets,template,ratio:template.ratio});
}
async function deleteLibraryTemplate(item){
  const sourceFolder=folder;
  if(!await inputDialog('从模板库删除「'+item.title+'」？',[],'删除模板'))return;
  await api('template-delete',{folder:sourceFolder,id:item.id,revision:item.revision});
  if(sourceFolder===folder)updateTemplates(templates.filter(record=>record.id!==item.id));
  templateLibraryChanged(sourceFolder);notify('模板已删除');
}
function updateTemplates(items){
  templates=items;
  const current=new Map(items.map(item=>[item.id,item]));
  refs=refs.filter(item=>item.kind!=='模板'||current.has(item.id)).map(item=>({...item,...current.get(item.id)}));
  drawTemplates();drawReferences();
}
watchTemplateLibrary(async sourceFolder=>{
  if(sourceFolder!==folder)return;
  try{
    const data=await api('folder?id='+encodeURIComponent(sourceFolder));
    if(sourceFolder===folder)updateTemplates(data.templates);
  }catch(error){notify(error.message);}
});
function allRefs() {
  return [...assets.filter(item => item.reusable !== false && ['图片','文档'].includes(item.kind)),
    ...templates.map(item => ({...item,kind:'模板'}))];
}
function addRef(item, fragment) {
  if (!refs.some(ref => ref.id === item.id)) {
    if (refs.length >= 8) throw new Error('最多引用 8 项');
    refs.push(item);
  }
  if (fragment) {
    const field = $('prompt'), start = field.selectionStart - fragment.length;
    field.setRangeText('', start, field.selectionStart, 'end');
    field.focus();
  }
  showTab('ai');$('mentions').hidden = true;drawReferences();
}
function drawReferences() {
  $('references').replaceChildren(...refs.map(ref => action('@' + ref.title.slice(0,16) + ' ×', () => {
    refs = refs.filter(other => other.id !== ref.id);drawReferences();
  })));
}
function mentionList() {
  const field = $('prompt');
  const fragment = field.value.slice(0,field.selectionStart).match(/@[^\s@]{0,32}$/)?.[0];
  const target = $('mentions');
  target.hidden = !fragment;
  if (!fragment) return;
  const query = fragment.slice(1).toLowerCase();
  const matches = allRefs().filter(item => (item.title + ' ' + item.id).toLowerCase().includes(query)).slice(0,14);
  target.replaceChildren(...matches.map(item => action(item.kind + '　' + item.title,() => addRef(item,fragment))));
  if (!matches.length) target.append(node('p','没有匹配引用','muted'));
}
async function generate() {
  const button = $('generate');
  button.disabled = true;
  button.textContent = '正在生成…';
  try {
    draft = await api('generate',{folder,prompt:$('prompt').value,provider:$('provider').value,ratio:project.ratio,
      refs:refs.map(item => item.id)});
    drawDraft();
  } finally {button.disabled = false;button.textContent = '✧ 生成草稿';}
}
function drawDraft() {
  const target = $('draft');
  target.hidden = !draft;
  if (!draft) return;
  const preview = makeStage(draft);
  paint(preview,draft,shotStart(draft,draft.scenes[0])+draft.scenes[0].duration/2,key => studioPath('/media/'+key));
  const templateMode = $('generation-mode').value === 'template';
  target.replaceChildren(preview,node('p',draft.name + ' · ' + draft.scenes.length + ' 个镜头'),
    action('插入时间线', () => append(draft), templateMode ? 'small' : 'accent'),
    ...(!templateMode ? [action('创建项目', () => createFromDraft(draft))] : []),
    action('存入模板库', () => saveTemplate(draft), templateMode ? 'accent' : 'small'));
}
async function createFromDraft(source) {
  await save();
  reset(await api('new',{folder,draft:source}));
  notify('已创建项目');
}
function append(source) {
  if (source.ratio !== project.ratio) throw new Error('草稿与项目画布比例不同');
  const limit=timelineLimits(project);
  if (round(duration(project)+duration(source)) > limit.seconds || project.scenes.length + source.scenes.length > limit.shots) {
    throw new Error(`项目最多 ${limit.shots} 个镜头且不超过 ${limit.seconds} 秒`);
  }
  pause();
  const end = duration(project);
  const positioned = project.canvas_duration!=null || source.canvas_duration!=null;
  const chapter=project.episode && project.scenes.at(-1).episode_chapter;
  edit(() => {
    if (positioned) freezeShotPositions();
    project.scenes.push(...[...shotWindows(source)].map(({shot:original,start}) => {
      const shot = copy(original);
      const groups = new Map((shot.groups || []).map(group => [group.id,id()]));
      return {...shot,...(source.background ? {background:copy(source.background)} : {}),id:id(),
        start:positioned ? round(end+start) : undefined,
        episode_chapter:chapter||undefined,
        groups:(shot.groups || []).map(group=>({...group,id:groups.get(group.id),parent:groups.get(group.parent)||''})),
        layers:shot.layers.map(layer => ({...layer,id:id(),group:groups.get(layer.group)}))};
    }));
    if (positioned) project.canvas_duration = round(end+duration(source));
    time = end;clearSelection();
  });
}
function blankLayer(kind, shot, item) {
  return {id:id(),type:kind,name:item?.title || (kind === 'text' ? '文字' : '矩形'),text:kind === 'text' ? '输入文字' : '',
    x:270,y:310,w:kind === 'text' ? 800 : 460,h:kind === 'image' ? 410 : 190,color:kind === 'shape' ? '#c9f471' : '#ecf4e7',
    start:0,end:shot.duration,radius:kind === 'shape' ? 30 : 0,size:86,weight:700,align:'left',motion:'none',keys:[],
    ...(item ? {asset:item.id} : {})};
}
function addLayer(kind,item,appearance={}) {
  pause();
  const {shot,local} = shotAt(project,time);
  if (shot.layers.length >= 60) throw new Error('单个镜头最多 60 个元素');
  const layer = {...blankLayer(kind,shot,item),...appearance};
  if (kind === 'text'||kind === 'shape') layer.start = round(Math.min(shot.duration - .02,local));
  const current = byId(shot.layers,selected);
  if (current?.group && !layerLocked(shot,current)) layer.group = current.group;
  edit(() => {shot.layers.push(layer);setSelection('layer',layer);});
  $('frame').focus({preventScroll:true});
}
function openShapePicker() {
  if(!project)return;
  finishCanvasText();pause();
  const dialog=$('dialog'), ok=$('dialog-ok'), picker=node('div',undefined,'shape-picker');
  const options=shapes.map(([shape,name,w,h])=>{
    const button=action(name,()=>{
      dialog.close();
      const flexible=['ellipse','triangle','diamond','hexagon','ring','arc','check'].includes(shape);
      const width=round(w*(project.ratio==='9:16'&&flexible?256/81:1));
      addLayer('shape',undefined,{name,shape,w:width,h,x:round((1920-width)/2),y:round((1080-h)/2),
        ...(pathShapes.has(shape)?{motion:'trace',motion_ease:'smooth',motion_duration:.55}:{})});
    },'shape-choice');
    const preview=node('span',undefined,'shape-preview');
    preview.setAttribute('aria-hidden','true');
    preview.dataset.shape=shape;
    paintShape(preview,{shape,stroke_width:shape==='line'?18:7},'#c9f471',1,'4px');
    button.prepend(preview);
    return button;
  });
  picker.append(...options);
  $('dialog-title').textContent='插入图形';
  $('dialog-body').replaceChildren(picker);
  ok.hidden=true;
  dialog.addEventListener('close',()=>{ok.hidden=false;},{once:true});
  dialog.showModal();
}
function selectOptions(entries,value) {
  const choices = node('select');
  for (const [key,label] of entries) choices.add(new Option(label,key));
  if (value !== undefined) choices.value = value;
  return choices;
}
function imageFields(placeholder, current) {
  const entries = placeholder ? [['',placeholder]] : [];
  for (const item of assets.filter(entry=>entry.kind==='图片'&&(entry.reusable!==false||entry.id===current))) {
    entries.push([item.id,item.title]);
  }
  const choices = selectOptions(entries,current);
  const file = node('input');file.type='file';file.accept='.png,.jpg,.jpeg,.webp';
  return {choices,file};
}
async function selectedImage(choices,file,originalFolder) {
  const chosen=file.files[0];
  if (chosen&&!/\.(png|jpe?g|webp)$/i.test(chosen.name)) throw Error('请选择 PNG、JPEG 或 WebP 图片');
  return chosen ? uploadAsset(chosen,originalFolder) : byId(assets,choices.value);
}
async function addWatermark() {
  finishCanvasText();pause();
  const original=project, originalFolder=folder, {shot}=shotAt(project,time);
  const kind=selectOptions([['text','文字水印'],['title','跟随镜头标题'],['image','图片水印']]);
  const scope=selectOptions([['current','当前镜头'],['all','全部镜头']]);
  const text=textInput();text.maxLength=100;text.placeholder='输入片名、部门或栏目名称';
  const {choices,file}=imageFields('选择项目图片','');
  kind.onchange=()=>{
    text.closest('label').hidden=kind.value!=='text';
    choices.closest('label').hidden=file.closest('label').hidden=kind.value!=='image';
    if (kind.value==='title') scope.value='all';
  };
  const dialog=inputDialog('添加水印',[['水印类型',kind],['应用范围',scope],['文字内容',text],
    ['项目图片',choices],['上传图片',file]],'添加');
  kind.onchange();
  if (!await dialog||project!==original) return;
  const targets=scope.value==='all'?project.scenes:[shot];
  if (targets.some(item=>item.layers.length>=60)) throw Error('有镜头已达到 60 个图层，请先腾出位置');
  const image=kind.value==='image' ? await selectedImage(choices,file,originalFolder) : null;
  if (project!==original||!project.scenes.includes(shot)) return;
  if (kind.value==='image'&&!image) throw Error('请上传或选择水印图片');
  const label=text.value.trim();
  if (kind.value==='text'&&!label) throw Error('请输入水印文字');
  if (image&&file.files.length) setAsset(image);
  const w=image?220:510, h=image?126:92, right=1814-w;
  const occupied=targets.flatMap(target=>target.layers.filter(layer=>layer.watermark&&!layer.hidden));
  const locations=[[right,54],[right,193],[106,54],[106,193],[right,332],[106,332]];
  const [x,y]=locations.find(([left,top])=>occupied.every(layer=>left>=layer.x+layer.w||left+w<=layer.x||
    top>=layer.y+layer.h||top+h<=layer.y))||locations[0];
  edit(()=>{
    for (const target of targets) {
      const layer=blankLayer(image?'image':'text',target,image);
      Object.assign(layer,{name:image?'图片水印':'文字水印',watermark:true,align:'right',opacity:.7,
        x,y,w,h,size:45,
        text:kind.value==='title'?target.name:label});
      if (kind.value==='title') layer.text_source='shot_title';
      target.layers.push(layer);
      if (target===shot) setSelection('layer',layer);
    }
  },true);
  $('frame').focus({preventScroll:true});
}
async function sharedBackground() {
  finishCanvasText();pause();
  const original=project, originalFolder=folder, {shot}=shotAt(project,time);
  const background=project.background || shot.background;
  const mode=selectOptions([['shared','全片统一'],['shot','使用各镜头背景']]);
  const color=node('input');color.type='color';color.value=background?.color||shot.bg;
  const {choices,file}=imageFields('仅使用底色',background?.asset||'');
  const fit=selectOptions([['cover','铺满画布'],['contain','显示完整图片']],background?.fit||'cover');
  mode.onchange=()=>{for (const item of [color,choices,file,fit]) item.closest('label').hidden=mode.value==='shot';};
  const dialog=inputDialog('统一背景',[['背景方式',mode],['底色',color],['项目背景图',choices],
    ['上传背景图',file],['图片适配',fit]],'应用');
  if (!await dialog||project!==original) return;
  const image=mode.value==='shared' ? await selectedImage(choices,file,originalFolder) : null;
  if (project!==original) return;
  if (image&&file.files.length) setAsset(image);
  edit(()=>{
    if (mode.value==='shared') project.background={color:color.value,...(image?{asset:image.id,fit:fit.value}:{})};
    else delete project.background;
  },true);
}
async function addGroup() {
  const {shot} = shotAt(project,time), current = byId(shot.layers,selected);
  const values = await inputDialog('新建图层组',[['组名称',textInput('MG 图层组')]],'创建组');
  if (!values?.[0].trim()) return;
  const group = {id:id(),name:values[0],parent:current?.group || '',locked:false};
  edit(() => {
    (shot.groups ??= []).push(group);
    if (current && !layerLocked(shot,current)) current.group = group.id;
  });
}
function layerLocked(shot,layer) {
  let group = byId(shot.groups || [],layer.group);
  while (group) {
    if (group.locked) return true;
    group = byId(shot.groups || [],group.parent);
  }
  return layer.locked;
}
function drawLayers(shot,offset) {
  const root=$('layer-tree');
  root.replaceChildren();
  const visit=(parent='',depth=0)=>{
    for(const group of (shot.groups||[]).filter(item=>item.parent===parent)){
      const open=!collapsed.has(group.id);
      const row=action((open?'▾ ':'▸ ')+group.name,()=>{
        if(open)collapsed.add(group.id);else collapsed.delete(group.id);
        drawTimeline();
      },'layer-tree-row');
      row.style.paddingLeft=8+depth*13+'px';
      row.setAttribute('aria-expanded',String(open));root.append(row);
      if(open)visit(group.id,depth+1);
    }
    for(const layer of [...shot.layers].reverse().filter(item=>(item.group||'')===parent)){
      const row=action((layer.type==='text'?'T  ':'▪  ')+layer.name+(layerLocked(shot,layer)?' · 锁定':''),()=>{
        setSelection('layer',layer);
        seek(time<offset+layer.start||time>=offset+layer.end?offset+layer.start:time);
        root.focus({preventScroll:true});
      },'layer-tree-row'+(selected===layer.id?' selected':''));
      row.style.paddingLeft=8+depth*13+'px';root.append(row);
    }
  };
  visit();
}
function addShot() {
  append({ratio:project.ratio,scenes:[{id:id(),name:'镜头 ' + (project.scenes.length + 1),bg:'#101b17',duration:5,layers:[]}]});
}
function resizeFrame() {
  if (!project) return;
  const bounds = $('stage-wrap').getBoundingClientRect();
  const ratio = (copilotPreview?.project||project).ratio === '9:16' ? 9/16 : 16/9;
  $('frame').style.width = Math.max(0,Math.min(bounds.width-36,(bounds.height-36)*ratio)) + 'px';
}
function render() {
  if (!project) return;
  const displayed = copilotPreview?.project || project;
  if (stage?.dataset.ratio !== displayed.ratio) {
    stage = makeStage(displayed);stage.dataset.ratio = displayed.ratio;
    $('frame').replaceChildren(stage);
  }
  $('ratio').value = project.ratio;
  $('shared-background').setAttribute('aria-pressed',String(!!project.background));
  resizeFrame();
  drawFrame();
  drawTimeline();
  drawInspector();
  $('undo').disabled = !undo.length;$('redo').disabled = !redo.length;
}
function drawFrame() {
  const displayed = copilotPreview?.project || range.project() || project;
  const at = copilotPreview?.time ?? time;
  const {shot,gap} = shotAt(displayed,at);
  const frameKey = gap ? 'gap:'+shot.id : shot.id;
  if (shownShot !== frameKey) {
    shownShot = frameKey;
    if (!shot.layers.some(layer => layer.id === selected)) selected = '';
  }
  paint(stage,displayed,at,key => studioPath('/media/' + key),playing || copilotPreview ? '' : selected);
  drawResizeHandles(shot);
  if (canvasText) positionCanvasText(canvasText);
  $('shot-name').textContent = (copilotPreview?'提案预览 · ':'')+(gap?'空白画面':shot.name);
  if(document.activeElement!==$('timecode'))$('timecode').value = frameLabel(at);
  const total = duration(displayed);
  $('total').textContent = frameLabel(total);
  const scrub = $('monitor-scrub');
  scrub.max = total;
  scrub.value = at;
  scrub.style.setProperty('--played', (total ? at / total * 100 : 0) + '%');
  scrub.setAttribute('aria-valuetext', frameLabel(at) + ' / ' + frameLabel(total));
  $('play').textContent = playing ? 'Ⅱ' : '▶';
  $('play').setAttribute('aria-label',playing ? '暂停' : '播放');
  const playhead = $('playhead');
  if (playhead) positionPlayhead(playhead,at,total);
}
function positionPlayhead(head,at,total) {
  head.style.left = rowWidth + at * px() + 'px';
  head.setAttribute('aria-valuemax',total);
  head.setAttribute('aria-valuenow',round(at));
  head.setAttribute('aria-valuetext',frameLabel(at) + ' / ' + frameLabel(total));
}
function layerElement(id) {
  return [...stage.querySelectorAll('.element')].find(item=>item.dataset.id===id);
}
const resizeHandles = [
  [-1,-1,'nw'],[0,-1,'n'],[1,-1,'ne'],[-1,0,'w'],[1,0,'e'],[-1,1,'sw'],[0,1,'s'],[1,1,'se'],
];
function drawResizeHandles(shot) {
  const layer=byId(shot.layers,selected), box=layer&&layerElement(layer.id);
  let handles=stage.querySelector('.resize-handles');
  if (playing||canvasText||range.project()||copilotPreview||!box||box.hidden||layerLocked(shot,layer)) {
    handles?.remove();
    return;
  }
  if (!handles) {
    handles=node('div',undefined,'resize-handles');
    handles.setAttribute('aria-hidden','true');
    for (const [x,y,direction] of resizeHandles) {
      const handle=node('span',undefined,'resize-grip');
      handle.dataset.direction=direction;
      handle.title=x&&y?'拖动调整大小，按住 Shift 保持比例':'拖动调整大小';
      handle.onpointerdown=event=>resizeLayer(event,x,y);
      handles.append(handle);
    }
    stage.append(handles);
  }
  const bounds=stage.getBoundingClientRect(), visual=box.getBoundingClientRect();
  for (const [index,[x,y]] of resizeHandles.entries()) {
    const handle=handles.children[index];
    handle.style.left=(visual.left-bounds.left+visual.width*(x+1)/2)+'px';
    handle.style.top=(visual.top-bounds.top+visual.height*(y+1)/2)+'px';
  }
}
function resizeLayer(event,axisX,axisY) {
  if (event.button!==0||range.project())return;
  const {shot,local}=shotAt(project,time), layer=byId(shot.layers,selected);
  const box=layer&&layerElement(layer.id);
  if (!box||layerLocked(shot,layer))return;
  event.preventDefault();event.stopPropagation();pause();
  const before=copy(project), bounds=stage.getBoundingClientRect(), visual=box.getBoundingClientRect();
  const width=overrideAt(layer,local,'w')||layer, height=overrideAt(layer,local,'h')||layer;
  const origin=canvasPosition(layer,local), w=width.w, h=height.h;
  const scaleX=visual.width*1920/bounds.width/w, scaleY=visual.height*1080/bounds.height/h;
  const move=(dx,dy,pointer)=>{
    let nextW=w+axisX*dx*1920/bounds.width/scaleX, nextH=h+axisY*dy*1080/bounds.height/scaleY;
    if (pointer.shiftKey&&axisX&&axisY) {
      const x=nextW/w,y=nextH/h;
      const ratio=clamp(Math.abs(x-1)>=Math.abs(y-1)?x:y,Math.max(4/w,4/h),Math.min(3840/w,2160/h));
      nextW=w*ratio;nextH=h*ratio;
    }
    width.w=round(clamp(nextW,4,3840));height.h=round(clamp(nextH,4,2160));
    const dw=width.w-w,dh=height.h-h;
    setCanvasPosition(layer,local,origin.x+dw*(axisX<0?-scaleX:0)-dw*(1-scaleX)/2,
      origin.y+dh*(axisY<0?-scaleY:0)-dh*(1-scaleY)/2);
    drawFrame();
  };
  beginDrag(event,move,(x,y,pointer)=>{move(x,y,pointer);remember(before);render();},()=>{project=before;render();});
}
function positionCanvasText(session) {
  const viewport=stage.getBoundingClientRect(), visual=session.box.getBoundingClientRect();
  const style=getComputedStyle(session.box);
  Object.assign(session.input.style,{
    left:(visual.left-viewport.left)+'px',top:(visual.top-viewport.top)+'px',
    width:visual.width+'px',height:visual.height+'px',fontFamily:style.fontFamily,
    fontSize:(parseFloat(style.fontSize)*visual.width/Math.max(1,session.box.offsetWidth))+'px',
    fontWeight:style.fontWeight,color:style.color,textAlign:style.textAlign,
  });
}
function finishCanvasText(apply=true) {
  if (!canvasText)return;
  const session=canvasText;
  canvasText=null;
  delete session.box.dataset.editing;
  session.input.remove();
  if (apply&&session.originalText!==session.input.value) {
    edit(()=>{
      session.target.text=session.input.value;
      if (session.target===session.layer) delete session.layer.text_source;
    },true);
  } else if (project)drawFrame();
}
function startCanvasText(layer,local) {
  finishCanvasText();
  pause();render();
  const box=layerElement(layer.id);
  if (!box||box.hidden)return;
  const input=node('textarea',undefined,'canvas-text-editor');
  input.maxLength=1500;
  input.setAttribute('aria-label','画布文字');
  input.title='直接输入，Ctrl+Enter 应用，Esc 取消';
  const target=overrideAt(layer,local,'text')||layer;
  const shot=shotAt(project,time).shot;
  input.value=layerText(layer,shot,target===layer?undefined:target.text);
  canvasText={input,box,target,layer,originalText:input.value};
  box.dataset.editing='true';
  stage.append(input);
  positionCanvasText(canvasText);
  drawResizeHandles(shotAt(project,time).shot);
  input.addEventListener('blur',()=>{if(canvasText?.input===input)finishCanvasText();});
  input.addEventListener('keydown',event=>{
    if (event.isComposing||event.keyCode===229)return;
    if (event.key==='Escape'||(event.key==='Enter'&&(event.ctrlKey||event.metaKey))) {
      event.preventDefault();event.stopPropagation();finishCanvasText(event.key!=='Escape');
    }
  });
  input.focus({preventScroll:true});
  input.setSelectionRange(input.value.length,input.value.length);
}
async function replaceImage(shot,layer) {
  const original=project, originalFolder=folder;
  const {choices,file}=imageFields('',layer.asset);
  const values=await inputDialog('更换图片',[['项目素材',choices],['上传图片',file]],'更换');
  if (!values)return;
  const image=await selectedImage(choices,file,originalFolder);
  if (project!==original||!shot.layers.includes(layer)||layerLocked(shot,layer))return;
  if (image?.kind!=='图片')throw Error('请选择一张图片');
  if (file.files.length)setAsset(image);
  edit(()=>{layer.asset=image.id;});
}
function syncAudio() {
  const clips=(copilotPreview?.project||range.project()||project).audio;
  const at=copilotPreview?.time??time;
  for (const [key,sound] of sounds) {
    if (!playing || !clips.some(clip => clip.id === key && at >= clip.start && at < clip.end)) sound.pause();
  }
  if (!playing) return;
  for (const clip of clips.filter(item => at >= item.start && at < item.end)) {
    const current=sounds.get(clip.id);
    if (current?.dataset.asset!==clip.asset) {
      current?.pause();
      const audio=new Audio(studioPath('/media/' + clip.asset));audio.dataset.asset=clip.asset;
      sounds.set(clip.id,audio);
    }
    const sound = sounds.get(clip.id);
    sound.volume = clip.muted ? 0 : clip.volume;
    const wanted = at - clip.start + clip.offset;
    if (Math.abs(sound.currentTime-wanted) > .18 || sound.paused) sound.currentTime = wanted;
    if (sound.paused && !sound.dataset.pending) {
      sound.dataset.pending = 'yes';
      sound.play().catch(() => {}).finally(() => {delete sound.dataset.pending;if(!playing) sound.pause();});
    }
  }
}
function pause() {
  playing = false;cancelAnimationFrame(animation);
  for (const audio of sounds.values()) audio.pause();
}
function seek(to, all = true) {
  finishCanvasText();
  pause();
  if (copilotPreview) {copilotPreview=null;all=true;}
  time = clamp(round(to),0,duration(project));
  if (all) render();else drawFrame();
}
function scrubMonitor(to, commit = false) {
  if (!project) return;
  if (copilotPreview) {
    pause();
    copilotPreview.time = clamp(round(to),0,duration(copilotPreview.project));
    drawFrame();
    revealTimeline(copilotPreview.time);
    return;
  }
  seek(to,commit);
  revealTimeline(time);
}
function revealTimeline(at, playback = false) {
  if (!timelineFollow || timelineDragging) return;
  const timeline = $('timeline-scroll');
  const width = timeline.clientWidth - rowWidth;
  if (width <= 0) return;
  const position = at * px(), offset = position - timeline.scrollLeft;
  if (offset < 0 || offset > width) timeline.scrollLeft = position - width * .42;
  else if (playback && offset > width * .68) timeline.scrollLeft = position - width * .68;
}
function setTimelineFollow(enabled) {
  timelineFollow = enabled;
  $('timeline-follow').setAttribute('aria-pressed',String(enabled));
  if (enabled && project) revealTimeline(copilotPreview?.time ?? time, playing);
}
function stepFrame(at, direction) {
  const frame = at * 30 + direction * .02;
  return (direction > 0 ? Math.floor(frame) + 1 : Math.ceil(frame) - 1) / 30;
}
function scrubTimeline(event,at) {
  if (event.button!==0) return;
  event.preventDefault();event.stopPropagation();
  const scrub = (dx,commit) => scrubMonitor(frameTime(at+dx/px()),commit);
  dragOnTimeline(event,dx=>scrub(dx,false),dx=>scrub(dx,true),()=>render());
  scrubMonitor(at);
}
function togglePlay() {
  finishCanvasText();
  if (playing) {pause();render();return;}
  const preview=copilotPreview, initialEnd=duration(preview?.project||range.project()||project);
  const current=preview?.time??time;
  playing = true;startTime = current>=initialEnd?0:current;startedAt = performance.now();
  function tick(now) {
    const max=duration(preview?.project||range.project()||project);
    const at=clamp(startTime + (now-startedAt)/1000,0,max);
    if(preview)preview.time=at;else time=at;
    if (at >= max) {
      pause();
      if(timelineDragging)drawFrame();
      else{render();revealTimeline(at);}
      return;
    }
    const prior = shownShot;
    drawFrame();
    if (shownShot !== prior&&!timelineDragging) {drawTimeline();drawInspector();}
    revealTimeline(at,true);
    syncAudio();
    animation = requestAnimationFrame(tick);
  }
  tick(startedAt);
}
function px() {return Number($('zoom').value);}
function writeKey(layer,t,x,y) {
  t = clamp(round(t),layer.start,Math.max(layer.start,layer.end-.001));
  const prior=layer.keys.find(key=>key.t===t);
  layer.keys = layer.keys.filter(key => key.t !== t).concat({...prior,t,x:round(x),y:round(y)}).sort((a,b) => a.t-b.t);
}
function updateXY(layer,t,x,y) {
  x = clamp(round(x),-1920,3840);y = clamp(round(y),-1080,2160);
  if (layer.keys.length) writeKey(layer,t,x,y);
  else {layer.x = x;layer.y = y;}
}
function canvasPosition(layer,time) {
  const base=position(layer,time);
  return {x:overrideAt(layer,time,'x')?.x??base.x,y:overrideAt(layer,time,'y')?.y??base.y};
}
function setCanvasPosition(layer,time,x,y) {
  const xPatch=overrideAt(layer,time,'x'),yPatch=overrideAt(layer,time,'y'),base=position(layer,time);
  x=round(clamp(x,-1920,3840));y=round(clamp(y,-1080,2160));
  if(xPatch)xPatch.x=x;
  if(yPatch)yPatch.y=y;
  const nextX=xPatch?base.x:x,nextY=yPatch?base.y:y;
  if(nextX!==round(base.x)||nextY!==round(base.y))updateXY(layer,time,nextX,nextY);
}
function beginDrag(event,move,finish,cancel) {
  const target = event.currentTarget;
  target.setPointerCapture(event.pointerId);
  const x = event.clientX,y = event.clientY;
  const onMove = e => move(e.clientX-x,e.clientY-y,e);
  const onEnd = e => {
    target.removeEventListener('pointermove',onMove);
    target.removeEventListener('pointerup',onEnd);
    target.removeEventListener('pointercancel',onEnd);
    if (e.type === 'pointercancel') cancel?.();else finish(e.clientX-x,e.clientY-y,e);
  };
  target.addEventListener('pointermove',onMove);
  target.addEventListener('pointerup',onEnd);
  target.addEventListener('pointercancel',onEnd);
}
function nearestSnap(anchors,marks,delta,tolerance) {
  let best=null;
  for(const anchor of anchors)for(const mark of marks){
    const distance=mark-anchor-delta;
    if(Math.abs(distance)<=tolerance&&(!best||Math.abs(distance)<Math.abs(best.distance))){
      best={anchor,mark,distance};
    }
  }
  return best;
}
function stageDrag(event) {
  if (!project||event.button!==0||event.target===canvasText?.input||range.project()||copilotPreview) return;
  finishCanvasText();
  pause();
  const {shot,local} = shotAt(project,time);
  const target = event.target.closest('.element');
  const layer = byId(shot.layers,target?.dataset.id);
  setSelection('layer',layer);
  $('frame').focus({preventScroll:true});
  if (!layer || layerLocked(shot,layer)) {render();return;}
  event.preventDefault();
  drawFrame();
  const original = canvasPosition(layer,local), bounds = stage.getBoundingClientRect(), before = copy(project);
  const item = target.getBoundingClientRect();
  if(!bounds.width||!bounds.height)return;
  const points = (start,size) => [start,start+size/2,start+size];
  const anchors = {
    x:points(item.left-bounds.left,item.width),y:points(item.top-bounds.top,item.height),
  };
  const marks = {x:points(0,bounds.width),y:points(0,bounds.height)};
  for(const element of stage.querySelectorAll('.element:not([hidden])')){
    if(element===target)continue;
    const box=element.getBoundingClientRect();
    if(box.right<=bounds.left||box.left>=bounds.right||box.bottom<=bounds.top||box.top>=bounds.bottom)continue;
    marks.x.push(...points(box.left-bounds.left,box.width));
    marks.y.push(...points(box.top-bounds.top,box.height));
  }
  const guides = {};
  const showGuide = (axis,match) => {
    if(!match){
      guides[axis]?.remove();
      delete guides[axis];
      return;
    }
    if(!guides[axis]){
      const guide=node('span',undefined,'canvas-align-guide');
      guide.dataset.axis=axis;
      guide.setAttribute('aria-hidden','true');
      guides[axis]=guide;stage.append(guide);
    }
    guides[axis].style[axis==='x'?'left':'top']=match.mark+'px';
  };
  const clearGuides=()=>{showGuide('x',null);showGuide('y',null);};
  let moved = false;
  const move = (dx,dy,pointer) => {
    if (!moved && Math.abs(dx)+Math.abs(dy)<2) return;
    moved = true;
    const snapping=snapEnabled&&!pointer.altKey;
    const xMatch=snapping&&nearestSnap(anchors.x,marks.x,dx,7);
    const yMatch=snapping&&nearestSnap(anchors.y,marks.y,dy,7);
    showGuide('x',xMatch);showGuide('y',yMatch);
    setCanvasPosition(layer,local,original.x+(dx+(xMatch?.distance||0))*1920/bounds.width,
      original.y+(dy+(yMatch?.distance||0))*1080/bounds.height);
    drawFrame();
  };
  beginDrag({...event,currentTarget:target,pointerId:event.pointerId,clientX:event.clientX,clientY:event.clientY},
    move,(x,y,pointer) => {move(x,y,pointer);clearGuides();remember(before);render();},
    () => {clearGuides();project=before;render();});
}
async function stageDoubleClick(event) {
  if(!project||range.project()||copilotPreview||event.target===canvasText?.input)return;
  const {shot,local}=shotAt(project,time),layer=byId(shot.layers,event.target.closest('.element')?.dataset.id);
  if(!layer||layerLocked(shot,layer))return;
  setSelection('layer',layer);
  if(layer.type==='text')startCanvasText(layer,local);
  if(layer.type==='image')await replaceImage(shot,layer);
}
function track(root,name,handler,selectedTrack = false, extra = '') {
  const line = node('div',undefined,'track ' + extra);
  const label = handler ? action(name,handler,'track-label') : node('span',name,'track-label');
  label.title = name;
  label.classList.toggle('selected',selectedTrack);
  const body = node('div',undefined,'track-body');
  line.append(label,body);root.append(line);
  return body;
}
function clipBox(body,start,end,text,className) {
  const clip = node('button',text,'clip ' + className);
  clip.type = 'button';clip.title = text;
  clip.style.left = start*px()+'px';clip.style.width = Math.max(2,(end-start)*px())+'px';
  body.append(clip);
  return clip;
}
function dragOnTimeline(event, move, finish, cancel, {scrollAtEdge = true} = {}) {
  const scroller=$('timeline-scroll'), origin=scroller.scrollLeft;
  let last, animation=0;
  const apply=()=>move(last.clientX-event.clientX+scroller.scrollLeft-origin,last);
  function scroll(){
    const bounds=scroller.getBoundingClientRect(), edge=36;
    const speed=last.clientX<bounds.left+rowWidth+edge ? -Math.min(14,(bounds.left+rowWidth+edge-last.clientX)*.35)
      : last.clientX>bounds.right-edge ? Math.min(14,(last.clientX-bounds.right+edge)*.35) : 0;
    const before=scroller.scrollLeft;
    scroller.scrollLeft+=speed;
    if(scroller.scrollLeft!==before)apply();
    animation=requestAnimationFrame(scroll);
  }
  timelineDragging=true;
  beginDrag(event,(dx,dy,next)=>{
    if(!last&&Math.abs(dx)<3)return;
    last=next;apply();
    if(scrollAtEdge&&!animation)animation=requestAnimationFrame(scroll);
  },(dx,dy,next)=>{
    cancelAnimationFrame(animation);timelineDragging=false;
    finish(dx+scroller.scrollLeft-origin,next);
  },()=>{cancelAnimationFrame(animation);timelineDragging=false;cancel?.();});
}
function setTimingFeedback(message='') {
  const status=$('timing-feedback');
  status.textContent=message;status.hidden=!message;
}
function snapShift(clip, start, end, diff, edge, event) {
  const marks=playing?[]:[time];
  marks.push(0,duration(project));
  for (const window of shotWindows(project)) if (window.shot!==clip) marks.push(window.start,window.end);
  for(const item of [...project.audio,...project.captions])if(item!==clip)marks.push(item.start,item.end);
  const anchors=edge==='start'?[start]:edge==='end'?[end]:[start,end];
  const best=snapEnabled&&!event.altKey&&nearestSnap(anchors,marks,diff,7/px());
  return best?round(best.mark-best.anchor):round(frameTime(anchors[0]+diff)-anchors[0]);
}
function cueTiming(cue,start,end,shift=0){
  const result={...cue,start:round(start),end:round(end)};
  if(cue.words){
    const words=cue.words.map(word=>({...word,start:round(word.start+shift)}))
      .filter(word=>word.start>=result.start&&word.start<result.end);
    if(words.length)result.words=words;else delete result.words;
  }
  return result;
}
function timedClip(kind,clip,original,edge,value,max) {
  let {start,end,offset}=original, shift=0;
  if(kind==='audio'){
    const source=byId(assets,clip.asset).seconds;
    if(edge==='start'){
      start=round(clamp(value,Math.max(0,start-offset),end-.02));
      offset=round(offset+start-original.start);
    }else if(edge==='end')end=round(clamp(value,start+.02,Math.min(max,start+source-offset)));
    else{
      const length=round(end-start);
      start=round(clamp(start+value,0,max-length));
      end=round(start+length);
    }
    Object.assign(clip,{start,end,offset});
    return;
  }
  const others=project.captions.filter(cue=>cue!==clip);
  if(edge==='start'){
    const previous=others.reduce((limit,cue)=>cue.end<=original.start?Math.max(limit,cue.end):limit,0);
    start=clamp(value,previous,end-Math.min(.02,original.end-original.start));
  }else if(edge==='end'){
    const next=others.reduce((limit,cue)=>cue.start>=original.end?Math.min(limit,cue.start):limit,max);
    end=clamp(value,start+Math.min(.02,original.end-original.start),next);
  }else{
    const length=round(end-start);
    start=round(clamp(start+value,0,max-length));
    shift=round(start-original.start);
    end=round(start+length);
  }
  start=round(start);end=round(end);
  if(start<0||end>max||others.some(cue=>cue.start<end&&cue.end>start))throw Error('目标位置超出画面或已有字幕');
  const revised=cueTiming(original,start,end,shift);
  delete clip.words;Object.assign(clip,revised);
}
function shiftCaptionTrack(delta) {
  const max=duration(project);
  const cues=project.captions.map(cue=>cueTiming(cue,Math.max(0,cue.start+delta),Math.min(max,cue.end+delta),delta))
    .filter(cue=>cue.end>cue.start);
  if(!cues.length)throw Error('移动后字幕会全部移出视频范围');
  project.captions=cues;
  setSelection('captions',cues);
}
function clipDrag(box, clip, labelOffset, max, choose, kind = 'layer') {
  const isAudio=kind==='audio', isCaption=kind==='caption';
  if (clip.locked && (!isAudio || clip.role!=='voice')) {
    box.onclick = () => {choose();render();};
    box.classList.add('locked-clip');
    return;
  }
  for (const edge of ['start','end']) box.append(node('span',undefined,'trim ' + edge));
  box.classList.add('movable');
  box.onpointerdown = event => {
    if (event.button !== 0) return;
    event.preventDefault();event.stopPropagation();
    finishCanvasText();
    if(copilotPreview){pause();copilotPreview=null;}
    choose(false);
    if (!box.isConnected) {render();return;}
    const before = copy(project), original = copy(clip), {start,end} = original, length=end-start;
    const edge = event.target.classList.contains('trim') ? (event.target.classList.contains('start') ? 'start' : 'end') : '';
    let moved = false;
    let blocked = '';
    box.classList.add('selected');
    const move = (x,event) => {
      if (!moved && Math.abs(x)<3) return;
      moved = true;
      const diff = snapShift(clip,labelOffset+start,labelOffset+end,x/px(),edge,event);
      blocked='';
      try{
        if(isAudio||isCaption){
          const limit=edge?max:timelineLimits(project).seconds;
          timedClip(kind,clip,original,edge,edge?original[edge]+diff:diff,limit);
        }
        else if(edge==='start')clip.start=round(clamp(start+diff,0,end-.02));
        else if(edge==='end')clip.end=round(clamp(end+diff,start+.02,max));
        else{clip.start=round(clamp(start+diff,0,max-length));clip.end=round(clip.start+length);}
      }catch(error){
        blocked=error.message;
        Object.assign(clip,original);
      }
      if (kind==='layer') {
        clip.keys = edge ? original.keys.filter(key => key.t >= clip.start && key.t < clip.end)
          : original.keys.map(key => ({...key,t:round(key.t+clip.start-start)}));
      }
      box.classList.toggle('blocked',Boolean(blocked));
      box.style.left = (labelOffset+clip.start)*px()+'px';
      box.style.width = (clip.end-clip.start)*px()+'px';
      const delta=edge?clip[edge]-original[edge]:clip.start-start;
      setTimingFeedback(blocked||`${delta>=0?'+':''}${delta.toFixed(3)} 秒 · ${frameLabel(labelOffset+clip.start)} – ${frameLabel(labelOffset+clip.end)}`);
      drawFrame();
    };
    dragOnTimeline(event,move,(x,next) => {
      move(x,next);setTimingFeedback();
      if(!moved){render();publishTimelineSelection();return;}
      if (clip.beat && clip.start !== start) clip.beat.basis='manual';
      if(isAudio||isCaption)extendTimelineTo(clip.end);
      if (isCaption) project.captions.sort((a,b)=>a.start-b.start);
      const updated=remember(before,true);
      render();publishTimelineSelection();
      if(updated)save({automatic:true}).catch(()=>{});
      if(blocked)notify(blocked);
    },() => {delete clip.words;Object.assign(clip,original);setTimingFeedback();render();publishTimelineSelection();},
      {scrollAtEdge:!(isAudio||isCaption)});
  };
  box.onclick = event => {if(event.detail===0){choose();render();}};
}
function setSelection(kind,item) {
  timelineSelection = item && kind !== 'layer' ? {kind,item} : undefined;
  selected = kind === 'layer' ? item?.id || '' : '';
  activeAudio = kind === 'audio' ? item?.id || '' : '';
}
function selectTimeline(kind,item,sync = true) {
  setSelection(kind,item);
  $('timeline-scroll').focus({preventScroll:true});
  if(sync)publishTimelineSelection();
}
function clearSelection() {
  if (!(selected||activeAudio||timelineSelection)) return false;
  setSelection();
  return true;
}
function timingScope() {
  const kind=timelineSelection?.kind, item=timelineSelection?.item;
  if(kind==='audio'&&project.audio.includes(item))return {start:item.start,end:item.end,tracks:['audio:'+item.id],
    names:[audioName(item)],clip:{kind,id:item.id}};
  if(kind==='caption'&&project.captions.includes(item))return {start:item.start,end:item.end,tracks:['captions'],
    names:['字幕 · '+item.text.slice(0,32)],clip:{kind}};
  if(kind==='captions'&&project.captions.length)return {start:0,end:duration(project),tracks:['captions'],
    names:['整轨字幕'],clip:{kind}};
  if(kind==='shot'&&project.scenes.includes(item)){
    const start=shotStart(project,item);
    return {start,end:round(start+item.duration),tracks:['main'],names:[item.name],clip:{kind,id:item.id}};
  }
  return null;
}
function publishTimelineSelection() {sendSelection(range.selection()||timingScope());}
function restoreTimingSelection(scope){
  const clip=scope?.clip;
  if(clip?.kind==='caption'){
    const cue=project.captions.find(item=>item.start===scope.start&&item.end===scope.end);
    setSelection('caption',cue);
  }else if(clip?.kind==='audio')setSelection('audio',byId(project.audio,clip.id));
  else if(clip?.kind==='shot')setSelection('shot',byId(project.scenes,clip.id));
  else if(clip?.kind==='captions')setSelection('captions',project.captions);
}
function shotDrag(box,shot,start) {
  const choose=()=>{selectTimeline('shot',shot);render();};
  box.onclick=event=>{if(event.detail===0)choose();};
  if (shotLocked(shot)) {
    box.classList.add('locked-clip');
    box.onclick=choose;
    return;
  }
  box.classList.add('movable');
  box.onpointerdown=event=>{
    if(event.button!==0)return;
    event.preventDefault();event.stopPropagation();
    if(copilotPreview){pause();copilotPreview=null;}
    selectTimeline('shot',shot,false);
    box.classList.add('selected');
    let at=start;
    const end=round(start+shot.duration), latest=round(timelineLimits(project).seconds-shot.duration);
    const move=(x,next)=>{
      if(Math.abs(x)<3&&at===start)return;
      const shift=snapShift(shot,start,end,x/px(),'',next);
      at=round(clamp(start+shift,0,latest));
      box.classList.add('dragging');
      box.style.left=at*px()+'px';
      setTimingFeedback(`${frameLabel(at)} – ${frameLabel(at+shot.duration)}`);
    };
    dragOnTimeline(event,move,(x,next)=>{
      move(x,next);setTimingFeedback();
      box.style.left=start*px()+'px';
      box.classList.remove('dragging');
      if(at!==start)edit(()=>placeShot(shot,at),true);
      else render();
      publishTimelineSelection();
    },()=>{setTimingFeedback();render();publishTimelineSelection();},{scrollAtEdge:false});
  };
}
function drawTimeline() {
  const root = $('timeline-content'), scroller = $('timeline-scroll');
  const left = scroller.scrollLeft || scrollOffset, top = scroller.scrollTop;
  const verticalRange = scroller.scrollHeight - scroller.clientHeight;
  const atBottom = verticalRange > 0 && verticalRange - top <= 4;
  const {shot,offset,gap} = shotAt(project,time);
  const total = duration(project);
  const focusPlayhead = document.activeElement === $('playhead');
  root.replaceChildren();
  root.style.width = Math.max(scroller.clientWidth,rowWidth + total*px() + 28) + 'px';
  root.style.setProperty('--grid-size',px()+'px');
  const ruler = track(root,'时间',null,false,'ruler');
  for (let i=0;i<=Math.ceil(total);i++) {
    const tick = node('span',timeLabel(i).slice(0,5),'tick');
    tick.style.left = i*px()+3+'px';ruler.append(tick);
  }
  ruler.onpointerdown = event => scrubTimeline(event,frameTime((event.clientX-ruler.getBoundingClientRect().left)/px()));
  const lanes = [];
  const windows = [...shotWindows(project)].sort((a,b)=>a.start-b.start);
  for (const {shot:item,start,end} of windows) {
    let lane = lanes.find(candidate=>candidate.end<=start);
    if (!lane) {
      const body=track(root,lanes.length ? '镜头 · '+(lanes.length+1) : '镜头');
      body.parentElement.dataset.trackId = 'main';
      lane={body,end};lanes.push(lane);
    }
    lane.end=end;
    const className = 'shot' + (!gap&&item.id===shot.id ? ' current':'') +
      (timelineSelection?.item===item ? ' selected':'');
    const button = clipBox(lane.body,start,end,item.name,className);
    shotDrag(button,item,start);
  }
  function layerLane(layer, depth) {
    const choose = sync => selectTimeline('layer',layer,sync);
    const locked = layerLocked(shot,layer);
    const lane = track(root,'　'.repeat(depth) + layer.name + (locked?' · 锁定':''),() => {choose();seek(offset+layer.start);},selected===layer.id);
    lane.parentElement.dataset.trackId = 'layer:' + layer.id;
    const clip = clipBox(lane,offset+layer.start,offset+layer.end,layer.name,
      (layer.watermark ? 'watermark-clip ' : '')+(selected===layer.id ? 'selected':''));
    if (locked) {
      clip.onclick = () => {choose();seek(offset+layer.start);};
      clip.classList.add('locked-clip');
    } else clipDrag(clip,layer,offset,shot.duration,choose);
    for (const key of layer.keys) {
      const marker = node('span',undefined,'key-dot');marker.style.left=(offset+key.t)*px()+'px';lane.append(marker);
    }
  }
  function groupTree(parent = '', depth = 0) {
    for (const group of (shot.groups || []).filter(item => item.parent === parent)) {
      const closed = collapsed.has(group.id);
      const lane = track(root,'　'.repeat(depth)+(closed?'▸ ':'▾ ')+group.name,() => {
        if (closed) collapsed.delete(group.id); else collapsed.add(group.id);
        drawTimeline();
      });
      lane.parentElement.dataset.trackId = 'group:' + group.id;
      const groupClip = clipBox(lane,offset,offset+shot.duration,group.name,
        'group-clip'+(timelineSelection?.item===group?' selected':''));
      groupClip.onclick = () => {selectTimeline('group',group);render();};
      if (!closed) groupTree(group.id,depth+1);
    }
    for (const layer of [...shot.layers].reverse().filter(item => (item.group || '') === parent)) layerLane(layer,depth);
  }
  groupTree();
  const overlay = track(root,'MG · 新增元素');
  overlay.parentElement.dataset.trackId = 'mg';
  for (const clip of [...project.audio].sort((a,b)=>['voice','music','effect'].indexOf(a.role)-['voice','music','effect'].indexOf(b.role))) {
    const name = byId(assets,clip.asset)?.title || '音频';
    const choose = sync => selectTimeline('audio',clip,sync);
    const lane = track(root,audioName(clip),() => {choose();render();},activeAudio===clip.id);
    lane.parentElement.dataset.trackId = 'audio:' + clip.id;
    clipDrag(clipBox(lane,clip.start,clip.end,name,'audio' + (activeAudio===clip.id ? ' selected':'')),clip,0,total,choose,'audio');
  }
  if (project.captions.length) {
    const lane = track(root,'字幕 · 整轨',() => {selectTimeline('captions',project.captions);render();},
      timelineSelection?.kind==='captions');
    lane.parentElement.dataset.trackId = 'captions';
    for (const cue of project.captions) {
      const clip = clipBox(lane,cue.start,cue.end,cue.text,'caption' +
        (timelineSelection?.item===cue||timelineSelection?.kind==='captions' ? ' selected':''));
      clipDrag(clip,cue,0,total,sync=>selectTimeline('caption',cue,sync),'caption');
    }
  }
  const head = node('div',undefined,'playhead');
  head.id = 'playhead';head.tabIndex = 0;
  head.setAttribute('role','slider');
  head.setAttribute('aria-label','播放头');
  head.setAttribute('aria-valuemin',0);
  head.onpointerdown = event => {
    if (event.button!==0) return;
    head.focus({preventScroll:true});
    scrubTimeline(event,copilotPreview?.time??time);
  };
  head.onkeydown = scrubKeydown;
  positionPlayhead(head,copilotPreview?.time??time,duration(copilotPreview?.project||range.project()||project));
  root.append(head);
  scroller.scrollLeft = left;scroller.scrollTop = atBottom ? scroller.scrollHeight : top;
  if (focusPlayhead) head.focus({preventScroll:true});
  scrollOffset = scroller.scrollLeft;
  drawLayers(shot,offset);
  range.decorate();
}
function audioName(clip) {
  const role = {voice:'旁白',music:'音乐',effect:'音效'}[clip.role || 'voice'];
  return role + ' · ' + (byId(assets,clip.asset)?.title || '音轨') + (clip.locked ? clip.role==='voice'?' · 校准':' · 锁定' : '');
}
function field(label,value,apply,{type='text',options,min,max,step=.01,limit,automatic=false}={}) {
  const wrap = node('label',undefined,'field'), input = node(options ? 'select' : type === 'textarea' ? 'textarea' : 'input');
  if (options) for (const [key,name] of options) input.append(new Option(name,key));
  else if (type !== 'textarea') input.type = type;
  input.value = value;
  if (limit !== undefined) input.maxLength = limit;
  if (type === 'number') {input.min=min;input.max=max;input.step=step;}
  input.onchange = () => {
    try {
      const next = type === 'number' ? input.valueAsNumber : input.value;
      if (type === 'number' && !Number.isFinite(next)) throw new Error('请输入有效数值');
      edit(() => apply(type === 'number' ? round(clamp(next,min,max)) : next),automatic);
    } catch (err) {notify(err.message);render();}
  };
  if (automatic) {
    input.dataset.autoSave='text';
    input.addEventListener('keydown',event=>{
      if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)&&!event.isComposing&&event.keyCode!==229) {
        event.preventDefault();
        input.blur();
      }
    });
  }
  wrap.append(node('span',label),input);
  return wrap;
}
function pair(...fields) {const div=node('div',undefined,'pair');div.append(...fields);return div;}
function buttons(...group) {const div=node('div',undefined,'row-actions');div.append(...group);return div;}
function numeric(label,value,apply,min,max,step=.01) {return field(label,value,apply,{type:'number',min,max,step});}
function nudgeTiming(amount){
  const {kind,item}=timelineSelection||{};
  if(kind==='shot'){
    const start=shotStart(project,item);
    const next=Math.abs(amount)<.04 ? stepFrame(start,Math.sign(amount)) : start+amount;
    edit(()=>placeShot(item,next),true);
    publishTimelineSelection();
    return true;
  }
  if(!['audio','caption','captions'].includes(kind))return false;
  if(kind==='audio'&&item.locked&&item.role!=='voice')throw Error('此音轨已锁定');
  pause();
  edit(()=>{
    if(kind==='captions'){
      shiftCaptionTrack(amount);
      return;
    }
    const delta=Math.abs(amount)<.04?round(stepFrame(item.start,Math.sign(amount))-item.start):amount;
    timedClip(kind,item,copy(item),'',delta,timelineLimits(project).seconds);
    extendTimelineTo(item.end);
    if(kind==='caption')project.captions.sort((a,b)=>a.start-b.start);
  },true);
  publishTimelineSelection();
  return true;
}
function timingNudges(){
  const controls=buttons(...[[-1,'提前 1 秒'],[-1/30,'提前 1 帧'],[1/30,'延后 1 帧'],[1,'延后 1 秒']]
    .map(([amount,label])=>action(label,()=>nudgeTiming(amount),'small')));
  return controls;
}
function timingFields(kind,item){
  const total=duration(project);
  const change=(edge,value)=>{
    timedClip(kind,item,copy(item),edge,edge?frameTime(value):round(parseTimecode(value)-item.start),
      edge?total:timelineLimits(project).seconds);
    extendTimelineTo(item.end);
    if(kind==='caption')project.captions.sort((a,b)=>a.start-b.start);
    publishTimelineSelection();
  };
  return [node('div',frameLabel(item.start)+' – '+frameLabel(item.end),'clip-timecode'),timingNudges(),
    field('片段位置（时:分:秒:帧）',frameLabel(item.start),value=>change('',value),{automatic:true,limit:16}),
    pair(field('起点（秒）',item.start,value=>change('start',value),{type:'number',min:0,max:total,step:.001,automatic:true}),
      field('终点（秒）',item.end,value=>change('end',value),{type:'number',min:0,max:total,step:.001,automatic:true}))];
}
function drawInspector() {
  const root = $('inspector'), frame = shotAt(project,time);
  const chosen = timelineSelection?.kind==='shot' && project.scenes.includes(timelineSelection.item)
    ? timelineSelection.item : null;
  const shot = chosen || frame.shot, local = frame.local;
  const offset = chosen ? shotStart(project,shot) : frame.offset;
  const layer = byId(shot.layers,selected), audio = byId(project.audio,activeAudio);
  root.replaceChildren();
  if(timelineSelection?.kind==='captions'){
    root.append(node('h2','整轨字幕'),timingNudges(),
      action('用 AI 调整整轨字幕',()=>openCopilot(timingScope())));
    return;
  }
  if(timelineSelection?.kind==='caption'&&project.captions.includes(timelineSelection.item)){
    const cue=timelineSelection.item;
    root.append(node('h2',`字幕 ${project.captions.indexOf(cue)+1}`),
      field('字幕文字',cue.text,value=>{
        const text=value.trim();if(!text)throw Error('字幕文字不能为空');
        if(text!==cue.text){cue.text=text;delete cue.words;}
        publishTimelineSelection();
      },{type:'textarea',limit:500,automatic:true}),...timingFields('caption',cue),
      action('用 AI 修改这条字幕',()=>openCopilot(timingScope())),
      action('删除字幕',()=>deleteSelection(),'small danger'));
    return;
  }
  if (audio) {
    const source = byId(assets,audio.asset);
    if (audio.locked&&audio.role!=='voice') {root.append(node('h2',source.title),node('p','此音轨已锁定'));return;}
    root.append(node('h2',source.title),node('div','音频','form-title subgroup'),
      ...timingFields('audio',audio),action('用 AI 修改此音轨',()=>openCopilot(timingScope())));
    if(audio.locked)return;
    root.append(
      field('轨道类型',audio.role||'voice',v=>{audio.role=v;},{options:[['voice','旁白'],['music','音乐'],['effect','音效']]}),
      action(audio.muted?'取消静音':'静音',()=>edit(()=>{audio.muted=!audio.muted;})),
      pair(numeric('素材入点（秒）',audio.offset,v=>{audio.offset=v;},0,source.seconds-(audio.end-audio.start)),
        numeric('音量',audio.volume,v=>{audio.volume=v;},0,1)),
      action('移除音频',()=>removeAudio(audio),'small danger'));
    return;
  }
  if (!layer) {
    root.append(field('项目名称',project.name,v=>{project.name=v || '未命名短片';},{limit:100}),
      node('div',chosen?'所选镜头':'当前镜头','form-title subgroup'),
      field('镜头名称',shot.name,v=>{shot.name=v || '镜头';},{limit:100}),
      pair(numeric('时长（秒）',shot.duration,v=>resizeShot(shot,v,offset),.1,
        Math.min(300,timelineLimits(project).seconds-(project.canvas_duration!=null?offset:duration(project)-shot.duration))),
        project.background ? action('调整统一背景',sharedBackground) : field('镜头底色',shot.background?.color||shot.bg,v=>{
          if (shot.background) shot.background.color=v;
          else shot.bg=v;
        },{type:'color'})));
    const videoSource = byId(assets,shot.asset);
    if (videoSource) {
      root.append(numeric('视频入点（秒）',shot.offset||0,v=>{shot.offset=v;},0,Math.max(0,videoSource.seconds-shot.duration)),
        field('画面适配',shot.fit||'contain',v=>{shot.fit=v;},{options:[['contain','完整显示'],['cover','铺满画布']]}));
    }
    root.append(action('用 AI 修改当前镜头',()=>{
      if(timelineSelection?.kind==='shot'&&timelineSelection.item===shot)return openCopilot(timingScope());
      return range.use(offset,offset+shot.duration,['main','mg',...(shot.groups||[]).map(group=>'group:'+group.id),
        ...shot.layers.map(item=>'layer:'+item.id)]);
    }));
    if (providers.wan_video) root.append(action('万相生成镜头',()=>generateWan(shot)));
    if (!shotLocked(shot)) root.append(field('片段位置（时:分:秒:帧）',frameLabel(offset),value=>{
      setSelection('shot',shot);placeShot(shot,parseTimecode(value));publishTimelineSelection();
    },{automatic:true,limit:16}),...(chosen?[timingNudges()]:[]));
    const remove = action('删除镜头',()=>removeShot(shot),'small danger');remove.disabled=project.scenes.length===1;
    root.append(remove);
    if (project.captions.length) root.append(node('div','字幕','form-title subgroup'),
      project.captions_locked ? node('p','已校准 · 点选字幕片段可调时和改字') :
        action('清除字幕',()=>edit(()=>{project.captions=[];}),'small danger'));
    return;
  }
  const xy = canvasPosition(layer,local);
  const info = {text:'文字',shape:'图形',image:'图片'}[layer.type];
  if (layerLocked(shot,layer)) {root.append(node('h2',layer.name),node('p','此图层已锁定'));return;}
  root.append(field('图层名称 · ' + info,layer.name,v=>{layer.name=v || info;},{limit:100}));
  root.append(action('用 AI 修改此图层',()=>range.use(offset+layer.start,offset+layer.end,['layer:'+layer.id])));
  root.append(field('图层组',layer.group || '',v=>{layer.group=v;},{
    options:[['','独立图层'],...(shot.groups || []).filter(group=>!group.locked).map(group=>[group.id,group.name])]}),
    action(layer.hidden?'显示元素':'隐藏元素',()=>edit(()=>{layer.hidden=!layer.hidden;})));
  if (layer.type === 'text') {
    const text=overrideAt(layer,local,'text')||layer;
    if(layer.watermark) root.append(field('水印文字来源',layer.text_source||'custom',v=>{
      if (v==='shot_title'||v==='title_initial') layer.text_source=v;
      else {layer.text=layerText(layer,shot);delete layer.text_source;}
    },{options:[['custom','自定义文字'],['shot_title','跟随镜头标题'],['title_initial','跟随标题首字']],automatic:true}));
    root.append(field('文字内容',layerText(layer,shot,text===layer?undefined:text.text),v=>{
      text.text=v;
      if (text===layer) delete layer.text_source;
    },{type:'textarea',limit:1500,automatic:true}),
      pair(numeric('字号',layer.size,v=>{layer.size=v;},8,900,1),numeric('字重',layer.weight,v=>{layer.weight=v;},100,900,50)),
      field('字体',layer.font||'sans',v=>{layer.font=v;},{options:[['sans','黑体'],['serif','宋体']]}),
      field('对齐',layer.align,v=>{layer.align=v;},{options:[['left','左对齐'],['center','居中'],['right','右对齐']]}));
  }
  if (layer.type==='image')root.append(action('更换图片',()=>replaceImage(shot,layer)),
    field('图片适配',layer.fit||'contain',v=>{layer.fit=v;},{options:[['contain','显示整图'],['cover','填满画框']]}),
    numeric('图片垂直焦点（%）',layer.focus_y??50,v=>{layer.focus_y=v;},0,100,1));
  const geometry=overrideAt(layer,local,'shape')||layer, shape=geometry.shape||'rect';
  if(layer.type==='shape'){
    root.append(field('形状',shape,v=>{
      geometry.shape=v;
      if(geometry===layer&&layer.motion==='trace'&&!pathShapes.has(v))layer.motion='reveal';
    },{options:shapes.map(([key,name])=>[key,name])}));
    if(pathShapes.has(shape)){
      const stroke=overrideAt(layer,local,'stroke_width')||layer;
      root.append(numeric('线宽（%）',stroke.stroke_width??7,v=>{stroke.stroke_width=v;},1,24,1));
    }
    if(shape==='arc'){
      const start=overrideAt(layer,local,'arc_start')||layer;
      const sweep=overrideAt(layer,local,'arc_sweep')||layer;
      root.append(pair(numeric('起始角度',start.arc_start??-90,v=>{start.arc_start=v;},-360,360,1),
        numeric('扫过角度',sweep.arc_sweep??245,v=>{sweep.arc_sweep=v;},10,355,1)));
    }
  }
  const width=overrideAt(layer,local,'w')||layer,height=overrideAt(layer,local,'h')||layer;
  root.append(node('div','位置与尺寸','form-title subgroup'),
    pair(numeric('X',round(xy.x),v=>setCanvasPosition(layer,local,v,xy.y),-1920,3840,1),
      numeric('Y',round(xy.y),v=>setCanvasPosition(layer,local,xy.x,v),-1080,2160,1)),
    pair(numeric('宽',width.w,v=>{width.w=v;},layer.type==='shape'?1:4,3840,1),
      numeric('高',height.h,v=>{height.h=v;},layer.type==='shape'?1:4,2160,1)));
  if (layer.type !== 'image') root.append(pair(field('颜色',layer.color,v=>{layer.color=v;},{type:'color'}),
    ...(layer.type==='shape'&&shape==='rect' ? [numeric('圆角',layer.radius,v=>{layer.radius=v;},0,1080,1)] : [])));
  root.append(node('div','动画','form-title subgroup'),
    pair(numeric('透明度',layer.opacity??1,v=>{layer.opacity=v;},0,1),
      numeric('缩放比例',layer.scale??1,v=>{layer.scale=v;},.05,8)),
    field('入场动效',layer.motion,v=>{layer.motion=v;},{options:[
      ...motionOptions,...(pathShapes.has(shape)||layer.motion==='trace'?[['trace','路径描边']]:[])]}),
    ...(['slide','reveal'].includes(layer.motion)||['line','arrow'].includes(shape)?[field('动效方向',layer.motion_direction||'right',v=>{layer.motion_direction=v;},{
      options:[['right','向右'],['left','向左'],['up','向上'],['down','向下']]})]:[]),
    ...(layer.motion!=='none'?[field('速度曲线',layer.motion_ease||'out',v=>{layer.motion_ease=v;},{
      options:[['out','缓出'],['smooth','缓入缓出']]}),
      numeric('入场时长（秒）',layer.motion_duration??.42,v=>{layer.motion_duration=v;},.06,3)]:[]),
    pair(numeric('入点（秒）',layer.start,v=>{layer.start=v;if(layer.beat)layer.beat.basis='manual';
      layer.keys=layer.keys.filter(key=>key.t>=v);},0,layer.end-.02),
      numeric('出点（秒）',layer.end,v=>{layer.end=v;layer.keys=layer.keys.filter(key=>key.t<v);},layer.start+.02,shot.duration)),
    buttons(action('◇ 当前关键帧',()=>edit(()=>{
      writeKey(layer,local,xy.x,xy.y);
      const key=layer.keys.find(item=>Math.abs(item.t-local)<.012);
      if (key) {key.opacity=layer.opacity??1;key.scale=layer.scale??1;}
    })),
      action('删除当前帧',()=>edit(()=>{layer.keys=layer.keys.filter(key=>Math.abs(key.t-local)>.017);}))),
    node('div',layer.keys.length + ' 个位置关键帧','muted subgroup'),
    buttons(action('上移图层',()=>stepLayer(shot,layer,1)),action('下移图层',()=>stepLayer(shot,layer,-1)),
      action('删除元素',()=>removeLayer(shot,layer),'small danger')));
}
function validateTotal(newTotal) {
  if (project.audio.some(clip=>clip.end>newTotal) || project.captions.some(cue=>cue.end>newTotal)) {
    throw new Error('请先裁短超出新时长的音频或字幕');
  }
}
function resizeShot(shot,seconds,offset) {
  validateTotal(project.canvas_duration!=null
    ? Math.max(duration(project),round(offset+seconds)) : round(duration(project)-shot.duration+seconds));
  for (const layer of shot.layers) {
    layer.start=round(Math.min(layer.start,seconds-.02));
    layer.end=round(layer.end===shot.duration ? seconds : clamp(layer.end,layer.start+.02,seconds));
    layer.keys=layer.keys.filter(key=>key.t>=layer.start && key.t<layer.end);
  }
  shot.duration=seconds;
  time=Math.min(time,duration(project));
}
function shotLocked(shot) {
  return shot.locked || shot.groups?.some(group=>group.locked) || shot.layers.some(layer=>layer.locked);
}
function freezeShotPositions() {
  for (const {shot,start} of shotWindows(project)) shot.start=start;
}
function extendTimelineTo(end) {
  if(end<=duration(project))return;
  if(project.canvas_duration==null)freezeShotPositions();
  project.canvas_duration=end;
}
function placeShot(shot,start) {
  if(shotLocked(shot))throw Error('此镜头或其中的图层已锁定');
  const at=round(clamp(start,0,timelineLimits(project).seconds-shot.duration));
  if(at===shotStart(project,shot))return;
  const total=duration(project);
  freezeShotPositions();
  shot.start=at;
  project.canvas_duration=Math.max(total,round(at+shot.duration));
}
function removeShot(shot) {
  if (project.scenes.length <= 1) throw Error('请保留至少一个镜头');
  if (shotLocked(shot)) {
    throw Error('此镜头或其中的图层已锁定');
  }
  if (project.canvas_duration==null) validateTotal(round(duration(project)-shot.duration));
  removeTimelineItem(()=>{project.scenes=project.scenes.filter(item=>item!==shot);time=Math.min(time,duration(project));});
}
function removeTimelineItem(remove) {
  pause();
  clearSelection();
  edit(remove,true);
  publishTimelineSelection();
}
function removeLayer(shot,layer) {
  if (layerLocked(shot,layer)) throw Error('此图层已锁定');
  removeTimelineItem(()=>{shot.layers=shot.layers.filter(item=>item!==layer);});
}
function removeAudio(audio) {
  if (audio.locked) throw Error('此音轨已锁定');
  removeTimelineItem(()=>{project.audio=project.audio.filter(item=>item!==audio);});
}
function removeGroup(shot,group) {
  const members=new Set([group.id]);
  for(const item of shot.groups)if(members.has(item.parent))members.add(item.id);
  if (layerLocked(shot,{locked:group.locked,group:group.parent}) ||
      shot.groups.some(item=>members.has(item.id)&&item.locked) ||
      shot.layers.some(item=>members.has(item.group)&&item.locked)) {
    throw Error('此图层组中有锁定内容');
  }
  removeTimelineItem(()=>{
    shot.groups=shot.groups.filter(item=>!members.has(item.id));
    shot.layers=shot.layers.filter(item=>!members.has(item.group));
  });
}
function deleteSelection() {
  const {shot} = shotAt(project,time);
  const layer=byId(shot.layers,selected);
  if(layer){removeLayer(shot,layer);return;}
  if (!timelineSelection) return;
  const {kind,item} = timelineSelection;
  if (kind==='group'&&shot.groups?.includes(item)) removeGroup(shot,item);
  if (kind==='audio'&&project.audio.includes(item)) removeAudio(item);
  if (kind==='shot'&&project.scenes.includes(item)) removeShot(item);
  if (kind==='caption'&&project.captions.includes(item)) {
    removeTimelineItem(()=>{project.captions=project.captions.filter(cue=>cue!==item);});
  }
}
function stepLayer(shot,layer,step) {
  const i=shot.layers.indexOf(layer), j=i+step;
  if (j<0 || j>=shot.layers.length) return;
  edit(()=>{[shot.layers[i],shot.layers[j]]=[shot.layers[j],shot.layers[i]];});
}
async function exportVideo() {
  pause();render();
  await save();
  const button = $('export');
  button.disabled = true;
  try {
    const job = await api('export',{folder,project,id:projectId});
    button.textContent = '等待渲染…';
    let status=job;
    while (['queued','running'].includes(status.status)) {
      if (status.status==='running') {
        button.textContent = status.total ? '导出 ' + Math.round(status.frames/status.total*100) + '%' : '准备渲染…';
      }
      await new Promise(resolve=>setTimeout(resolve,900));
      status=await api('export/' + job.id);
    }
    const dialog = $('dialog');
    $('dialog-title').textContent = status.status === 'done' ? '草稿视频已导出' : '导出失败';
    const links = status.status === 'done' ? [[status.video,'下载 MP4'],[status.report,'渲染检查报告'],[status.captions,'下载 SRT']] : [[status.log,'查看导出日志']];
    $('dialog-body').replaceChildren(...links.filter(([href]) => href).map(([href,label]) => {
      const a = node('a',label);a.href=studioPath(href);if(href===status.log) a.target='_blank';return a;
    }));
    if (status.error) $('dialog-body').prepend(node('p',status.error));
    $('dialog-ok').textContent = '关闭';
    dialog.showModal();
  } finally {button.disabled = false;button.textContent = '↑ 导出视频';}
}
async function generateSpeech() {
  $('tts').disabled=true;
  try {
    const item = await api('speech',{folder,text:$('tts-text').value});setAsset(item);
    notify('配音已加入素材库，可在时间线所需位置插入');
  } finally {$('tts').disabled=!providers.tts;}
}

function listen(button,handler) {
  $(button).onclick = () => Promise.resolve().then(handler).catch(showActionError);
}
function setCopilot(open) {
  $('copilot').hidden = !open;
  $('copilot-toggle').setAttribute('aria-pressed', String(open));
  $('copilot-toggle').textContent = open ? '收起对话' : '对话副驾驶';
  document.querySelector('.workspace').classList.toggle('copilot-open', open);
  if (!open && copilotPreview) {pause();copilotPreview=null;if (project) render();}
  if (project && stage) resizeFrame();
}
function sendSelection(scope, prompt = '') {
  if ($('copilot').hidden || !projectId) return;
  sessionStorage.setItem(chatScopeKey(projectId),JSON.stringify({scope,prompt}));
  if (copilotReady) $('copilot-frame').contentWindow.postMessage({type:'studio-chat-scope',video:projectId},location.origin);
}
async function openCopilot(scope, prompt = '') {
  if (!projectId) return;
  await save();
  setCopilot(true);
  sendSelection(scope, prompt);
  const frame = $('copilot-frame');
  if (frame.dataset.video !== projectId) {
    copilotReady = false;
    frame.dataset.video = projectId;
    frame.src = studioPath('/?'+new URLSearchParams({video:projectId,embed:'editor'}));
  }
}
async function syncChatProject(selection) {
  const key = projectId;
  await save();
  const latest = await api('state?project='+encodeURIComponent(key));
  if (key !== projectId || latest.fingerprint === fingerprint) return;
  if (dirty || saving) throw Error('工程有正在保存的修改，请刷新后继续。');
  pause();
  const before = project;
  project = latest.project;fingerprint = latest.fingerprint;
  projects = latest.projects;assets = latest.assets;templates = latest.templates;
  time = clamp(time,0,Math.max(0,duration(project)-.001));
  activeAudio = '';timelineSelection = undefined;
  if(selection?.clip)restoreTimingSelection(selection);
  remember(before,true);changed();dirty = false;
  drawProjects();drawMedia();drawTemplates();render();saveStatus('已保存');
  publishTimelineSelection();
}
window.addEventListener('message',event=>{
  const frame = $('copilot-frame'), data = event.data;
  if (event.origin !== location.origin || event.source !== frame.contentWindow || data?.video !== projectId) return;
  if (data.type === 'studio-chat-ready') {
    copilotReady = true;
    if (sessionStorage.getItem(chatScopeKey(projectId))) frame.contentWindow.postMessage(
      {type:'studio-chat-scope',video:projectId},location.origin);
  } else if (data.type === 'studio-chat-save' && event.ports[0]) {
    const port = event.ports[0];
    save().then(()=>{
      if(data.video!==projectId)throw Error('编辑器已切换到另一条视频');
      const {shot}=shotAt(project,time);
      const track=shot.layers.some(layer=>layer.id===selected)?'layer:'+selected:'';
      port.postMessage({ok:true,frame:{time,track}});
    }).catch(error=>port.postMessage({error:error.message})).finally(()=>port.close());
  } else if (data.type === 'studio-chat-applied') {
    if (copilotPreview) seek(copilotPreview.time);
    syncChatProject(data.selection).then(()=>{
      const at=data.time??(data.selection?.clip?data.selection.start:undefined);
      if(data.video===projectId&&Number.isFinite(at))seek(at);
    }).catch(showActionError);
  } else if (data.type === 'studio-chat-motion' && data.asset?.kind==='动效') {
    setAsset(data.asset);
  } else if (data.type === 'studio-chat-preview' && !$('copilot').hidden) {
    pause();
    const candidate = data.project;
    copilotPreview = candidate?.scenes?.length && Number.isFinite(data.time) ? {
      project:candidate,time:clamp(data.time,0,Math.max(0,duration(candidate)-.001)),
    } : null;
    render();
  }
});
listen('copilot-toggle',()=> $('copilot').hidden ? openCopilot(range.selection()||timingScope()) : setCopilot(false));
listen('new-project',newProject);listen('save',save);listen('export',exportVideo);
listen('studio-signout', async () => {
  await save();
  await signOutStudio();
});
listen('add-shot',addShot);listen('add-text',()=>addLayer('text'));listen('add-shape',openShapePicker);
listen('add-watermark',addWatermark);listen('shared-background',sharedBackground);
listen('add-group',addGroup);
listen('layer-text',()=>addLayer('text'));
listen('play',togglePlay);
listen('prev',()=>scrubMonitor(stepFrame(copilotPreview?.time??time,-1),true));
listen('next',()=>scrubMonitor(stepFrame(copilotPreview?.time??time,1),true));
listen('snap',()=>{
  snapEnabled=!snapEnabled;
  $('snap').setAttribute('aria-pressed',String(snapEnabled));
});
listen('timeline-follow',()=>setTimelineFollow(!timelineFollow));
$('timecode').onchange=()=>{
  try{scrubMonitor(parseTimecode($('timecode').value),true);}
  catch(error){notify(error.message);}
  $('timecode').value=frameLabel(copilotPreview?.time??time);
};
$('timecode').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();event.target.blur();}};
const monitorScrub = $('monitor-scrub');
monitorScrub.addEventListener('pointerdown',event=>{
  if (project && event.button === 0 && playing) {pause();drawFrame();}
});
monitorScrub.addEventListener('input',()=>scrubMonitor(monitorScrub.valueAsNumber));
monitorScrub.addEventListener('change',()=>scrubMonitor(monitorScrub.valueAsNumber,true));
monitorScrub.addEventListener('pointercancel',()=>scrubMonitor(monitorScrub.valueAsNumber,true));
function scrubKeydown(event) {
  if (!project) return;
  const at = copilotPreview?.time ?? time;
  const total = duration(copilotPreview?.project||range.project()||project);
  const previous = event.shiftKey ? at-1 : stepFrame(at,-1), next = event.shiftKey ? at+1 : stepFrame(at,1);
  const targets = {ArrowLeft:previous,ArrowDown:previous,ArrowRight:next,ArrowUp:next,Home:0,End:total};
  if (event.code !== 'Space'&&!Object.hasOwn(targets,event.key)) return;
  event.preventDefault();event.stopPropagation();
  if (event.code === 'Space') togglePlay();
  else scrubMonitor(targets[event.key],true);
}
monitorScrub.addEventListener('keydown',scrubKeydown);
listen('undo',()=>history(undo,redo));listen('redo',()=>history(redo,undo));
listen('upload',()=>$('file').click());listen('save-template',()=>saveTemplate(project));listen('generate',generate);listen('tts',generateSpeech);
listen('upload-directory',async()=>{
  const target=folder, selection=await chooseAssetDirectory();
  if(selection){
    notify(`正在导入 ${selection.files.length} 个素材…`);
    await upload(selection.files,target,selection.skipped);
  }
});
listen('new-markdown-template',openMarkdownTemplate);
listen('wan-generate',()=>generateWan());
$('projects').onchange = async event => {
  const next = event.target.value;
  try {await save();await load(next);} catch(error){drawProjects();showActionError(error);}
};
$('ratio').onchange = event => edit(()=>{project.ratio=event.target.value;});
$('search').oninput=drawMedia;$('prompt').oninput=mentionList;$('zoom').oninput=drawTimeline;$('generation-mode').onchange=drawDraft;
$('media-directory').onchange=drawMedia;
$('prompt').onkeydown=event=>{if(event.key==='Escape') $('mentions').hidden=true;};
$('file').onchange=async event=>{
  try {await upload([...event.target.files]);}catch(error){notify(error.message);}finally{event.target.value='';}
};
for (const button of document.querySelectorAll('[data-tab]')) button.onclick=()=>showTab(button.dataset.tab);
for (const button of document.querySelectorAll('[data-kind]')) button.onclick=()=>{
  mediaKind=button.dataset.kind;
  for (const item of document.querySelectorAll('[data-kind]')) item.setAttribute('aria-pressed',String(item===button));
  drawMedia();
};
$('frame').addEventListener('pointerdown',stageDrag);
$('frame').addEventListener('dblclick',event=>stageDoubleClick(event).catch(error=>notify(error.message)));
$('timeline-scroll').addEventListener('scroll',()=>{scrollOffset=$('timeline-scroll').scrollLeft;});
$('timeline-scroll').addEventListener('wheel',event=>{
  if (Math.abs(event.deltaX)>Math.abs(event.deltaY)||event.shiftKey&&event.deltaY) setTimelineFollow(false);
},{passive:true});
$('timeline-scroll').addEventListener('pointerdown',event=>{
  if(event.button!==0||range.active()||!project||event.target.closest('.clip,.track-label,.ruler'))return;
  const lane=event.target.closest('.track-body');
  if(!lane)return;
  clearSelection();publishTimelineSelection();
  scrubTimeline(event,frameTime((event.clientX-lane.getBoundingClientRect().left)/px()));
},true);
new ResizeObserver(()=>{if(project){resizeFrame();if(!timelineDragging)drawTimeline();}}).observe($('stage-wrap'));
document.addEventListener('keydown',event=>{
  if (event.ctrlKey && event.key.toLowerCase()==='s') {
    event.preventDefault();
    if(event.target.dataset?.autoSave)event.target.blur();
    save().catch(showActionError);
    return;
  }
  const focus=event.target;
  if(!(focus instanceof Element))return;
  const editing=focus.isContentEditable||focus.closest('input,textarea,select,[role="textbox"],dialog');
  if(project&&!editing&&!timelineDragging&&!range.active()&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&
    focus.closest('#timeline-scroll')&&['ArrowLeft','ArrowRight'].includes(event.key)){
    event.preventDefault();
    const direction=event.key==='ArrowLeft'?-1:1;
    try{
      if(!nudgeTiming(direction*(event.shiftKey?1:1/30)))seek(event.shiftKey?time+direction:stepFrame(time,direction));
    }catch(error){showActionError(error);}
    return;
  }
  if (event.key==='Delete'&&!event.defaultPrevented&&!event.isComposing&&!event.repeat&&
    !event.ctrlKey&&!event.altKey&&!event.metaKey&&!event.shiftKey&&project&&!copilotPreview&&!range.project()&&
    !(range.active()&&focus.closest('#timeline-scroll'))&&
    !editing&&focus.closest('#frame,#layer-tree,#timeline-scroll')) {
    event.preventDefault();
    try {deleteSelection();} catch(error) {showActionError(error);}
    return;
  }
  if (event.target.closest('input,textarea,select,button,dialog') || !project) return;
  if (event.code==='Space') {event.preventDefault();togglePlay();}
  if (event.ctrlKey && event.key.toLowerCase()==='z') {event.preventDefault();event.shiftKey ? history(redo,undo) : history(undo,redo);}
});
const range = rangeController({
  get:()=>({project,id:projectId,version:revision,folder,audioName,frameEdit:providers.frame_edit}), api, report:notify,
  apply:output=>edit(()=>{project=output;}), preview:()=>{if(stage)drawFrame();},
  chat:(scope,prompt)=>openCopilot(scope,prompt).catch(showActionError),
  changed:scope=>sendSelection(scope||timingScope()),
  format:timeLabel, pixels:px, seek
});
$('back-chat').onclick=async event=>{
  event.preventDefault();
  try {await save();location.assign($('back-chat').href);} catch(error){showActionError(error);}
};
listen('edit-control',editControl);
listen('video-history',async()=>{
  await save();
  if(!projectId)return;
  await showVideoHistory(api,{id:projectId,canEdit:teamSpace?.can_edit!==false,
    confirm:(title,fields,choices={})=>inputDialog(title,fields,choices.confirm,choices.description),
    onOpen:async key=>{const url=new URL(location.href);url.searchParams.set('project',key);
      window.history.replaceState(null,'',url);await load(key);}});
});
window.addEventListener('beforeunload',event=>{
  if(dirty||(canvasText&&canvasText.originalText!==canvasText.input.value)){event.preventDefault();event.returnValue='';}
});
const params = new URLSearchParams(location.search);
load(params.get('project')).then(async()=>{
  if (params.has('project')) showTab('layers');
  if (params.has('t') && Number.isFinite(Number(params.get('t')))) seek(Number(params.get('t')));
  if (params.has('imported')) {
    const mode=params.get('imported');
    notify(mode==='snapshot' ? '已恢复原工程的可编辑图层和音轨' : '视频工程已创建');
    if(mode==='recreated')api('production?id='+encodeURIComponent(projectId)).then(({state})=>{
      if(state?.import_notes?.length)notify(state.import_notes.join(' '));
    }).catch(showActionError);
    params.delete('imported');
    window.history.replaceState(null,'','?' + params);
  }
  if(params.has('copilot')){
    await openCopilot();
    params.delete('copilot');
    window.history.replaceState(null,'','?' + params);
  }
}).catch(error=>notify(error.message));
