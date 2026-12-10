import {duration, makeStage, paint, shotStart} from './scene.js';
import {recreateVideo,videoEditorURL} from './video-import.js';
import {chatScopeKey,checkStudioSession,newId,setStudioAccount,signOutStudio,studioCsrf,studioFetch,studioPath} from './web-paths.js';
import {mountTemplateBuilder,templateLibraryChanged,templateThumbnail,watchTemplateLibrary} from './template-builder.js';
import {assetLibrary,invitations,shareAsset,shareProject,showVideoHistory,switchSpace,teamMembers} from './collaboration-ui.js';
import {assetFolders,assetInFolder,assetKinds,chooseAssetDirectory,uploadAsset} from './asset-library.js';
import {ApprovalCard,SelectionCard,DynamicForm,AudioPlayer,VideoPreview,ProgressBar as paintProgress,element as el} from './components/generative-ui.js';

const $ = id => document.getElementById(id);
const editorSession = window.parent !== window && new URLSearchParams(location.search).get('embed') === 'editor';
const chatChannel = editorSession ? 'editor' : 'main';
document.body.classList.toggle('editor-session', editorSession);
const intake = ['template','materials','brief'];
const steps = [...intake,'script','audio','timing','storyboard','roles','edit'];
const labels = ['模板风格','材料用途','课程需求','口播稿','配音试听','校时与切镜','文字分镜','素材','视频预览'];
const manualEdits = {'save-script':'保存口播稿修改','save-captions':'保存字幕修改'};
const clarificationKinds = new Set(['input-choice','visual-targets','voice-choice']);
let folders=[], folder='taoke', video='', project=null, state=null, assets=[], templates=[], providers={};
let voiceOptions=[];
let view='chat', busy=false, uploadTo=null, toastTimeout, pollTimeout, jobStatus, dockOpen=false, previewTime=0;
let utterance=null;
let creatingChat=false, chatProgress='', stopChatWatch, navRevision=0;
const chatDrafts=new Map(), outgoing=new Map(), videoJobs=new Map();
const composerUploadViews=new WeakMap();
const episodeDrafts=new Map();
const libraryFilters=new Map();
let videoLibrary;
let uploadLimit, videoRecreationLimit;
let space={id:'',can_edit:true}, teams=[], editor=null, lastChange=null;
let voiceSample, voiceSampleRequest=0;

function report(message){
  $('alert').textContent=message;$('alert').hidden=false;
  clearTimeout(toastTimeout);toastTimeout=setTimeout(()=>$('alert').hidden=true,6400);
}
function btn(text, run, cls=''){
  const button=el('button',text,cls);button.type='button';
  button.onclick=()=>Promise.resolve().then(run).catch(error=>report(error.message));
  return button;
}
function primary(text,run){return btn(text,run,'primary');}
function group(...children){const box=el('div',undefined,'actions');box.append(...children.filter(Boolean));return box;}
function link(text,href,cls=''){const a=el('a',text,cls);a.href=studioPath(href);return a;}
function field(title,input){const label=el('label');label.append(el('span',title),input);return label;}
function input(value='',type='text'){const item=el('input');item.type=type;item.value=value;return item;}
function textarea(value='',rows=4){const item=el('textarea');item.rows=rows;item.value=value;return item;}
function sendOnEnter(input,send){
  let composing=false;
  input.setAttribute('enterkeyhint','send');
  send.setAttribute('aria-keyshortcuts','Enter');
  input.addEventListener('compositionstart',()=>{composing=true;});
  input.addEventListener('compositionend',()=>{composing=false;});
  input.addEventListener('keydown',event=>{
    if(event.defaultPrevented||event.key!=='Enter'||event.shiftKey||event.altKey||event.ctrlKey||event.metaKey||
      composing||event.isComposing||event.keyCode===229)return;
    event.preventDefault();
    if(!event.repeat&&!send.disabled)send.click();
  });
}
function select(items,value=''){
  const item=el('select');
  for(const [key,label] of items)item.append(new Option(label,key));
  item.value=value&&items.some(([key])=>key===value)?value:items[0]?.[0]||'';
  return item;
}
function block(title,...children){
  return ApprovalCard({title,content:children});
}
function audio(item){
  return AudioPlayer({src:studioPath(item.url)});
}
function captionFields(cue,label='字幕'){
  const row=el('div',undefined,'cue');
  const start=input(cue.start,'number'),end=input(cue.end,'number'),text=input(cue.text);
  start.step=end.step='.001';
  start.min=end.min='0';
  text.maxLength=500;
  row.append(field('入点',start),field('出点',end),field(label,text));
  return {row,start,end,text,read:()=>({start:start.valueAsNumber,end:end.valueAsNumber,text:text.value})};
}
function buttonDialog(title, fields, {description='',confirm='确定',destructive=false}={}){
  return new Promise(resolve=>{
    const dialog=$('dialog');$('dialog-title').textContent=title;
    const submit=dialog.querySelector('button[value=ok]');
    submit.textContent=confirm;submit.className=destructive?'danger':'primary';
    $('dialog-fields').replaceChildren(...(description?[el('p',description)]:[]),
      ...fields.map(([name,item])=>field(name,item)));
    dialog.returnValue='';
    dialog.addEventListener('close',()=>resolve(dialog.returnValue==='ok'?fields.map(([,item])=>item.value):null),{once:true});
    dialog.showModal();
    if(destructive)dialog.querySelector('button[value=cancel]').focus();
  });
}
async function api(endpoint,body){
  const r=await studioFetch(studioPath('/api/'+endpoint),body===undefined?undefined:{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)
  });
  const data=await r.json();
  if(!r.ok)throw Error(data.error||'请求失败');
  return data;
}
async function bootstrap(){
  const data=await api('workspace');folders=data.folders;providers=data.providers;
  voiceOptions=data.voices||[];
  uploadLimit=data.upload_limit;videoRecreationLimit=data.video_recreation_limit;
  space=data.space||{id:'',can_edit:true};
  setStudioAccount(data.account);
  drawAccount(data.account);
  if(data.account&&!editorSession){
    const details=await api('teams');teams=details.teams;drawWorkspaces(details.invitations.length);
  }
  $('new-folder').hidden=!space.can_edit;
  document.body.classList.toggle('team-read-only',!space.can_edit);
}
function drawWorkspaces(pending){
  const root=$('workspace-controls');root.hidden=false;
  const picker=select([['','我的工作区'],...teams.map(team=>[team.id,team.name])],space.id);
  picker.setAttribute('aria-label','切换工作区');picker.onchange=()=>switchSpace(picker.value);
  root.replaceChildren(picker,group(btn('＋ 新建团队',async()=>{
    const values=await buttonDialog('新建团队',[['团队名称',input()]],{confirm:'创建团队'});
    if(values)switchSpace((await api('team-new',{name:values[0]})).id);
  })),group(btn('团队邀请'+(pending?' · '+pending:''),()=>invitations(api,report)),
    space.id?btn('成员',()=>teamMembers(api,space,buttonDialog)):null),
    btn(space.id?'团队资产库':'我的资产库',openSpaceAssets));
}
function openSpaceAssets(){
  return assetLibrary(api,space,teams,buttonDialog,
    space.id?null:feedback=>importAssetDirectory('taoke',feedback));
}
function drawAccount(account){
  const panel = $('studio-account');
  panel.hidden = !account || editorSession;
  if (panel.hidden) return;
  const name = el('strong', account.name);
  const signout = btn('退出 Studio', signOutStudio);
  const members = account.role === 'admin' ? btn('企业成员', showMembers) : null;
  panel.replaceChildren(name, ...(account.tenant ? [el('small', account.tenant)] : []), group(members, signout));
}
async function showMembers(){
  const {members} = await api('auth/members');
  const labels = {admin:'管理员', manager:'分级管理员', student:'学员'};
  $('studio-member-list').replaceChildren(...members.map(member => {
    const status = member.active ? labels[member.role] : '已停用';
    return el('li', member.name + ' · ' + status);
  }));
  $('studio-members').showModal();
}
function videoUploadHint(){
  return uploadLimit&&videoRecreationLimit
    ? `MP4 / WebM · 单文件 ${uploadLimit / 1024 ** 2} MB · 普通视频复刻最多 ${videoRecreationLimit / 60} 分钟`
    : '支持 MP4 / WebM 视频';
}
async function getLibrary(){
  const current=folder;
  const data=await api('folder?id='+encodeURIComponent(current));
  if(current===folder){assets=data.assets;templates=data.templates;}
}
function currentFolder(){return folders.find(item=>item.id===folder);}
function labelFor(stage){return labels[steps.indexOf(stage)]||'视频';}
function media(kind){return assets.filter(item=>item.kind===kind);}
function getAsset(id){return assets.find(item=>item.id===id);}
function editorURL(t){return studioPath('/editor?'+new URLSearchParams({project:video,...(t!=null?{t}: {})}));}
function chatQuery(id){return new URLSearchParams({id,chat_channel:chatChannel});}
function readProduction(id){return api('production?'+chatQuery(id));}
function composerDraft(){
  const key=video||'new:'+folder;
  if(!chatDrafts.has(key))chatDrafts.set(key,{text:'',refs:[],ratio:'16:9'});
  return chatDrafts.get(key);
}
function appliedTemplate(){
  if(state?.stage==='template'&&state.guided_course?.template_confirmed===false)return null;
  const id=video?state?.template:composerDraft().template;
  return templates.find(item=>item.id===id);
}
function chatBusy(){
  return creatingChat||!!video&&(outgoing.has(video)||chatProgress===video);
}
function scrollThread(){
  const thread=$('conversation-scroll');
  thread.scrollTop=thread.scrollHeight;
}
function drawChatReply(){
  const thread=$('conversation-scroll');
  const top=thread.scrollTop;
  const following=thread.scrollHeight-thread.clientHeight-top<48;
  draw();
  thread.scrollTop=following?thread.scrollHeight:top;
}
function setLocation(){
  stopVoiceSample();
  const url=new URL(location.href);
  const template=!video&&view==='chat'?composerDraft().template:null;
  if(video)url.searchParams.set('video',video);
  else url.searchParams.delete('video');
  if(!video&&(template||folder!=='taoke'))url.searchParams.set('folder',folder);
  else url.searchParams.delete('folder');
  if(template)url.searchParams.set('template',template);
  else url.searchParams.delete('template');
  if(view==='videos'||view==='deleted')url.searchParams.set('view',view);
  else url.searchParams.delete('view');
  history.replaceState(null,'',url);
}
function updateVideoList(){
  const current=currentFolder();
  if(!current||!video||!project)return;
  const values={id:video,name:project.name,stage:state?.stage||'edit',change:lastChange};
  const existing=current.videos.find(item=>item.id===video);
  if(existing)Object.assign(existing,values);else current.videos.unshift(values);
}
async function showLibrary(name){
  if(busy)return;
  navRevision++;
  stopObservingChat();
  view=name;dockOpen=false;showProductionProgress(null);draw();
  await getLibrary();
  if(view===name)draw();
}

function showProductionProgress(progress,error=''){
  const card=$('production-progress');
  if(!progress&&!error){
    card.hidden=true;card.replaceChildren();
    delete card.dataset.signature;delete card.dataset.status;
    return;
  }
  const status=error?'failed':progress.status||'running';
  const done=status==='done', step=progress?.step||0;
  paintProgress(card,{
    label:error?'处理失败':progress.detail||progress.title,
    status,value:done?1:step,total:done?1:(step?progress.total:0),error,
  });
}
function finishChatProgress(reply){
  if(!reply||reply.artifact?.job){showProductionProgress(null);return;}
  if(space.can_edit&&clarificationKinds.has(reply.artifact?.kind)){showProductionProgress(null);return;}
  if(reply.error){showProductionProgress({status:'failed',detail:'处理失败'});return;}
  const waiting=reply.pending||clarificationKinds.has(reply.artifact?.kind);
  showProductionProgress(waiting?{status:'waiting',detail:'等待你的回复'}:{status:'done',detail:'处理完成'});
}
function lockProduction(progress,{reveal=true}={}){
  busy=true;
  const content=$('content'), focused=document.activeElement;
  const controls=[...$('main').querySelectorAll('button:enabled,input:enabled,select:enabled,textarea:enabled')];
  for(const control of controls)control.disabled=true;
  content.setAttribute('aria-busy','true');
  showProductionProgress(progress);
  if(reveal)$('production-progress').scrollIntoView({block:'nearest'});
  return restoreFocus=>{
    for(const control of controls)control.disabled=false;
    content.removeAttribute('aria-busy');
    busy=false;
    if(restoreFocus&&controls.includes(focused))focused.focus({preventScroll:true});
  };
}
function watchProduction(id,onIdle){
  let cancelled=false,timer;
  const poll=async()=>{
    if(cancelled||video!==id)return;
    try{
      const {progress}=await api('production-progress?'+chatQuery(id));
      if(cancelled||video!==id)return;
      if(progress)showProductionProgress(progress);
      else if(onIdle&&await onIdle())return;
    }catch{
      // Keep the last observed phase while the workbench connection reconnects.
    }
    if(!cancelled)timer=setTimeout(poll,550);
  };
  poll();
  return ()=>{cancelled=true;clearTimeout(timer);};
}
function resumeProduction(progress){
  const id=video, version=state.version;
  const unlock=lockProduction(progress);
  watchProduction(id,async()=>{
    const current=await readProduction(id);
    if(current.progress){showProductionProgress(current.progress);return false;}
    const drafts=current.state?.drafts;
    if((drafts?.audio?.asset&&!getAsset(drafts.audio.asset)) ||
      drafts?.roles?.media?.placements.some(item=>item?.status==='stored'&&!getAsset(item.asset))) await getLibrary();
    state=current.state;project=current.project;
    updateVideoList();
    unlock();
    if(state.version===version)showProductionProgress(null,'后台任务未完成，可以重新操作。');
    else showProductionProgress({status:'done',detail:'处理完成'});
    draw();
    if(state.preview)trackJob(state.preview);
    return true;
  });
}
function stopObservingChat(){
  stopChatWatch?.();
  stopChatWatch=undefined;
  chatProgress='';
}
function observeChat(progress){
  stopObservingChat();
  const target=video;
  if(!target||view!=='chat')return;
  chatProgress=target;
  const requestId=progress.request_id||outgoing.get(target)?.id||state?.messages?.findLast(line=>line.role==='user'&&!line.note)?.id;
  showProductionProgress(progress);
  stopChatWatch=watchProduction(target,async()=>{
    if(outgoing.has(target))return false;
    const fresh=await readProduction(target);
    if(video!==target||view!=='chat')return true;
    if(fresh.progress){showProductionProgress(fresh.progress);return false;}
    chatProgress='';
    state=fresh.state;project=fresh.project;
    updateVideoList();
    finishChatProgress(state.messages?.findLast(line=>line.role==='assistant'&&line.reply_to===requestId));
    drawChatReply();
    if(state.preview)trackJob(state.preview);
    return true;
  });
}

function navigation(){
  const library=$('video-library-link');
  const editorLink=document.querySelector('.sidebar-shortcuts .editor-link');
  editorLink.href=studioPath('/editor');
  library.href=studioPath('/?'+new URLSearchParams({view:'videos',folder}));
  if(view==='videos')library.setAttribute('aria-current','page');
  else library.removeAttribute('aria-current');
  const root=$('tree');root.replaceChildren();
  for(const item of folders){
    const section=el('section',undefined,'folder'), active=item.id===folder;
    const title=btn((active?'▾ ':'▸ ')+item.name,()=>item.videos.length?openVideo(item.videos[0].id):openFolder(item.id),'folder-heading');
    title.setAttribute('aria-expanded',String(active));section.append(title);
    if(active){
      section.append(btn('资产库',()=>showLibrary('media'),'child'+(view==='media'?' active':'')),
        btn('模板库',()=>showLibrary('templates'),'child'+(view==='templates'?' active':'')));
      if(space.can_edit)section.append(btn('＋ 新建对话',()=>openNewChat(),
        'child'+(!video&&view==='chat'?' active':'')));
      if(item.deleted?.length||view==='deleted')section.append(btn('最近删除',()=>openFolder(item.id,'deleted'),
        'child'+(view==='deleted'?' active':'')));
      for(const itemVideo of item.videos){
        const row=el('div',undefined,'child conversation-row');
        const current=view==='chat'&&video===itemVideo.id;
        const open=btn('◦ '+itemVideo.name,()=>openVideo(itemVideo.id),'conversation-link'+(current?' active':''));
        open.title=itemVideo.name;
        if(current)open.setAttribute('aria-current','page');
        const remove=btn('删除',()=>deleteConversation(itemVideo),'conversation-delete');
        remove.setAttribute('aria-label','删除对话 '+itemVideo.name);
        if(space.id&&itemVideo.change?.actor)open.title+=' · 最后修改 '+itemVideo.change.actor;
        row.append(open);if(space.can_edit)row.append(remove);section.append(row);
      }
    }
    root.append(section);
  }
}
function openNewChat(refs=[],template=null){
  if(busy)return;
  if(editorSession){
    const params=new URLSearchParams({folder});
    if(template)params.set('template',template.id);
    window.parent.location.assign(studioPath('/?'+params));
    return;
  }
  navRevision++;
  clearTimeout(pollTimeout);stopObservingChat();
  video='';state=project=null;jobStatus=null;view='chat';dockOpen=false;
  chatDrafts.set('new:'+folder,{text:'',refs,ratio:template?.ratio||'16:9',template:template?.id});
  showProductionProgress(null);setLocation();draw();
  if(template)$('composer-host').querySelector('textarea')?.focus({preventScroll:true});
}
async function openFolder(id,destination='chat'){
  if(busy)return;
  navRevision++;
  stopObservingChat();
  showProductionProgress(null);
  folder=id;video='';state=project=null;view=destination;jobStatus=null;dockOpen=false;
  setLocation();clearTimeout(pollTimeout);await getLibrary();draw();
}
async function deleteConversation(item){
  if(busy)return;
  if(!await buttonDialog('删除对话「'+item.name+'」？',[],{description:'可以在「最近删除」恢复对话和时间线。',
    confirm:'删除对话',destructive:true}))return;
  await moveConversation(item,true);
}
async function moveConversation(item,deleting){
  if(busy)return;
  const listing=currentFolder();
  busy=true;
  try{
    await api(deleting?'conversation-delete':'conversation-restore',{folder:listing.id,id:item.id});
    const from=deleting?'videos':'deleted', to=deleting?'deleted':'videos';
    listing[from]=(listing[from]||[]).filter(row=>row.id!==item.id);
    listing[to]=[item,...(listing[to]||[]).filter(row=>row.id!==item.id)];
    if(deleting)chatDrafts.delete(item.id);
  }finally{busy=false;}
  if(deleting&&video===item.id)openNewChat();
  else if(view==='videos')await openVideoLibrary();
  else draw();
  report(deleting?'对话已移到最近删除':'对话已恢复');
}
function receiveSelection(id){
  if(!editorSession)return false;
  const handoff=sessionStorage.getItem(chatScopeKey(id));
  if(!handoff)return false;
  sessionStorage.removeItem(chatScopeKey(id));
  try {
    const {scope,prompt}=JSON.parse(handoff);
    const draft=composerDraft();
    if(scope)draft.scope=scope;else delete draft.scope;
    if(prompt)draft.text=prompt;
    return true;
  }catch{report('没有读取到时间线选区，请重新选择');return false;}
}
function editorMessage(type, details={}){
  if(editorSession)window.parent.postMessage({type,video,...details},location.origin);
}
function saveEditor(){
  if(!editorSession)return Promise.resolve();
  return new Promise((resolve,reject)=>{
    const channel=new MessageChannel();
    const timeout=setTimeout(()=>{channel.port1.close();reject(Error('编辑器未返回保存状态'));},10000);
    channel.port1.onmessage=({data})=>{
      clearTimeout(timeout);channel.port1.close();
      if(data.ok)resolve(data.frame);else reject(Error(data.error||'编辑器保存失败'));
    };
    window.parent.postMessage({type:'studio-chat-save',video},location.origin,[channel.port2]);
  });
}
window.addEventListener('message',event=>{
  if(!editorSession||event.origin!==location.origin||event.source!==window.parent||
      event.data?.type!=='studio-chat-scope'||event.data.video!==video)return;
  if(receiveSelection(video)){draw();scrollThread();}
});
async function openVideo(id){
  if(busy)return;
  const ticket=++navRevision;
  stopObservingChat();
  clearTimeout(pollTimeout);
  const data=await readProduction(id);
  if(ticket!==navRevision)return;
  folder=data.folder;video=id;state=data.state;project=data.project;view='chat';
  editor=data.editor;lastChange=data.change;
  dockOpen=false;previewTime=0;jobStatus=null;
  setLocation();await getLibrary();
  if(ticket!==navRevision)return;
  const handoff=receiveSelection(id);
  showProductionProgress(null);
  if(data.progress?.channel==='chat'||outgoing.has(id))observeChat(data.progress||initialChatProgress());
  draw();scrollThread();loadOlderVideos();
  if(handoff)$('composer-host').querySelector('textarea')?.focus({preventScroll:true});
  editorMessage('studio-chat-ready');
  if(data.progress&&data.progress.channel!=='chat')resumeProduction(data.progress);
  else if(state?.preview)trackJob(state.preview);
}
function controls(heading){
  const root=$('header-actions');root.replaceChildren();$('crumb').textContent=currentFolder()?.name+(heading?' / '+heading:'');
  if(editorSession){
    $('crumb').textContent='剪辑对话';
    if(video&&state?.messages)root.append(btn('记忆',showMemory,'chip'),btn('历史版本',()=>openHistory(),'chip'));
    return;
  }
  if(video&&state?.messages&&view==='chat')root.append(btn('记忆',showMemory,'chip'));
  if(video&&view==='chat'){
    if(space.id&&lastChange?.actor)root.append(el('small','最后修改 '+lastChange.actor+' · '+formatDate(lastChange.saved),'workspace-author'));
    if(space.id&&editor?.name)root.append(el('small',editor.name+' 正在编辑','workspace-author'));
    root.append(btn('历史版本',()=>openHistory(),'chip'));
    if(!space.id&&teams.some(team=>team.role!=='reviewer')&&(!state||state.stage==='edit')){
      root.append(btn('复制到团队项目',()=>shareProject(api,buttonDialog,video,teams),'chip'));
    }
  }
  if(video&&(!state||state.stage==='edit')){
    if(jobStatus?.status==='done')root.append(btn('✧ AI 修改',()=>{dockOpen=!dockOpen;drawDock();}));
    root.append(link('打开时间线',editorURL(previewTime)));
  }
}
function formatDate(value){return value?new Date(value).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'';}
function openHistory(line={},query=''){
  const inherited=!!line.history_video&&line.history_video!==video;
  return showVideoHistory(api,{id:line.history_video||video,before:line.before_version,after:line.after_version,
    message:line.id,inherited,query,chatChannel,canEdit:space.can_edit,confirm:buttonDialog,onOpen:async id=>{
      if(editorSession&&id!==video){window.parent.location.assign(studioPath('/editor?project='+id));return;}
      await bootstrap();await openVideo(id);editorMessage('studio-chat-applied',{time:previewTime});
    }});
}
async function addTeamNote(value,scope){
  const text=value.trim(), target=video;
  if(!target||!text)throw Error('请填写要留给团队的意见');
  const draft=composerDraft();
  await api('chat-note',{id:target,chat_channel:chatChannel,request_id:newId(),text,at:previewTime,
    ...(scope?{start:scope.start,end:scope.end}:{})});
  if(video!==target)return;
  draft.text='';
  const current=await readProduction(target);
  if(video===target){state=current.state;project=current.project;lastChange=current.change;draw();scrollThread();}
}
async function liveTeamConversation(){
  if(!space.id||!video||view!=='chat'||busy||chatBusy()||document.hidden)return;
  if(document.activeElement?.closest('#composer-host, dialog, .course-review, .inline-artifact-editor'))return;
  const target=video, current=await readProduction(target).catch(()=>null);
  if(!current||target!==video||view!=='chat'||busy||chatBusy())return;
  if(current.state?.messages?.length!==state?.messages?.length||current.change?.number!==lastChange?.number){
    state=current.state;project=current.project;lastChange=current.change;editor=current.editor;updateVideoList();draw();
  }
}

async function openVideoLibrary(){
  if(busy)return;
  const ticket=++navRevision;
  stopObservingChat();clearTimeout(pollTimeout);
  video='';state=project=null;jobStatus=null;dockOpen=false;view='videos';
  videoLibrary=null;showProductionProgress(null);setLocation();draw();
  try{
    const data=await api('video-library');
    if(ticket===navRevision)videoLibrary=data;
  }catch(error){
    if(ticket===navRevision)videoLibrary={error:error.message};
  }
  if(ticket===navRevision)draw();
}

function videoLength(seconds){
  const whole=Math.round(seconds);
  return Math.floor(whole/60)+':'+String(whole%60).padStart(2,'0');
}

function drawVideoLibrary(root){
  root.append(el('h1','视频库','video-library-title'));
  if(!videoLibrary){root.append(block('正在读取视频'));return;}
  if(videoLibrary.error){root.append(block('读取视频失败',el('p',videoLibrary.error),btn('重试',openVideoLibrary)));return;}
  const destination=folder;
  if(!episodeDrafts.has(destination))episodeDrafts.set(destination,{name:'',sections:[],saving:false,uploading:false,error:''});
  const draft=episodeDrafts.get(destination), {videos,max_sections:limit}=videoLibrary;
  const name=input(draft.name), search=input('','search'), selected=el('ol',undefined,'episode-sections');
  const status=select([['all','全部视频'],['draft','未渲染'],['done','已渲染']]);
  const list=el('div',undefined,'episode-library-list');
  name.maxLength=100;name.placeholder='例如 管理六字真经 · 整集';
  search.placeholder='搜索视频或项目';search.setAttribute('aria-label','搜索视频或项目');
  status.setAttribute('aria-label','渲染状态');
  const sources=block('工作台视频',group(search,status),list);
  const count=el('small',undefined,'episode-count'), notice=el('p',undefined,'episode-notice');
  notice.setAttribute('role','status');
  const uploadInput=el('input');uploadInput.type='file';uploadInput.accept='.mp4,.webm';uploadInput.multiple=true;uploadInput.hidden=true;
  const upload=btn('导入视频文件',()=>uploadInput.click());
  const drop=el('div',undefined,'episode-drop');drop.append(upload,el('small','可拖入工作台视频、MP4 或 WebM'));
  const save=btn('保存整集草稿',()=>createEpisode(false));
  const render=primary('拼接并渲染',()=>createEpisode(true));
  const form=block('拼接整集',field('整集名称',name),count,selected,drop,notice,group(save,render),uploadInput);
  const board=el('div',undefined,'episode-board');board.append(sources,form);root.append(board);
  const dragVideo='application/x-studio-video';

  function add(section){
    if(draft.saving||draft.sections.length>=limit||draft.sections.some(row=>row.id===section.id))return;
    draft.sections.push(section);draft.error='';
    if(form.isConnected)refresh();
  }
  function addProject(item){if(!draft.uploading)add({kind:'project',id:item.id,name:item.name,seconds:item.seconds});}
  function showSources(){
    const query=search.value.trim().toLowerCase(), chosen=new Set(draft.sections.map(row=>row.id));
    const labels={draft:'未渲染',done:'已渲染',failed:'渲染失败',queued:'等待渲染',running:'渲染中'};
    const matches=videos.filter(item=>(item.name+' '+item.folder_name).toLowerCase().includes(query)&&
      (status.value==='all'||item.status===status.value||status.value==='draft'&&item.status==='failed'));
    list.replaceChildren(...matches.map(item=>{
      const row=el('article',undefined,'episode-source');
      const text=el('div',undefined,'episode-source-info');
      const details=[item.folder_name,videoLength(item.seconds),item.ratio,item.kind==='episode'?'整集':'',labels[item.status]];
      text.append(el('strong',item.name),el('small',details.filter(Boolean).join(' · ')));
      if(item.cover){
        const img=el('img');img.src=studioPath(item.cover);img.alt='';img.loading='lazy';row.append(img);
      }
      const already=chosen.has(item.id);
      const use=btn(already?'已添加':'添加为小节',()=>addProject(item));
      use.disabled=already||draft.saving||draft.uploading||draft.sections.length>=limit;
      row.draggable=!use.disabled;
      row.ondragstart=event=>{
        event.dataTransfer.effectAllowed='copy';event.dataTransfer.setData(dragVideo,item.id);
      };
      row.append(text,group(link('编辑时间线','/editor?'+new URLSearchParams({project:item.id})),use));
      return row;
    }));
    if(!matches.length)list.append(el('p',query||status.value!=='all'?'暂无匹配视频':'生成时间线后，视频会自动出现在这里。','muted'));
  }
  function updateActions(){
    const enabled=draft.sections.length>=2&&draft.sections.every(row=>row.name.trim())&&draft.name.trim()&&
      !draft.saving&&!draft.uploading;
    save.disabled=render.disabled=!enabled;
    name.disabled=draft.saving;upload.disabled=draft.saving||draft.uploading||draft.sections.length>=limit;
    notice.hidden=!draft.saving&&!draft.uploading&&!draft.error;
    notice.textContent=draft.saving?'正在拼接整集…':draft.uploading?'正在导入视频…':draft.error;
  }
  function refresh(){
    count.textContent=draft.sections.length?`已选 ${draft.sections.length} 个小节 · ${videoLength(draft.sections.reduce((sum,row)=>sum+row.seconds,0))}`:
      `添加 2–${limit} 个小节，按列表顺序拼接。`;
    selected.replaceChildren(...draft.sections.map((section,i)=>{
      const row=el('li'), label=input(section.name), number=el('span',String(i+1),'episode-position');
      label.maxLength=100;label.disabled=draft.saving;label.setAttribute('aria-label',`第 ${i+1} 小节名称`);
      label.oninput=()=>{section.name=label.value;updateActions();};
      const move=step=>{
        const other=i+step;
        [draft.sections[i],draft.sections[other]]=[draft.sections[other],draft.sections[i]];refresh();
      };
      const up=btn('上移',()=>move(-1)), down=btn('下移',()=>move(1));
      const remove=btn('移除',()=>{draft.sections.splice(i,1);refresh();});
      up.disabled=i===0||draft.saving;down.disabled=i===draft.sections.length-1||draft.saving;remove.disabled=draft.saving;
      row.append(number,label,group(up,down,remove));
      return row;
    }));
    updateActions();showSources();
  }
  async function importFiles(files){
    if(draft.uploading||draft.saving)return;
    const clips=[...files].filter(file=>/\.(mp4|webm)$/i.test(file.name));
    if(!clips.length){draft.error='请选择 MP4 或 WebM 视频。';updateActions();return;}
    if(clips.length>limit-draft.sections.length){draft.error=`整集最多可选 ${limit} 个小节。`;updateActions();return;}
    draft.uploading=true;draft.error='';refresh();
    try{
      const items=await uploadFiles(clips,destination);
      for(const item of items) add({kind:'file',id:item.id,name:item.title.replace(/\.[^.]+$/,''),seconds:item.seconds});
    }catch(error){draft.error=error.message;}
    finally{
      draft.uploading=false;
      if(form.isConnected)refresh();
      else if(view==='videos'&&folder===destination)draw();
    }
  }
  async function createEpisode(shouldRender){
    if(draft.saving||draft.uploading)return;
    const title=draft.name.trim();
    draft.saving=true;draft.error='';refresh();
    try{
      const result=await api('episode',{folder:destination,name:title,sections:draft.sections});
      const target=folders.find(item=>item.id===destination);
      if(target)target.videos.unshift({id:result.id,name:title,stage:'edit'});
      draft.name='';draft.sections=[];
      let renderError='';
      if(shouldRender){
        try{await api('production-render',{id:result.id,folder:destination});}
        catch(error){renderError=error.message;}
      }
      if(view==='videos'&&folder===destination)await openVideo(result.id);
      else navigation();
      if(renderError)report('整集草稿已保存。'+renderError);
    }catch(error){draft.error=error.message;}
    finally{draft.saving=false;if(form.isConnected)refresh();}
  }
  name.oninput=()=>{draft.name=name.value;updateActions();};
  search.oninput=showSources;status.onchange=showSources;
  uploadInput.onchange=()=>{const files=[...uploadInput.files];uploadInput.value='';if(files.length)importFiles(files);};
  drop.ondragover=event=>{
    if(!event.dataTransfer.types.some(type=>type==='Files'||type===dragVideo))return;
    event.preventDefault();drop.classList.toggle('active',!upload.disabled);
    event.dataTransfer.dropEffect=upload.disabled?'none':'copy';
  };
  drop.ondragleave=event=>{if(!drop.contains(event.relatedTarget))drop.classList.remove('active');};
  drop.ondrop=event=>{
    event.preventDefault();drop.classList.remove('active');
    if(upload.disabled)return;
    const item=videos.find(row=>row.id===event.dataTransfer.getData(dragVideo));
    if(item)addProject(item);
    else if(event.dataTransfer.files.length)importFiles(event.dataTransfer.files);
  };
  refresh();
}

async function showMemory(){
  const target=video, current=await readProduction(target);
  if(target!==video||view!=='chat')return;
  const remembered=current.state?.memory_view||{session:[],project:[],team:[],compacted:0,summary:[]};
  const dialog=el('dialog',undefined,'memory-dialog');
  const title=el('h2',editorSession?'剪辑记忆':'对话记忆');title.id='memory-heading';
  dialog.setAttribute('aria-labelledby',title.id);
  dialog.append(title);
  if(remembered.compacted){
    const summary=el('details');
    summary.append(el('summary',`已压缩 ${remembered.compacted} 条早期消息`),
      ...remembered.summary.map(text=>el('p',text)));
    dialog.append(summary);
  }
  const levels=[['session','本对话长期记忆'],['project',editorSession?'本项目剪辑记忆':'本项目制作记忆']];
  if(space.id)levels.push(['team','团队记忆']);
  const forget={session:'忘掉记忆：',project:'忘掉本项目记忆：',team:'忘掉团队记忆：'};
  const remember={session:'记住：',project:'记住本项目：',team:'记住团队：'};
  for(const [key,label] of levels){
    const list=el('section',undefined,'memory-list');
    list.append(el('strong',label));
    if(!remembered[key].length)list.append(el('small','暂无已保存偏好'));
    for(const item of remembered[key]){
      const row=el('div',undefined,'between');
      const note=el('div');
      note.append(el('p',item.text));
      if(key==='team'&&item.author)note.append(el('small',item.author));
      row.append(note);
      if(space.can_edit)row.append(btn('忘掉',()=>{
        dialog.close();return sendChat(forget[key]+item.id);
      },'chip'));
      list.append(row);
    }
    dialog.append(list);
  }
  const close=btn('关闭',()=>dialog.close());
  if(space.can_edit){
    const note=textarea('',2), scope=select(levels);
    note.maxLength=600;
    const save=btn('记住',()=>{
      const text=note.value.trim();
      if(!text){note.focus();return;}
      dialog.close();return sendChat(remember[scope.value]+text);
    });
    dialog.append(field('新记忆',note),field('使用范围',scope),group(save,close));
  }else dialog.append(group(close));
  document.body.append(dialog);
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  dialog.showModal();
}
function chatWelcome(){
  const welcome=el('section',undefined,'chat-welcome');
  welcome.dataset.navigation=String(navRevision);
  const greeting=editorSession?'你好，我是剪辑副驾驶。':'你好，我是 Studio。今天想做什么？';
  welcome.append(el('h1',greeting,'welcome-bubble welcome-greeting'));
  if(space.can_edit){
    if(editorSession){
      welcome.append(el('p','在时间线上选中一段，再告诉我想怎么改。','welcome-bubble'));
    }else{
      const guide=appliedTemplate()
        ?'模板已就绪。发来主题、课件或素材，就可以开始制作。'
        :'一句主题就能开始。手头有 PPT、讲稿、图片或音视频，也可以直接发给我。';
      const samples=['帮我做一节面向新同事的 Python 入门微课。','给新同事写一份两分钟的 Python 入门口播稿。'];
      welcome.append(el('p',guide,'welcome-bubble welcome-guide'));
      for(const sample of samples){
        const bubble=btn(undefined,()=>sendChat(sample),'welcome-bubble welcome-example');
        bubble.append(el('span',sample),el('span','→','welcome-arrow'));
        bubble.lastElementChild.setAttribute('aria-hidden','true');
        bubble.title='直接发送这条消息';
        welcome.append(bubble);
      }
    }
  }
  return welcome;
}

function latestClarification(){
  const last=state?.messages?.findLast(line=>!line.note);
  if(last?.error&&last.reply_to){
    const action=state.messages.find(line=>line.id===last.reply_to);
    if(action?.action==='choose-automatically')return state.messages.find(line=>line.id===action.source);
  }
  return last?.role==='assistant'&&clarificationKinds.has(last.artifact?.kind)?last:null;
}

function drawClarification(line,template){
  const host=$('clarification-host');
  const entry=$('composer-entry');
  const dock=$('composer-host');
  if(!line&&!template){
    if(voiceSample)stopVoiceSample();
    if(entry.parentElement!==dock)dock.append(entry);
    host.hidden=true;
    host.replaceChildren();
    delete host.dataset.card;
    return null;
  }
  const key=navRevision+':'+(line?.id||'template:'+state.version+':'+templates.map(item=>item.id+item.revision).join(','));
  if(host.dataset.card!==key){
    if(entry.parentElement!==dock)dock.append(entry);
    const card=line?clarificationCard(line):courseTemplateCard(true);
    host.replaceChildren();
    if(card)host.append(card);
    host.querySelector('.clarification-composer')?.append(entry);
    host.dataset.card=key;
  }
  host.hidden=!host.firstElementChild;
  host.inert=busy||chatBusy();
  host.setAttribute('aria-busy',String(host.inert));
  return host.hidden?null:line;
}

function draw(){
  navigation();
  const root=$('content'), entry=$('composer-entry'), inChat=view==='chat';
  const pending=outgoing.get(video);
  const welcome=inChat&&(!video||state?.messages?.length===0&&!pending&&
    (editorSession||state.stage!=='edit'&&!Object.keys(state.drafts||{}).length));
  root.classList.toggle('chat-empty',welcome);
  if(!welcome)root.replaceChildren();
  $('composer-host').hidden=!inChat;
  const prompt=inChat&&space.can_edit&&!pending?latestClarification():null;
  const chooseTemplate=inChat&&space.can_edit&&!pending&&!prompt&&state?.stage==='template';
  const clarification=drawClarification(prompt,chooseTemplate);
  if(!inChat)entry.replaceChildren();
  if(view==='videos'){
    controls('视频库');drawVideoLibrary(root);drawDock();return;
  }
  if(view==='deleted'){
    controls('最近删除');
    const rows=currentFolder()?.deleted||[];
    root.append(block('最近删除',...(rows.length?rows.map(item=>{
      const restore=btn('恢复',()=>moveConversation(item,false));
      restore.setAttribute('aria-label','恢复对话 '+item.name);
      const row=el('div',undefined,'between deleted-conversation');
      row.append(el('span',item.name),restore);return row;
    }):[el('p','暂无已删除的对话')])));
    drawDock();return;
  }
  if(view==='media'||view==='templates'){
    controls(view==='media'?'资产库':'模板库');drawLibrary(root);drawDock();return;
  }
  controls(project?.name||'新建对话');
  entry.replaceChildren(compose());
  if(welcome){
    if(root.firstElementChild?.dataset.navigation!==String(navRevision))root.replaceChildren(chatWelcome());
  }else if(state?.messages){
    for(const line of state.messages)if(line.id!==clarification?.id)root.append(chatMessage(line));
    if(pending&&!state.messages.some(line=>line.id===pending.id))root.append(chatMessage(pending));
    const last=state.messages.at(-1);
    if(last?.role==='user'&&!last.note&&!chatBusy()&&space.can_edit)root.append(group(btn('继续处理这条消息',()=>sendChat(last.text,last))));
    if(!editorSession&&state.stage==='edit'&&!state.messages.some(line=>line.artifact?.kind==='video')){
      root.append(previewCard());
    }
    if(state.guided_course)root.append(courseReview(chooseTemplate));
    else if(state.stage!=='edit'&&Object.keys(state.drafts).length)root.append(workflowTools());
  }else if(!state){
    root.append(block(project.name,el('p','可编辑视频项目'),link('打开时间线',editorURL())));
  }else{
    if(state.brief)root.append(el('p',state.brief,'bubble'));
    if(state.stage==='edit')root.append(previewCard());
    else root.append(stageCard(),workflowTools(true));
  }
  drawDock();
}
function stageCard(){
  return {template:courseTemplateCard,materials:courseMaterialsCard,brief:courseBriefCard,
    script:scriptCard,audio:audioCard,timing:timingCard,storyboard:storyCard,roles:roleCard}[state.stage]();
}
function courseReview(docked=false){
  const review=el('article',undefined,'chat-message assistant course-review');
  review.setAttribute('aria-label','本节微课制作');
  review.append(el('small','Studio · 微课制作','chat-attrib'),stepNav());
  const guide=state.guided_course;
  if(guide.template_confirmed){
    const adopted=Object.entries({script:'口播稿',audio:'配音',timing:'字幕'}).
      filter(([stage])=>state.approvals?.[stage]?.source==='provided').map(([,label])=>label);
    review.append(el('p',[guide.template_title,adopted.length?'已采用已有'+adopted.join('、'):''].filter(Boolean).join(' · '),'course-inputs'));
    for(const issue of guide.issues||[])review.append(el('p',issue,'caption-note'));
  }
  if(state.stage!=='edit'&&!docked)review.append(stageCard());
  if(!space.can_edit){
    for(const input of review.querySelectorAll('input,textarea'))input.readOnly=true;
    for(const button of review.querySelectorAll('button,select')){
      if(!button.matches('.caption-follow-control,.caption-audition,.story-shot-toggle'))button.disabled=true;
    }
  }
  return review;
}
function workflowTools(navOnly=false){
  const tools=el('details',undefined,'workflow-tools');
  tools.append(el('summary','制作详情'),stepNav());
  if(!navOnly)tools.append(stageCard());
  return tools;
}
function stepNav(){
  const bar=el('nav',undefined,'stage-steps'), at=steps.indexOf(state.stage);
  labels.forEach((name,i)=>{
    const step=steps[i], course=state.guided_course;
    if(intake.includes(step)&&course?.template_confirmed===undefined)return;
    if(step==='materials'&&step!==state.stage&&!Object.keys(course?.material_options||{}).length)return;
    if(step==='brief'&&step!==state.stage&&!state.events?.some(event=>event.stage==='brief'))return;
    const button=btn(name,async()=>{
      const values=await buttonDialog('返回'+name,[['后续审核将重新确认，原批准记录保留',input(name)]]);
      if(values)await advance('return',{step:steps[i]});
    },i===at?'active':'');
    button.disabled=i>=at||busy;bar.append(button);
  });
  return bar;
}

function courseTemplateCard(docked=false){
  const draft=cardDraft({id:'course-template'},{selected:state.template});
  const options=[
    ...templates.map(item=>({value:item.id,label:item.title,detail:item.ratio,preview:templateThumbnail(item,folder,api)})),
    {value:'',label:'不套用模板',detail:'按课程内容设计画面'},
  ];
  return SelectionCard({title:'这节微课用什么风格？',options,selected:draft.selected,
    onSelect:value=>{draft.selected=value;},onConfirm:option=>advance('choose-template',{template:option.value}),
    onDecide:()=>advance('choose-template',{auto:true}),onError:error=>report(error.message),
    disabled:!space.can_edit,docked,composer:docked,style:'swatches'});
}

function courseMaterialsCard(){
  const course=state.guided_course;
  const names={script:'口播稿',audio:'配音',captions:'字幕'};
  const fields=Object.entries(course.material_options).map(([name,refs])=>({
    name,label:names[name],type:'select',initial:course.sources[name],
    options:[{value:'',label:'只作参考'},...refs.map(id=>({value:id,label:getAsset(id)?.title||id}))],
  }));
  return DynamicForm({title:'哪些材料直接用于成片？',fields,values:cardDraft({id:'course-materials'},{}),
    onSubmit:sources=>advance('choose-materials',{sources}),disabled:!space.can_edit,
    submitLabel:'确认材料用途',onError:error=>report(error.message)});
}

function courseBriefCard(){
  const fields=[
    {name:'topic',label:'课程主题',required:true,type:'textarea',maxLength:4000,placeholder:'例如，给新同事讲清楚 Python 变量怎么用'},
    {name:'audience',label:'受众（选填）',maxLength:200},
    {name:'preferences',label:'时长或补充要求（选填）',maxLength:1200},
  ];
  return DynamicForm({title:'这节微课想讲什么？',fields,values:cardDraft({id:'course-brief'},{}),
    onSubmit:values=>advance('collect-brief',values),disabled:!space.can_edit,
    submitLabel:'确认课程需求',onError:error=>report(error.message)});
}
function compose(){
  const draft=composerDraft();
  if(!space.can_edit){
    const review=el('section',undefined,'composer');
    if(!video){review.append(el('p','打开一份团队视频即可查看和留言。'));return review;}
    const brief=textarea(draft.text,2);brief.placeholder='给团队留言';brief.setAttribute('aria-label','审阅意见');
    brief.oninput=()=>{draft.text=brief.value;};
    const send=primary('留言',()=>addTeamNote(brief.value,draft.scope));sendOnEnter(brief,send);
    review.append(brief,group(send));return review;
  }
  const template=appliedTemplate();
  const combined=!!$('composer-entry').closest('.clarification-composer');
  const box=el('div',undefined,'composer'), brief=textarea(draft.text,combined?1:2);
  brief.placeholder=combined?'其他补充…':'发消息给 Studio，拖入文件，或输入 @ 引用素材';
  brief.setAttribute('aria-label','消息');
  const mentions=el('div',undefined,'mention-menu'), picked=el('div',undefined,'chips');
  const uploads=el('div',undefined,'composer-uploads');
  const uploadCards=new Map();
  mentions.id='composer-mentions';
  mentions.setAttribute('role','listbox');mentions.setAttribute('aria-label','可引用的素材');
  brief.setAttribute('aria-controls',mentions.id);
  mentions.hidden=true;
  let matches=[],active=-1,token,composing=false;
  function title(id){return getAsset(id)?.title||templates.find(t=>t.id===id)?.title||id;}
  function pills(){
    const selection=draft.scope;
    const scope=selection?btn(toTime(selection.start)+' – '+toTime(selection.end)+' · '+
      (selection.clip&&selection.names?.[0]?selection.names[0]:selection.names?.length?selection.names.length+' 个轨道':'时间选区')+' ×',()=>{
      delete draft.scope;pills();
    },'chip'):null;
    if(scope&&selection.names?.length)scope.title=selection.names.join('、');
    const source=draft.source?btn(draft.sourceLabel+' ×',()=>{
      delete draft.source;delete draft.sourceLabel;delete draft.action;pills();
    },'chip'):null;
    const uploaded=new Set((draft.uploads||[]).map(item=>item.asset?.id).filter(Boolean));
    picked.replaceChildren(...[scope,source,...draft.refs.filter(id=>!uploaded.has(id)).map(id=>{
      const asset=getAsset(id), kind=asset?.kind||'模板';
      const pill=el('span',undefined,'attachment-pill');
      const remove=btn(kind+' · '+title(id)+' ×',()=>{
        draft.refs=draft.refs.filter(key=>key!==id);pills();
      },'chip');
      remove.title='移除引用';
      if(kind==='图片')pill.append(attachmentImage(asset));
      pill.append(remove);
      if(kind==='视频')pill.append(btn('复刻编辑',()=>openAttachedVideo(id,draft.refs,pill),'chip'));
      return pill;
    })].filter(Boolean));
    updateSend();
  }
  const limits=el('small',videoUploadHint(),'drop-message');
  function refreshUploads(refsChanged=false){
    if(refsChanged)pills();
    const incoming=draft.uploads||[];
    limits.hidden=!incoming.some(item=>item.video)&&!draft.refs.some(id=>getAsset(id)?.kind==='视频');
    for(const [item,card] of uploadCards){
      if(!incoming.includes(item)){card.row.remove();uploadCards.delete(item);}
    }
    for(const item of incoming){
      if(!uploadCards.has(item)){
        const row=el('div',undefined,'composer-upload');
        const meter=el('span',undefined,'upload-meter');
        const name=el('strong',item.name);name.title=item.name;
        const detail=el('small',undefined,'upload-detail');detail.setAttribute('role','status');
        const percent=el('small',undefined,'upload-percent');percent.setAttribute('aria-hidden','true');
        const copy=el('div',undefined,'upload-description');copy.append(name,detail);
        const edit=btn('复刻编辑',()=>openAttachedVideo(item.asset.id,draft.refs,row),'chip');
        const retry=btn('重试',()=>{
          item.phase='queued';item.error='';item.percent=null;
          refreshUploads();pumpComposerUploads(draft);
        },'chip');
        const remove=btn('移除',()=>{
          draft.uploads=draft.uploads.filter(record=>record!==item);
          if(item.asset)draft.refs=draft.refs.filter(id=>id!==item.asset.id);
          refreshUploads(true);
        },'chip');
        const actions=group(percent,edit,retry,remove);actions.classList.add('upload-actions');
        row.append(meter,copy,actions);uploads.append(row);
        uploadCards.set(item,{row,meter,detail,percent,edit,retry,remove});
      }
      const card=uploadCards.get(item);
      card.row.dataset.phase=item.phase;
      const done=item.phase==='done', failed=item.phase==='failed', active=isUploading(item);
      const attached=done&&draft.refs.includes(item.asset.id);
      const statuses={queued:'等待上传',uploading:'正在上传',processing:item.video?'正在读取视频':'正在添加附件',
        done:attached?'已上传':'已上传到资产库',failed:item.error};
      if(card.detail.textContent!==statuses[item.phase])card.detail.textContent=statuses[item.phase];
      card.meter.textContent=done?'✓':failed?'!':'';
      if(active){
        card.meter.setAttribute('role','progressbar');
        card.meter.setAttribute('aria-label',item.name+'上传进度');
        if(item.percent!=null)card.meter.setAttribute('aria-valuenow',item.percent);
        else card.meter.removeAttribute('aria-valuenow');
      }else{
        card.meter.removeAttribute('role');card.meter.removeAttribute('aria-label');card.meter.removeAttribute('aria-valuenow');
      }
      card.percent.hidden=item.phase!=='uploading'||item.percent==null;
      card.percent.textContent=item.percent==null?'':`${item.percent}%`;
      card.edit.hidden=!done;card.retry.hidden=!failed||item.tooLarge;card.remove.hidden=active;
    }
    uploads.hidden=!incoming.length;
    updateSend();
  }
  function closeMentions(){
    mentions.hidden=true;active=-1;brief.removeAttribute('aria-activedescendant');
  }
  function selectMention(i){
    active=i;
    for(const [j,option] of [...mentions.children].entries())option.setAttribute('aria-selected',String(i===j));
    const option=mentions.children[i];
    if(option){
      brief.setAttribute('aria-activedescendant',option.id);
      option.scrollIntoView({block:'nearest'});
    }
  }
  function useMention(i){
    const item=matches[i];
    if(!item||!token)return;
    draft.refs=[...new Set([...draft.refs,item.id])];
    brief.setRangeText('',token.start,token.end,'end');
    draft.text=brief.value;resizeInput();pills();closeMentions();brief.focus();
  }
  function find(){
    const head=brief.value.slice(0,brief.selectionStart);
    const match=head.match(/[@＠]([^\s@＠，。；：、!?！？]{0,45})$/u);
    if(composing||!match||brief.selectionStart!==brief.selectionEnd){closeMentions();return;}
    token={start:match.index,end:head.length};
    const query=match[1].toLocaleLowerCase();
    const entries=[...assets,...templates.map(t=>({...t,kind:'模板'}))];
    matches=entries.filter(item=>((item.title||'')+' '+(item.tags||[]).join(' ')).toLocaleLowerCase().includes(query)).slice(0,15);
    if(!matches.length){closeMentions();return;}
    mentions.replaceChildren(...matches.map((item,i)=>{
      const option=btn(item.kind+' · '+item.title,()=>useMention(i));
      option.id='composer-mention-'+i;option.setAttribute('role','option');option.tabIndex=-1;
      option.onpointerdown=event=>event.preventDefault();
      return option;
    }));
    mentions.hidden=false;selectMention(0);
  }
  function updateSend(){
    send.disabled=busy||chatBusy()||!!draft.uploads?.some(isUploading)||combined&&!brief.value.trim()&&!draft.refs.length;
  }
  function resizeInput(){
    brief.style.height='auto';brief.style.height=Math.max(combined?38:54,Math.min(combined?74:160,brief.scrollHeight))+'px';
    updateSend();
  }
  brief.oninput=()=>{
    draft.text=brief.value;resizeInput();find();
  };
  brief.addEventListener('paste',event=>{
    const formats={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'};
    const images=[...(event.clipboardData?.files||[])].filter(file=>formats[file.type]);
    if(!images.length)return;
    event.preventDefault();
    const stamp=Date.now();
    const files=images.map((file,i)=>new File([file],`截图-${stamp}-${i+1}.${formats[file.type]}`,{type:file.type}));
    attachComposerFiles(draft,files,folder);
  });
  brief.addEventListener('click',find);
  brief.addEventListener('compositionstart',()=>{composing=true;closeMentions();});
  brief.addEventListener('compositionend',()=>{composing=false;find();});
  brief.addEventListener('keydown',event=>{
    if(mentions.hidden||composing||event.isComposing||event.keyCode===229||
      event.ctrlKey||event.altKey||event.shiftKey||event.metaKey)return;
    if(event.key==='ArrowDown'||event.key==='ArrowUp'){
      event.preventDefault();selectMention((active+(event.key==='ArrowDown'?1:matches.length-1))%matches.length);
    }else if(event.key==='Enter'&&active>=0){
      event.preventDefault();useMention(active);
    }else if(event.key==='Escape'){
      event.preventDefault();closeMentions();
    }
  });
  brief.addEventListener('keyup',event=>{
    if(['ArrowLeft','ArrowRight','Home','End'].includes(event.key))find();
  });
  const add=btn('＋ 添加文件',()=>{
    const uploadFolder=folder;
    chooseUpload(files=>attachComposerFiles(draft,files,uploadFolder),true);
  });
  add.title=videoUploadHint();
  const send=primary('发送',()=>sendChat(brief.value,{refs:draft.refs,scope:draft.scope,
    action:draft.action,source:draft.source,fromComposer:true}));
  send.classList.add('composer-send');
  const comment=space.id&&video?btn('给团队留言',()=>addTeamNote(brief.value,draft.scope)):null;
  const proposal=space.id&&video&&state?.stage==='edit'?btn('先看修改',()=>sendChat(brief.value,{
    refs:draft.refs,scope:draft.scope,action:'team-preview',fromComposer:true})):null;
  sendOnEnter(brief,send);
  const ratio=select([['16:9','横版 16:9'],['9:16','竖版 9:16']],draft.ratio);
  ratio.style.width='fit-content';
  ratio.onchange=()=>{draft.ratio=ratio.value;};
  const Speech=window.SpeechRecognition||window.webkitSpeechRecognition;
  const dictate=Speech?btn('语音输入',()=>{
    utterance=new Speech();utterance.lang='zh-CN';
    utterance.onresult=event=>{brief.value+=event.results[0][0].transcript;draft.text=brief.value;resizeInput();};
    utterance.onerror=()=>report('语音输入当前不可用，可以直接输入文字');
    utterance.start();
  }):null;
  const transfer=el('small','松开即可添加到对话 · '+videoUploadHint(),'drop-message');
  transfer.hidden=true;
  if(template){
    const badge=el('div',undefined,'template-chip');
    badge.append(el('span','已套用模板 · '+template.title),el('small',template.ratio));
    if(!video)badge.append(btn('移除',()=>{
      delete draft.template;
      setLocation();draw();
      $('composer-host').querySelector('textarea')?.focus({preventScroll:true});
    },'chip'));
    box.append(badge);
  }
  box.append(brief,transfer,uploads,picked,limits,mentions,group(add,dictate,!video&&!template?ratio:null,
    el('small','Enter 发送 · Shift+Enter 换行','composer-shortcuts'),comment,proposal,send));
  pills();
  refreshUploads();
  composerUploadViews.set(draft,refsChanged=>{if(box.isConnected)refreshUploads(refsChanged);});
  requestAnimationFrame(()=>{if(brief.isConnected)resizeInput();});
  return box;
}
const initialChatProgress=()=>({title:'Studio 正在处理',step:0,total:3,detail:'正在判断这条消息的用途'});
async function sendChat(text,{refs=[],action,source,approval,voice,scope,requirements,cue_edits,
  clarification_reply,id,fromComposer=false,onSaved}={}){
  if(busy||chatBusy()||fromComposer&&composerDraft().uploads?.some(isUploading))return;
  const clean=text.trim();
  if(!clean&&!refs.length)throw Error('请输入消息或添加资料');
  if(!action&&fromComposer&&!refs.length){
    const last=latestClarification();
    const choice=last?.artifact?.kind==='input-choice'&&last.artifact.options.find(option=>option.label===clean.replace(/[。！!]+$/,''));
    if(choice){action=choice.action;source=last.id;}
    const selected=last?.artifact?.kind==='voice-choice'&&last.artifact.options.find(option=>
      [option.id,option.label].includes(clean.replace(/^(?:我想用|我选|选|用|换成)\s*/,'').replace(/[。！!]+$/,'')));
    if(selected){action='voice-pick';source=last.id;voice=selected.id;}
  }
  if(fromComposer&&!action)clarification_reply=latestClarification()?.id||clarification_reply;
  const fromClarification=!!clarification_reply||source&&source===latestClarification()?.id;
  stopVoiceSample();
  let frame;
  if(editorSession){
    frame=await saveEditor();
    if(busy||chatBusy())return;
  }
  const draft=composerDraft(), threadFolder=folder, ticket=navRevision;
  let target=video, version=state?.version||0;
  if(!target){
    creatingChat=true;draw();
    try{
      const name=clean.split(/[。\n]/)[0].slice(0,28)||getAsset(refs[0])?.title||'新对话';
      const created=await api('production-new',{folder:threadFolder,name,ratio:draft.ratio,template:draft.template,conversation:true});
      target=created.state.id;version=created.state.version;
      const listing=folders.find(item=>item.id===threadFolder);
      listing?.videos.unshift({id:target,name:created.project.name,stage:'script'});
      if(ticket===navRevision&&view==='chat'){
        if(!fromComposer){
          chatDrafts.set(target,draft);
          chatDrafts.delete('new:'+threadFolder);
        }
        video=target;state=created.state;project=created.project;
        setLocation();
      }
    }finally{creatingChat=false;draw();}
  }
  const requestId=id||newId();
  const message={id:requestId,role:'user',text:clean,refs,action};
  if(scope)message.scope=scope;
  const sourceLabel=draft.sourceLabel;
  const here=()=>video===target&&view==='chat';
  outgoing.set(target,message);
  if(fromComposer){
    draft.text='';draft.refs=[];
    if(draft.uploads)draft.uploads=draft.uploads.filter(item=>item.phase==='failed');
    if(!editorSession)delete draft.scope;
    delete draft.source;delete draft.sourceLabel;delete draft.action;
  }
  if(here()){
    observeChat(initialChatProgress());draw();scrollThread();
  }
  let follow, opened, failure='';
  try{
    const updated=await api(action==='team-preview'?'team-preview':'chat',{
      folder:threadFolder,id:target,chat_channel:chatChannel,version,request_id:requestId,text:clean,refs,action,source,
      approval,voice,scope,frame,requirements,cue_edits,clarification_reply});
    if(here()){
      state=updated.state;project=updated.project;
      lastChange=updated.change||lastChange;
      if(!state.preview){jobStatus=null;dockOpen=false;}
      if(updated.assets.length){
        const map=new Map([...assets,...updated.assets].map(item=>[item.id,item]));
        assets=[...map.values()];
        for(const asset of updated.assets)if(asset.kind==='动效')editorMessage('studio-chat-motion',{asset});
      }
      if(state.messages.at(-1)?.artifact?.kind==='template-saved')await getLibrary();
      const latest=state.messages.at(-1);
      const applied=latest?.artifact;
      if(applied?.kind==='applied-edit')editorMessage('studio-chat-applied',{time:applied.visual?.at,selection:applied.selection});
      if(applied?.kind==='editable-video'&&latest.reply_to===requestId)opened=applied;
      updateVideoList();
    }
  }catch(error){
    if(here()){
      const latest=await readProduction(target).catch(()=>null);
      if(!here())return;
      if(latest?.state?.messages?.some(line=>line.id===requestId)){
        state=latest.state;project=latest.project;follow=latest.progress;
      }else{
        if(latest){state=latest.state;project=latest.project;}
        if(fromComposer&&!composerDraft().text)Object.assign(composerDraft(),{text:clean,refs,scope,action,source,sourceLabel});
        failure=error.message;
      }
    }
  }finally{
    outgoing.delete(target);
    if(here()){
      stopObservingChat();
      const reply=state?.messages?.findLast(line=>line.reply_to===requestId);
      if(reply&&!reply.error)onSaved?.();
      if(follow)observeChat(follow);
      else if(failure)showProductionProgress(null,failure);
      else finishChatProgress(reply);
      drawChatReply();loadOlderVideos();
      if(state?.preview&&jobStatus?.id!==state.preview)trackJob(state.preview);
      if((fromComposer||fromClarification)&&!chatBusy())$('composer-entry').querySelector('textarea')?.focus({preventScroll:true});
    }
  }
  if(opened&&here())navigateToChatVideo(opened);
}

function navigateToChatVideo(item){
  if(editorSession&&item.project===video)return;
  (editorSession?window.parent:window).location.assign(videoEditorURL(item.project,item.mode,item.copilot));
}
function attachmentImage(asset){
  const image=el('img',undefined,'attachment-image');
  image.loading='lazy';image.alt=asset.title;image.src=studioPath('/media/'+encodeURIComponent(asset.id));
  return image;
}
function chatMessage(line){
  const bubble=el('article',undefined,'chat-message '+line.role);
  if(line.role==='user'){
    if(line.author)bubble.append(el('small',line.author+' · '+formatDate(line.sent_at)+(line.note?' · 留言':''),'workspace-author'));
    if(line.text)bubble.append(el('p',line.requirements?'确认制作需求':manualEdits[line.action]||line.text,'bubble'));
    if(line.note&&(line.scope||line.frame?.time!=null))bubble.append(btn(
      line.scope?toTime(line.scope.start)+' – '+toTime(line.scope.end):toTime(line.frame.time),
      ()=>{previewTime=line.scope?.start??line.frame.time;editorMessage('studio-chat-applied',{time:previewTime});
        if(!editorSession)location.assign(editorURL(previewTime));},'chip'));
    if(line.refs?.length){
      const attached=el('div',undefined,'chat-attachments');
      for(const id of line.refs){
        const asset=getAsset(id);
        if(asset?.kind==='图片'){
          const attachment=link('',`/media/${encodeURIComponent(id)}`,'image-attachment');
          attachment.target='_blank';attachment.rel='noopener';attachment.append(attachmentImage(asset));attached.append(attachment);
        }else if(asset?.kind==='视频'){
          const item=el('div',undefined,'attachment-pill');
          item.append(el('span',asset.title),btn('复刻编辑',()=>openAttachedVideo(id,line.refs,item),'chip'));
          attached.append(item);
        }else attached.append(el('span',asset?.title||templates.find(item=>item.id===id)?.title||id));
      }
      bubble.append(attached);
    }
    if(line.after_version)bubble.append(btn('看看当时的样子',()=>openHistory(line),'chip'));
    return bubble;
  }
  bubble.append(el('small',line.author_id?'Studio · '+line.author+' 发起':'Studio','chat-attrib'));
  if(line.artifact?.question!==line.text||clarificationKinds.has(line.artifact?.kind)){
    bubble.append(el('p',line.text,'chat-reply'+(line.error?' error':'')));
  }
  if(line.artifact){
    const result=chatArtifact(line);
    if(result)bubble.append(result);
  }
  if(line.after_version)bubble.append(btn('看看当时的样子',()=>openHistory(line),'chip'));
  return bubble;
}
function downloadAsset(title,id,name){
  const item=link(title,'/media/'+encodeURIComponent(id));
  item.download=name;
  return item;
}
function sceneAssetCard(request){
  const index=state.stage==='edit' ? project.scenes.findIndex(shot=>shot.layers.some(layer=>layer.scene_request===request.id)) : -1;
  if(state.stage==='edit'&&index<0)return el('small','对应的镜头或场景图层已移除。');
  const number=index>=0?index+1:request.shot;
  const title='第 '+number+' 镜 · '+request.shot_title;
  const preview=(asset,label)=>{
    const container=el('figure',undefined,'scene-asset-image'), image=el('img');
    image.src=studioPath('/media/'+encodeURIComponent(asset));image.alt=label;image.loading='lazy';
    container.append(image,el('figcaption',label));
    return container;
  };
  const choose=(label,action)=>btn(label,()=>sendChat(label,{action,approval:request.id}));
  if(request.status==='skipped')return block(title,el('p','已选择沿用现有人物素材。'));
  const reference=preview(request.reference,request.reference_title);
  if(request.status==='ready'){
    const adopted=index>=0?project.scenes[index].layers.some(layer=>layer.scene_request===request.id&&layer.asset===request.candidate):
      state.drafts.roles.media.placements[request.shot-1]?.status==='adopted';
    const images=el('div',undefined,'scene-asset-images');
    images.append(reference,preview(request.candidate,request.name));
    return block(title,images,adopted?el('p','已采用场景图。'):group(choose('采用此图','adopt-scene')));
  }
  const details=el('details');
  details.append(el('summary','查看生图描述'),el('p',request.prompt));
  return block(title,el('p',request.reason),reference,details,group(
    choose('同意生成','approve-scene'),choose('沿用现有素材','skip-scene')));
}
function motionPreview(preview){
  const frame=makeStage(preview), player=el('div',undefined,'motion-preview'), scrub=input('','range');
  const end=duration(preview),button=btn('播放动效',toggle);
  let playing=false,request;
  frame.classList.add('proposal-stage');
  frame.dataset.ratio=preview.ratio;
  scrub.min=0;scrub.max=end;scrub.step=.001;
  scrub.setAttribute('aria-label','动效预览进度');
  function draw(time){
    scrub.value=time;
    paint(frame,preview,Math.min(time,Math.max(0,end-.001)),key=>studioPath('/media/'+key));
  }
  function pause(){
    playing=false;cancelAnimationFrame(request);button.textContent='播放动效';
  }
  function toggle(){
    if(playing){pause();return;}
    const at=Number(scrub.value)>=end-.005?0:Number(scrub.value), started=performance.now();
    playing=true;button.textContent='暂停动效';
    function tick(now){
      if(!player.isConnected){pause();return;}
      const time=Math.min(end,at+(now-started)/1000);
      draw(time);
      if(time<end)request=requestAnimationFrame(tick);
      else pause();
    }
    tick(started);
  }
  scrub.oninput=()=>{pause();draw(Number(scrub.value));};
  player.append(frame,group(button,scrub));
  requestAnimationFrame(()=>{if(player.isConnected&&!playing)draw(end);});
  return player;
}
async function insertMotion(source,action){
  const scope=editorSession?composerDraft().scope:null;
  const label=action==='apply-motion'?'应用这组动效':'预览插入这组动效';
  if(scope)return sendChat(label,{action,source,scope});
  let shot=0;
  if(project.scenes.length>1){
    const options=project.scenes.map((scene,i)=>[String(i),`第 ${i+1} 镜 · ${scene.name}`]);
    const choice=await buttonDialog('选择插入位置',[['镜头',select(options)]]);
    if(!choice)return;
    shot=Number(choice[0]);
  }
  return sendChat(`${label} · 第 ${shot+1} 镜`,{action,source});
}
function stopVoiceSample(){
  voiceSampleRequest++;
  if(!voiceSample)return;
  voiceSample.pause();
  URL.revokeObjectURL(voiceSample.src);
  voiceSample=null;
}
window.addEventListener('pagehide',stopVoiceSample);

function cardDecision(line,actions){
  return state.messages.find(row=>(row.clarification_reply===line.id||row.source===line.id&&
    (row.action==='cancel-choice'||row.action==='choose-automatically'||actions.includes(row.action)))&&
    state.messages.some(reply=>reply.reply_to===row.id&&!reply.error));
}

function cardDraft(line,defaults){
  const draft=composerDraft();
  draft.cards??=new Map();
  if(!draft.cards.has(line.id))draft.cards.set(line.id,defaults);
  return draft.cards.get(line.id);
}

function decideChatChoice(line){
  return sendChat('让 AI 决定',{action:'choose-automatically',source:line.id});
}

function confirmChoices(line,title,options,submit){
  const draft=cardDraft(line,{selected:options.length===1?options[0].value:undefined});
  const cancel=btn('取消',()=>sendChat('取消',{action:'cancel-choice',source:line.id}),'question-secondary');
  cancel.disabled=!space.can_edit;
  return SelectionCard({title,options,selected:draft.selected,onSelect:value=>{draft.selected=value;},
    onConfirm:submit,onDecide:()=>decideChatChoice(line),onError:error=>report(error.message),
    commands:[cancel],disabled:!space.can_edit,composer:true});
}

function requirementsCard(line,item){
  const decision=cardDecision(line,['confirm-requirements']);
  if(decision?.action==='cancel-choice')return el('small','已取消','input-choice-selected');
  if(decision?.requirements){
    const values=decision.requirements;
    const task=item.options.find(option=>option.value===values.task)?.label;
    const summary=el('dl',undefined,'requirements-summary');
    for(const [label,value] of [['本次任务',task],['主题或内容提纲',values.topic],
      ['受众',values.audience],['补充要求',values.preferences]]){
      if(value)summary.append(el('dt',label),el('dd',value));
    }
    const card=block('已确认制作需求',summary);
    card.classList.add('choice-panel');
    return card;
  }
  return el('p',item.task?'想讲什么内容？直接回我一句主题，或发来已有材料。':
    '直接告诉我你想做什么。可以先说一句主题，也可以发来手头的材料。','chat-reply');
}

function voicePicker(options,draft,{onConfirm,onDecide,cancel,docked=false}){
  const status=el('p',undefined,'voice-sample-status');status.setAttribute('role','status');
  const choices=options.map(option=>{
    const preview=btn('▷',async()=>{
      if(voiceSample?.dataset.voice===option.id&&!voiceSample.paused){
        stopVoiceSample();status.textContent='';return;
      }
      stopVoiceSample();
      const request=voiceSampleRequest;
      status.textContent='正在准备 '+option.label+' 的试听';
      try{
        const {audio:encoded}=await api('voice-preview',{voice:option.id});
        if(request!==voiceSampleRequest||!status.isConnected)return;
        const bytes=Uint8Array.from(atob(encoded),character=>character.charCodeAt(0));
        const source=URL.createObjectURL(new Blob([bytes],{type:'audio/mpeg'}));
        const player=new Audio(source);player.dataset.voice=option.id;voiceSample=player;
        player.addEventListener('ended',()=>{
          if(voiceSample===player){stopVoiceSample();status.textContent='';}
        },{once:true});
        await player.play();
        if(voiceSample===player)status.textContent='正在试听 '+option.label;
      }catch(error){
        if(request!==voiceSampleRequest)return;
        stopVoiceSample();status.textContent=error.message;
      }
    },'voice-audition');
    preview.setAttribute('aria-label','试听 '+option.label);
    preview.disabled=!space.can_edit;
    return {value:option.id,label:option.label,detail:option.detail+(option.recommended?' · 推荐':''),trailing:preview};
  });
  const card=SelectionCard({title:'选择口播声音',options:choices,selected:draft.selected,
    onSelect:value=>{draft.selected=value;},onConfirm,onDecide,onError:error=>report(error.message),
    note:status,commands:[cancel],disabled:!space.can_edit,docked,composer:docked,style:'voices'});
  if(!docked)card.classList.add('voice-picker-inline');
  return card;
}

function voiceChoiceCard(line,item){
  const cancel=btn('取消',()=>sendChat('取消',{action:'cancel-choice',source:line.id}),'question-secondary');
  cancel.disabled=!space.can_edit;
  return voicePicker(item.options,cardDraft(line,{}),{docked:true,cancel,
    onConfirm:option=>sendChat(option.label,{action:'voice-pick',source:line.id,voice:option.value}),
    onDecide:()=>decideChatChoice(line)});
}

function clarificationCard(line){
  const item=line.artifact;
  if(item.kind==='voice-choice')return voiceChoiceCard(line,item);
  if(item.kind==='input-choice'){
    const options=item.options.map(option=>({...option,value:option.action}));
    return confirmChoices(line,item.question||'请选择',options,option=>
      sendChat(option.label,{action:option.action,source:line.id}));
  }
  const original=state.messages.find(row=>row.id===line.reply_to);
  if(!original)return null;
  const options=item.choices.map((choice,index)=>({...choice,value:String(index),detail:choice.text}));
  return confirmChoices(line,'确认编辑对象',options,choice=>sendChat(original.text,{
    refs:original.refs,scope:choice.scope,action:'visual-edit',source:line.id,
  }));
}

function clarificationResult(line){
  const item=line.artifact;
  const actions=item.kind==='input-choice'?item.options.map(option=>option.action):
    item.kind==='voice-choice'?['voice-pick']:['visual-edit'];
  const decision=cardDecision(line,actions);
  if(!decision)return null;
  let text='已确认编辑对象';
  if(decision.action==='cancel-choice')text='已取消';
  else if(decision.action==='choose-automatically')text='已交给 AI 决定';
  else if(decision.clarification_reply)text='已补充说明';
  else if(item.kind==='voice-choice')text='已选择 '+decision.text;
  else if(item.kind==='input-choice'){
    const option=item.options.find(value=>value.action===decision.action);
    text='已确认 '+(option?.label||decision.text);
  }
  return el('small',text,'input-choice-selected');
}

function inlineArtifactEdit(line,label,build){
  const panel=el('div',undefined,'inline-artifact-editor');
  const draft=cardDraft(line,{});
  const edit=btn(label,()=>{
    draft.open=true;mount();
    panel.querySelector('textarea,input')?.focus({preventScroll:true});
  });
  function close(){
    draft.open=false;
    delete draft.text;delete draft.edits;
  }
  function mount(){
    panel.replaceChildren();
    edit.hidden=!!draft.open;
    if(draft.open)panel.append(build(draft,btn('取消',()=>{
      close();mount();edit.focus({preventScroll:true});
    }),close));
  }
  mount();
  return {edit,panel};
}

function chatArtifact(line){
  const item=line.artifact;
  const next=(label,action)=>btn(label,()=>sendChat(label,{action,source:line.id}));
  const revise=(label,sourceLabel,action)=>btn(label,()=>{
    const draft=composerDraft();
    delete draft.scope;
    Object.assign(draft,{source:line.id,sourceLabel,action});
    draw();$('composer-host').querySelector('textarea')?.focus();
  });
  const text=()=>el('div',item.script_text,'narration-text');
  if(item.kind==='open-history')return group(btn('打开历史版本',()=>openHistory({},item.query)));
  if(item.kind==='share-team-asset')return group(btn('选择素材与团队',async()=>{
    const selected=item.material_refs?.map(getAsset).find(Boolean);
    if(!selected)return openSpaceAssets();
    const original=state?.messages?.find(row=>row.id===line.reply_to)?.text||'';
    const team=teams.find(row=>original.includes(row.name));
    if(await shareAsset(api,buttonDialog,selected,teams,false,team?.id,folder))report('已提交团队审核');
  }));
  if(clarificationKinds.has(item.kind))return clarificationResult(line);
  if(item.kind==='requirements')return requirementsCard(line,item);
  if(item.kind==='image-draft'){
    const character=item.category==='image-character';
    const decision=state.messages.findLast(row=>row.artifact?.kind==='image-decision'&&row.artifact.source===line.id)?.artifact;
    const stored=decision?.stored||getAsset(item.asset)?.reusable===true;
    const path='/media/'+encodeURIComponent(item.asset);
    const preview=link('',path,'image-draft-preview');
    preview.target='_blank';preview.rel='noopener';
    preview.setAttribute('aria-label','查看原图 · '+item.title);
    const image=el('img');image.src=studioPath(path);image.alt=item.title;image.loading='lazy';
    preview.append(image);
    const details=el('div',undefined,'image-draft-details');
    details.append(el('strong',item.title),el('small',stored?'已加入资产库':decision?'仅留在对话':'待确认入库','status'));
    const reference=item.reference_title?el('small','人物参考 · '+item.reference_title):null;
    return block(character?'人物候选':'场景候选',preview,details,reference,group(
      stored?null:primary('加入资产库',()=>sendChat('加入资产库',{action:'save-image',source:line.id})),
      stored||decision?null:next('仅留在对话','keep-image'),
      character?revise('用它做场景',item.title,'image-scene'):null));
  }
  if(item.kind==='image-decision')return null;
  if(item.kind==='editable-video')return group(btn('打开可编辑时间线',async()=>{
    if(editorSession)await saveEditor();
    navigateToChatVideo(item);
  }));
  if(item.kind==='motion-draft'){
    const saved=item.asset||state.messages.find(row=>row.artifact?.kind==='motion-saved'&&row.artifact.source===line.id)?.artifact.asset;
    const groups=new Set(item.project.scenes[0].groups.map(group=>group.id));
    for(const {artifact} of state.messages)if(artifact?.motion_source===line.id)groups.add(artifact.motion_group);
    const inVideo=project.scenes.some(scene=>scene.layers.some(layer=>groups.has(layer.group)));
    const canInsert=state.stage==='edit'&&!inVideo;
    const use=inVideo?el('small','已用于本片'):canInsert?btn('应用到视频',()=>insertMotion(line.id,'apply-motion')):
      el('small','视频生成后可应用');
    const preview=canInsert?btn('预览插入',()=>insertMotion(line.id,'insert-motion')):null;
    return block(item.project.name,motionPreview(item.project),group(use,preview,saved?el('small','已在资产库'):null));
  }
  if(item.kind==='motion-saved')return block(item.title,el('small','已存入资产库'));
  if(item.kind==='scene-asset'){
    const newest=state.messages.findLast(row=>row.artifact?.kind==='scene-asset'&&row.artifact.request===item.request);
    if(newest?.id!==line.id)return null;
    const request=state.drafts.roles?.media?.scene_requests?.find(row=>row.id===item.request);
    return request?sceneAssetCard(request):el('small','这份场景申请已随分镜更新。');
  }
  if(item.kind==='video-edit'){
    const stage=makeStage(item.project), scrub=input('','range');
    stage.classList.add('proposal-stage');
    let shown=item.project;
    scrub.min=0;scrub.max=Math.max(duration(item.project),duration(project));scrub.step=.01;
    scrub.value=Math.min(scrub.max,(item.start+item.end)/2);
    scrub.setAttribute('aria-label','预览时间');
    const drawVersion=version=>{
      shown=version;
      stage.style.aspectRatio=shown.ratio.replace(':','/');
      paint(stage,shown,Math.min(Number(scrub.value),Math.max(0,duration(shown)-.001)),id=>studioPath('/media/'+id));
    };
    let mainPreview=false;
    const previewEditor=()=>editorMessage('studio-chat-preview',{project:shown===item.project?shown:null,time:Number(scrub.value)});
    scrub.oninput=()=>{drawVersion(shown);if(mainPreview)previewEditor();};
    drawVersion(item.project);
    const summary=el('ul',undefined,'chat-result');
    for(const change of item.summary)summary.append(el('li',change));
    return block('视频修改提案',el('small',toTime(item.start)+' – '+toTime(item.end)),stage,scrub,summary,group(
      btn('当前工程',()=>{drawVersion(project);mainPreview=false;previewEditor();}),
      btn(editorSession?'在主画面预览':'提案预览',()=>{drawVersion(item.project);mainPreview=editorSession;previewEditor();}),
      revise('继续修改提案','这份修改提案','edit-video'),
      next('应用这项修改','apply-edit')));
  }
  if(item.kind==='applied-edit'){
    const latest=state.messages.findLast(row=>row.artifact?.kind==='applied-edit')?.id===line.id;
    const direction=latest&&state.last_edit?.direction;
    const frame=latest&&item.visual?makeStage(project):null;
    if(frame){
      frame.classList.add('proposal-stage','visual-edit-preview');
      frame.setAttribute('aria-label',item.visual.label+' · 修改结果');
      paint(frame,project,Math.max(0,Math.min(item.visual.at,duration(project)-.001)),id=>studioPath('/media/'+id));
    }
    return block('时间线已更新',frame,group(direction?next(direction==='undo-edit'?'撤销上次修改':'重做上次修改',direction):null,
      next('渲染新版预览','render-video'),link('打开时间线',editorURL())));
  }
  if(item.kind==='template-draft'){
    const stage=makeStage(item.project);
    stage.dataset.templatePreview='true';
    stage.classList.add('proposal-stage');
    const first=item.project.scenes[0];
    paint(stage,item.project,shotStart(item.project,first)+first.duration/2,id=>studioPath('/media/'+id));
    return block('模板预览',stage,group(revise('调整模板','这份模板','edit-template'),next('存入模板库','save-template')));
  }
  if(item.kind==='template-saved')return block('已存入模板库',el('p',item.title),btn('套用模板',()=>openNewChat([],item)));
  if(item.kind==='source-material'&&(item.reference_text||item.material_refs?.some(id=>getAsset(id)?.kind==='文档'))){
    const actions=group(next('根据资料写口播稿','script'),next('根据资料写分镜','storyboard'),next('用这些资料制作视频','video'));
    if(!item.reference_text)return actions;
    const material=el('details',undefined,'chat-result');
    material.append(el('summary','查看参考资料'),el('div',item.reference_text,'narration-text'));
    return block('参考资料',material,actions);
  }
  if(item.kind==='script'){
    const editor=space.can_edit?inlineArtifactEdit(line,'修改稿件',(draft,cancel,done)=>{
      const form=el('div',undefined,'inline-edit-fields');
      const value=textarea(draft.text??item.script_text,7);value.maxLength=7000;
      const save=primary('保存稿件',()=>sendChat(value.value,{action:'save-script',source:line.id,onSaved:done}));
      function update(){
        draft.text=value.value;
        save.disabled=!value.value.trim()||value.value.trim()===item.script_text;
      }
      value.oninput=update;update();
      form.append(field('编辑口播正文',value),group(cancel,save));
      return form;
    }):null;
    return block('口播稿',text(),editor?.panel,group(editor?.edit,next('用这份稿配音','speech'),
      next('配音并生成字幕','speech-captions'),revise('用对话改稿','这份口播稿','script'),
      next('用这份稿写分镜','storyboard'),next('用这份稿制作视频','video')));
  }
  if(item.kind==='speech'){
    const voice={url:'/media/'+encodeURIComponent(item.asset)};
    return block('配音稿与试听',narrationReview(voice,item.script_text||''),
      group(downloadAsset('下载配音',item.asset,'配音.mp3'),revise('调整语速','这条配音','voice-speed'),
        next('给这段配音生成字幕','captions'),state.stage==='edit'?next('用这条配音替换当前旁白','edit-video'):
          next('用这段配音制作视频','video')));
  }
  if(item.kind==='captions'){
    const details=el('details',undefined,'chat-result'), list=el('ol',undefined,'cues caption-follow-list');
    const sound=item.voice?audio({url:'/media/'+encodeURIComponent(item.voice)}):null;
    const preview=sound?el('p',undefined,'playing-caption'):null;
    const follow=sound?captionFollowControl():null;
    const entries=[];
    list.setAttribute('aria-label','字幕列表');
    details.open=!!sound;
    details.append(el('summary','查看 '+item.timing.cues.length+' 条字幕'));
    for(const cue of item.timing.cues){
      const row=el('li',undefined,'caption-follow-row');
      const line=sound?btn(undefined,()=>playCaption(cue.start),'caption-follow-line'):el('div',undefined,'caption-follow-line');
      line.append(el('small',toTime(cue.start)+' – '+toTime(cue.end)),el('span',cue.text));
      row.append(line);list.append(row);entries.push({row,read:()=>cue});
    }
    details.append(...[follow,list].filter(Boolean));
    const playCaption=followCaptions(sound,list,preview,entries,follow);
    const editor=space.can_edit&&item.voice?inlineArtifactEdit(line,'修改字幕',(draft,cancel,done)=>{
      const form=el('div',undefined,'inline-edit-fields'), list=el('div',undefined,'cues');
      list.setAttribute('aria-label','编辑字幕列表');
      draft.edits??=new Map();
      const save=primary('保存字幕',()=>sendChat(manualEdits['save-captions'],{
        action:'save-captions',source:line.id,cue_edits:[...draft.edits.values()],onSaved:done}));
      save.disabled=!draft.edits.size;
      item.timing.cues.forEach((original,index)=>{
        const {row,read}=captionFields(draft.edits.get(index)||original,'第 '+(index+1)+' 句字幕');
        function update(){
          const edit={index,...read()};
          if(edit.start===original.start&&edit.end===original.end&&edit.text===original.text)draft.edits.delete(index);
          else draft.edits.set(index,edit);
          save.disabled=!draft.edits.size;
        }
        row.addEventListener('input',update);
        list.append(row);
      });
      form.append(list,group(cancel,save));
      return form;
    }):null;
    return block('字幕',sound,preview,details,editor?.panel,group(downloadAsset('下载 SRT',item.asset,'字幕.srt'),
      editor?.edit,revise('用对话改字幕','这份字幕',state.stage==='edit'?'edit-video':'edit-captions'),
      next('用这些字幕生成分镜','storyboard')));
  }
  if(item.kind==='storyboard'){
    const list=el('ol',undefined,'chat-result');
    for(const shot of item.shots){
      const row=el('li');
      row.append(el('strong',shot.title||'镜头'),typeof shot.start==='number'?el('span',toTime(shot.start)+' – '+toTime(shot.end)):el('span','画面预案'),
        el('span',shot.screen),el('span',shot.visual));
      list.append(row);
    }
    return block('分镜',list,group(revise('修改分镜','这份分镜','storyboard'),next('用这份分镜制作视频','video')));
  }
  if(item.kind==='video'){
    const slot=el('div',undefined,'chat-video');slot.dataset.job=item.job||'';
    if(item.job)slot.append(item.job===state.preview?previewCard():olderPreview(item));
    else slot.append(block('视频工程',group(link('打开时间线',editorURL()),next('重新渲染视频','render-video'))));
    return slot;
  }
  return el('div');
}
function olderPreview(item){
  const status=videoJobs.get(item.job);
  const timeline=link('打开时间线','/editor?project='+encodeURIComponent(item.project));
  if(status&&['queued','running'].includes(status.status))return renderProgressCard(status,timeline);
  if(!status||status.status!=='done')return block('视频预览',
    el('p',status?.error||'正在检查视频'),timeline);
  const player=VideoPreview({src:studioPath('/preview/'+item.job+'.mp4'),poster:studioPath('/preview/'+item.job+'.jpg'),
    preload:'none'});
  return block('视频预览',player,group(link('下载 MP4',status.video),timeline));
}
async function loadOlderVideos(){
  const target=video;
  const items=(state?.messages||[]).flatMap(line=>line.artifact?.kind==='video'?[line.artifact]:[]);
  for(const item of items.filter(row=>row.job&&row.job!==state.preview&&!videoJobs.has(row.job))){
    const status=await api('export/'+item.job).catch(error=>({status:'failed',error:error.message}));
    videoJobs.set(item.job,status);
    if(target===video&&view==='chat')for(const slot of document.querySelectorAll('.chat-video')){
      if(slot.dataset.job===item.job)slot.replaceChildren(olderPreview(item));
    }
  }
}
function scriptCard(){
  const draft=state.drafts.script;
  if(!draft)return block('口播稿',el('p','在下方发消息或上传文稿。'));
  const text=textarea(draft.text,Math.min(15,Math.max(5,draft.text.split('\n').length+2)));
  text.maxLength=7000;
  if(state.guided_course){
    const original=draft.text;
    const edit=cardDraft({id:'course-script'},{original,text:original});
    if(edit.original!==original)Object.assign(edit,{original,text:original});
    text.value=edit.text;
    const save=btn('保存草稿',()=>advance('save',{text:text.value}));
    const approve=primary('确认口播稿',()=>advance('approve',{text:text.value}));
    function update(){
      edit.text=text.value;
      save.disabled=!text.value.trim()||text.value.trim()===original;
      approve.disabled=!text.value.trim();
    }
    text.addEventListener('input',update);update();
    return block('口播稿',draft.source?el('small','引用依据 '+draft.source):null,
      draft.provider==='local'?el('p','已按现有资料整理，请检查正文。','caption-note'):null,
      field('朗读正文',text),group(save,approve));
  }
  const approve=primary('确认口播并配音',async()=>{
    if(await advance('approve',{text:text.value})&&providers.tts)await advance('synthesize',{reuse:true});
  });
  return block('口播稿',el('div','待确认 · '+(draft.provider==='local'?'本地资料整理':draft.provider),'status'),
    draft.source?el('small','引用依据 '+draft.source):null,field('朗读正文',text),
    group(btn('在对话中改稿',()=>$('composer-host').querySelector('textarea')?.focus()),approve));
}
function narrationPlayback(voice,hint='可上传已有配音。'){
  const player=voice?audio(voice):null;
  const preview=el('p',undefined,'playing-caption');preview.hidden=true;
  const pane=el('section',undefined,'narration-pane');
  pane.append(el('h3','试听配音'),player||el('p',hint),preview);
  return {pane,player,preview};
}
function narrationReview(voice,exact,hint){
  const {pane}=narrationPlayback(voice,hint);
  const text=exact??(state.drafts.audio?.script_text||state.approvals?.script?.value?.text||state.drafts.script?.text);
  const script=el('div',text||'口播稿待确认','narration-text');
  script.setAttribute('role','region');script.setAttribute('aria-label','配音稿正文');script.tabIndex=0;
  const reading=el('section',undefined,'narration-pane');
  reading.append(el('h3','配音稿'),script);
  const review=el('div',undefined,'narration-review');review.append(pane,reading);
  return review;
}

function audioCard(){
  const candidate=getAsset(state.drafts.audio?.asset);
  const options=media('音频');
  const guide=state.guided_course;
  const planned=guide?.template_confirmed!==undefined;
  const reference=planned?guide.sources.audio:guide&&state.refs.find(id=>getAsset(id)?.kind==='音频');
  const existing=select([['','选择已有音频'],...options.map(item=>[item.id,item.title])],candidate?.id||reference);
  const approve=primary('确认配音并生成字幕',async()=>{
    const subtitle=!planned&&guide&&state.refs.find(id=>getAsset(id)?.kind==='字幕');
    const timing=subtitle?{asset:subtitle}:planned&&guide.sources.captions?{mode:'script'}:{};
    if(await advance('approve')&&(providers.asr||state.drafts.audio?.script_text||subtitle))await advance('draft',timing);
  });approve.disabled=!candidate;
  const activeVoice=state.drafts.audio?.voice_id;
  const voiceDraft=cardDraft({id:'course-audio'},{activeVoice,selected:activeVoice});
  if(voiceDraft.activeVoice!==activeVoice)Object.assign(voiceDraft,{activeVoice,selected:activeVoice});
  const synthesize=data=>{
    stopVoiceSample();
    return advance('synthesize',data);
  };
  const voice=guide&&providers.tts&&voiceOptions.length?voicePicker(voiceOptions,voiceDraft,{
    onConfirm:option=>synthesize({voice:option.value,reuse:true}),
    onDecide:()=>synthesize({auto:true,reuse:true}),
  }):null;
  const synth=providers.tts&&(!voice||activeVoice)?btn(candidate?'重新配音':'生成配音',()=>
    synthesize(activeVoice?{voice:activeVoice}:{})):null;
  const hint=voice?'选择音色后点「下一步」。':providers.tts?'可以生成配音或上传已有音频。':undefined;
  const choose=btn('试听所选',()=>advance('attach',{asset:existing.value}));
  choose.disabled=!existing.value;
  existing.onchange=()=>{choose.disabled=!existing.value;};
  return block('配音稿与试听',narrationReview(candidate,undefined,hint),voice,
    group(synth,btn('上传配音',()=>chooseUpload(items=>{
      const item=items.find(file=>file.kind==='音频');if(item)return advance('attach',{asset:item.id});
    }))),
    field('本项目音频',existing),group(choose,approve));
}
function toTime(value){const ms=Math.round(value*1000);return new Date(ms).toISOString().slice(ms>=3600000?11:14,23);}

function captionFollowControl(){
  const button=el('button','跟随播放','caption-follow-control');
  button.type='button';
  button.setAttribute('aria-pressed','true');
  return button;
}
function followCaptions(player,list,preview,entries,control){
  if(!player)return ()=>{};
  let active, audition, animation, following=true;
  preview.hidden=false;
  list.tabIndex=0;
  const reduceMotion=matchMedia('(prefers-reduced-motion: reduce)');
  function contains(entry,time){
    if(!entry)return false;
    const cue=entry.read();
    return cue.start<=time&&time<cue.end;
  }
  function reveal(row, center=false){
    if(!following||!list.clientHeight)return;
    const focus=document.activeElement;
    if(list.contains(focus)&&focus.matches('input,textarea'))return;
    const box=list.getBoundingClientRect(), bounds=row.getBoundingClientRect();
    const height=list.clientHeight, middle=bounds.top-box.top+bounds.height/2;
    if(!center&&middle>height*.3&&middle<height*.68)return;
    const top=Math.max(0,Math.min(list.scrollHeight-height,list.scrollTop+middle-height/2));
    if(Math.abs(top-list.scrollTop)>2)list.scrollTo({top,behavior:reduceMotion.matches?'instant':'smooth'});
  }
  function setFollowing(value){
    following=value;
    control.setAttribute('aria-pressed',String(value));
    if(value&&active)reveal(active.row,true);
  }
  control.onclick=()=>setFollowing(!following);
  for(const event of ['wheel','touchmove'])list.addEventListener(event,()=>setFollowing(false),{passive:true});
  list.addEventListener('pointerdown',event=>{
    const box=list.getBoundingClientRect();
    if(event.clientX>=box.left+list.clientWidth)setFollowing(false);
  });
  list.addEventListener('keydown',event=>{
    if(event.target===list&&['ArrowUp','ArrowDown','PageUp','PageDown','Home','End'].includes(event.key))setFollowing(false);
  });
  function update(){
    const time=player.currentTime;
    if(audition&&time>=audition.end){
      audition=undefined;
      player.pause();
    }
    const current=contains(active,time)?active:entries.find(entry=>contains(entry,time));
    if(current!==active){
      active?.row.classList.remove('current-cue');
      active?.row.removeAttribute('aria-current');
      if(current){
        current.row.classList.add('current-cue');
        current.row.setAttribute('aria-current','true');
        reveal(current.row);
      }
      active=current;
    }
    const text=current?.read().text||'';
    if(preview.textContent!==text)preview.textContent=text;
  }
  function clock(){
    if(!player.isConnected)return;
    update();
    if(!player.paused&&!player.ended)animation=requestAnimationFrame(clock);
  }
  player.addEventListener('play',()=>{
    cancelAnimationFrame(animation);
    animation=requestAnimationFrame(clock);
  });
  player.addEventListener('seeking',()=>{
    if(audition&&(player.currentTime<audition.start||player.currentTime>=audition.end))audition=undefined;
    update();
  });
  for(const name of ['timeupdate','seeked','loadedmetadata','ended'])player.addEventListener(name,update);
  player.addEventListener('pause',()=>{cancelAnimationFrame(animation);update();});
  list.addEventListener('input',update);
  const details=list.closest('details');
  details?.addEventListener('toggle',()=>{if(details.open&&active)reveal(active.row,true);});
  return async (start,end)=>{
    audition=end===undefined?undefined:{start,end};
    player.currentTime=start;
    update();
    await player.play();
  };
}

function timingCard(){
  const draft=state.drafts.timing, voice=getAsset(state.drafts.audio?.asset);
  const {pane,player,preview}=narrationPlayback(voice);
  const subs=select([['','选择已校准字幕'],...media('字幕').map(item=>[item.id,item.title])]);
  const useSrt=btn('使用所选 SRT',()=>advance('draft',{asset:subs.value}));
  useSrt.disabled=!subs.value;
  subs.onchange=()=>{useSrt.disabled=!subs.value;};
  const actions=group(btn('导入 SRT',()=>chooseUpload(items=>{
    const item=items.find(file=>file.kind==='字幕');if(item)return advance('draft',{asset:item.id});
  })),useSrt);
  if(providers.asr)actions.append(btn('按配音稿生成',()=>advance('draft',{mode:'script'})));
  const sources=el('details',undefined,'caption-sources');
  sources.append(el('summary','其他字幕来源'),field('已校准字幕',subs),actions);
  const usableTranscript=!!(state.drafts.audio?.script_text||state.drafts.script?.text);
  const needsText=!!(state.guided_course&&!providers.asr&&!usableTranscript);
  const generate=needsText?null:draft?btn('重新生成字幕',()=>advance('draft')):primary('生成字幕',()=>advance('draft'));
  const support=needsText&&!draft?DynamicForm({title:'补充配音稿',
    fields:[{name:'script_text',label:'这段配音的口播正文',type:'textarea',required:true,maxLength:7000}],
    values:cardDraft({id:'course-transcript'},{}),onSubmit:values=>advance('draft',values),
    onError:error=>report(error.message),disabled:!space.can_edit,submitLabel:'按这份稿生成字幕'}):null;
  if(generate)pane.append(group(generate));
  pane.append(sources);
  const review=el('div',undefined,draft?'timing-review':'');
  review.append(pane);
  const card=block('校时与切镜',review,support);card.classList.add('timing-card');
  if(!draft)return card;
  if(draft.source==='script')pane.append(el('p','已按音频停顿初步对齐，可逐句试听。','caption-note'));
  const list=el('div',undefined,'cues'), fields=[];
  const follow=player?captionFollowControl():null;
  const original=state.guided_course?JSON.stringify([draft.cues,draft.cuts]):null;
  const edit=original?cardDraft({id:'course-timing'},{original,values:new Map(),cuts:draft.cuts.join('，')}):null;
  if(edit&&edit.original!==original)Object.assign(edit,{original,values:new Map(),cuts:draft.cuts.join('，')});
  list.setAttribute('aria-label','字幕校时列表');
  const columns=el('div',undefined,'timing-cue-columns');
  columns.setAttribute('aria-hidden','true');
  for(const label of ['入点','出点','字幕'])columns.append(el('span',label));
  list.append(columns);
  draft.cues.forEach((cue,index)=>{
    const {row,start,end,text,read}=captionFields(edit?.values.get(index)||cue);
    if(edit)row.addEventListener('input',()=>edit.values.set(index,{start:start.value,end:end.value,text:text.value}));
    fields.push({row,read});
    const audition=btn('▷',async()=>{
      if(!player)return;
      const {start,end}=read();
      if(!(start>=0&&end>start&&end<=draft.duration+.05))throw Error('请填写有效的字幕入点和出点');
      await playCaption(start,end);
    },'caption-audition');
    audition.setAttribute('aria-label','试听本句');
    audition.title='试听本句';audition.disabled=!player;
    row.append(audition);
    list.append(row);
  });
  const playCaption=followCaptions(player,list,preview,fields,follow);
  const cuts=input(edit?.cuts??draft.cuts.join('，'));
  if(edit)cuts.oninput=()=>{edit.cuts=cuts.value;};
  if(draft.warnings?.length){
    const issues=el('details',undefined,'caption-sources');issues.append(el('summary','核对字幕差异'));
    for(const row of draft.warnings)issues.append(el('p','定稿「'+row.expected+'」 · 字幕「'+row.caption+'」'));
    pane.append(issues);
  }
  const cuePane=el('section',undefined,'narration-pane timing-cues-pane');
  const heading=el('div',undefined,'between');heading.append(el('h3','逐行字幕'));
  if(follow)heading.append(follow);
  cuePane.append(heading,list);review.append(cuePane);
  const values=()=>({cues:fields.map(({read})=>read()),cuts:cuts.value.split(/[,，\s]+/).filter(Boolean).map(Number)});
  const save=state.guided_course?btn('保存字幕草稿',()=>advance('save',values())):null;
  card.append(field('切镜时间（秒，以逗号分隔）',cuts),
    group(save,primary(state.guided_course?'确认字幕和切镜':'确认时间轴和镜头划分',async()=>{
      const saved=await advance('approve',values());
      if(saved)await advance('draft');
    })));
  return card;
}
function storyShotFields(shot,saved,onInput){
  const layout=select([['focus','要点'],['flow','流程'],['cause','因果'],['cycle','循环'],['timeline','时间里程碑'],
    ['compare','对比'],['hierarchy','层级'],['list','列表']],shot.layout);
  const basic=[
    ['title','主题',input(shot.title)],['screen','画面文案',textarea(shot.screen,2)],
    ['visual','画面动作',textarea(shot.visual,2)],
  ];
  const advanced=[
    ['role','人物角色',input(shot.role)],['trigger','触发词',input(shot.trigger)],['layout','主体版式',layout],
    ['root','层级图的上位概念',input(shot.root)],['points','图解要点（每行一项，最多三项）',textarea((shot.points||[]).join('\n'),3)],
    ['point_triggers','要点的旁白触发词（每行一项）',textarea((shot.point_triggers||[]).join('\n'),3)],
  ];
  const panel=el('div',undefined,'story-shot-editor');
  const details=el('details'), extra=el('div',undefined,'story-shot-advanced');
  details.append(el('summary','人物、版式与触发词'),extra);
  for(const [container,fields] of [[panel,basic],[extra,advanced]]){
    for(const [key,label,control] of fields){
      if(saved)control.value=saved[key];
      if(!space.can_edit){
        if(control===layout)control.disabled=true;
        else control.readOnly=true;
      }
      container.append(field(label,control));
    }
  }
  if(shot.spoken)panel.append(el('p',shot.spoken,'story-shot-narration'));
  panel.append(details);
  panel.oninput=()=>onInput(Object.fromEntries([...basic,...advanced].map(([key,,control])=>[key,control.value])));
  return panel;
}
function storyCard(){
  const draft=state.drafts.storyboard;
  if(!draft)return block('文字分镜',primary('生成文字分镜',()=>advance('draft')));
  const original=JSON.stringify(draft.shots);
  const edit=cardDraft({id:'course-storyboard'},{original,values:new Map(),open:null});
  if(edit.original!==original)Object.assign(edit,{original,values:new Map(),open:null});

  const heading=el('div',undefined,'between');
  const duration=draft.shots.at(-1)?.end||0;
  heading.append(el('h2','确认分镜方案'),el('small','共 '+draft.shots.length+' 镜 · 约 '+Math.round(duration)+' 秒'));
  const viewport=el('div',undefined,'storyboard-scroll');viewport.tabIndex=0;
  const table=el('table');table.setAttribute('aria-label','分镜方案');
  const headers=table.createTHead().insertRow();
  for(const label of ['镜头','时间','画面文案','旁白']){
    const header=el('th',label);header.scope='col';headers.append(header);
  }
  const body=table.createTBody(),expanded=el('tr',undefined,'story-shot-detail');
  const cell=expanded.insertCell();cell.colSpan=4;cell.id='story-shot-'+newId();
  let active;
  for(const [i,shot] of draft.shots.entries()){
    const row=body.insertRow();
    const toggle=btn('第 '+(i+1)+' 镜',()=>{
      expanded.remove();
      active?.setAttribute('aria-expanded','false');
      active?.removeAttribute('aria-controls');
      if(active===toggle){
        active=null;edit.open=null;
      }else showEditor();
    },'story-shot-toggle');
    toggle.setAttribute('aria-expanded','false');
    row.insertCell().append(toggle);
    const time=row.insertCell();time.className='story-shot-time';
    time.append(el('span',toTime(shot.start)),el('span','– '+toTime(shot.end)));
    const screen=el('span',(edit.values.get(i)?.screen??shot.screen)||'—','story-shot-summary');
    row.insertCell().append(screen);
    row.insertCell().append(el('span',shot.spoken||'—','story-shot-summary'));
    function showEditor(){
      active=toggle;edit.open=i;
      toggle.setAttribute('aria-expanded','true');
      toggle.setAttribute('aria-controls',cell.id);
      cell.replaceChildren(storyShotFields(shot,edit.values.get(i),values=>{
        edit.values.set(i,values);screen.textContent=values.screen||'—';
      }));
      row.after(expanded);
      if(viewport.isConnected){
        const offset=cell.getBoundingClientRect().top-viewport.getBoundingClientRect().top;
        if(viewport.clientHeight-offset<Math.min(120,cell.offsetHeight)){
          viewport.scrollTop+=Math.max(0,offset-headers.offsetHeight-row.offsetHeight);
        }
      }
    }
    if(edit.open===i)showEditor();
  }
  viewport.append(table);
  const regenerate=btn('重新生成',async()=>{
    const previous={values:edit.values,open:edit.open};
    Object.assign(edit,{values:new Map(),open:null});
    if(!await advance('draft'))Object.assign(edit,previous);
  });
  const approve=primary('确认分镜并准备素材',()=>advance('approve',{shots:draft.shots.map((shot,index)=>{
    const values=edit.values.get(index);
    if(!values)return shot;
    return {...shot,...values,points:values.points.split('\n').map(text=>text.trim()).filter(Boolean),
      point_triggers:values.point_triggers.trimEnd().split('\n').map(text=>text.trim())};
  })}));
  const card=el('section',undefined,'card storyboard-review');
  card.append(heading,viewport,group(regenerate,approve));
  return card;
}
function showPlannedAssets(card,plan){
  if(!plan){
    card.append(btn('自动匹配与补图',()=>advance('prepare')));
    return;
  }
  const used=new Map();
  const labels={reuse:'复用项目素材',stored:'新生成 · 已入库',video:'新生成 · 本片专用',adopted:'已采用 · 本片场景图'};
  for(const [i,item] of plan.placements.entries()){
    if(!item)continue;
    if(!used.has(item.asset))used.set(item.asset,{...item,shots:[]});
    used.get(item.asset).shots.push(i+1);
  }
  if(used.size){
    const grid=el('div',undefined,'library-grid');
    for(const item of used.values()){
      const tile=el('div',undefined,'shot-card library-item'), image=el('img');
      image.src=studioPath('/media/'+encodeURIComponent(item.asset));image.alt=item.name;image.loading='lazy';
      tile.append(image,el('strong',item.name),el('small',labels[item.status]),
        el('small','镜头 '+item.shots.join('、')));
      grid.append(tile);
    }
    card.append(grid);
  }else if(!plan.failures.length){
    card.append(el('p','本片的分镜使用 MG 图解。'));
  }
  const issues=[plan.planning_error,...plan.failures.map(item=>item.name+' · '+item.detail)].filter(Boolean);
  if(issues.length){
    const status=el('div',undefined,'shot-card');status.setAttribute('role','status');
    status.append(...issues.map(message=>el('p',message)),group(btn('重新匹配缺少的素材',()=>advance('prepare'))));
    card.append(status);
  }
}
function roleCard(){
  const shots=state.drafts.storyboard.shots;
  const wanted=[...new Set(shots.map(shot=>shot.role).filter(Boolean))];
  const plan=state.drafts.roles?.media;
  const fixedTemplate=state.guided_course?.template_confirmed;
  const card=block(fixedTemplate?'确认素材':'素材与模板');
  showPlannedAssets(card,plan);
  for(const request of plan?.scene_requests||[]){
    if(!state.messages?.some(line=>line.artifact?.request===request.id))card.append(sceneAssetCard(request));
  }
  const cast=Object.create(null), roles=el('details');
  roles.append(el('summary','更换人物角色'));
  for(const name of wanted){
    const approved=media('图片').filter(item=>item.role_id||item.source==='正式资产库');
    const placement=plan?.placements[shots.findIndex(shot=>shot.role===name)];
    const match=placement?.reference ? {...placement,asset:placement.reference,name:getAsset(placement.reference)?.title||name} : placement;
    const prior=state.drafts.roles?.cast?.[name];
    const options=[['','交给 Studio 自动选择'],...approved.map(item=>[item.id,item.role_name||item.title])];
    if(match&&!approved.some(item=>item.id===match.asset))options.push([match.asset,match.name]);
    const reuse=select(options,prior||match?.asset);
    const reference=select([['','可选人物参考'],...media('图片').map(item=>[item.id,item.title])]);
    const slot=el('div',undefined,'shot-card');
    const preview=el('div');
    cast[name]=reuse;
    function showAsset(){
      const item=getAsset(reuse.value)||(match&&reuse.value===match.asset?
        {title:match.name,url:'/media/'+encodeURIComponent(match.asset)}:null);
      preview.replaceChildren();
      if(item){
        const image=el('img',undefined,'candidate');image.src=studioPath(item.url);image.alt=item.title;
        preview.append(image,el('p',(item.tags||[]).join(' · ')));
      }
    }
    reuse.onchange=showAsset;showAsset();
    const approveCandidate=async(item)=>{
      const image=el('img',undefined,'candidate');image.src=studioPath(item.url);image.alt='待审候选';
      preview.replaceChildren(image,el('p','待审核 · '+item.title));
      const tags=input(name+'，微课人物');
      preview.append(field('角色标签',tags),primary('确认图片与标签并入库',async()=>{
        await api('role-approve',{folder,asset:item.id,name,reference:reference.value,
          tags:tags.value.split(/[,，、]+/).map(value=>value.trim()).filter(Boolean)});
        await getLibrary();
        if(!Array.from(reuse.options).some(option=>option.value===item.id))reuse.add(new Option(name,item.id));
        reuse.value=item.id;showAsset();report('人物已入项目资产库');
      }));
    };
    const generate=btn('生成候选',async()=>{
      const prompt=await buttonDialog('生成角色候选',[['描述',textarea(name+'，适合企业培训的角色素材，清晰主体，简洁背景。',3)]]);
      if(!prompt)return;
      const image=await api('role-candidate',{folder,prompt:prompt[0],reference:reference.value});
      await getLibrary();await approveCandidate(image);
    });
    generate.disabled=!providers.image;
    slot.append(el('h3',name),reuse,reference,group(generate,btn('上传候选',()=>chooseUpload(items=>{
      const item=items.find(file=>file.kind==='图片');if(item)return approveCandidate(item);
    }))),preview);roles.append(slot);
  }
  if(wanted.length)card.append(roles);
  const template=select([['','通用 MG 版式'],...templates.filter(item=>item.ratio===project.ratio).map(item=>[item.id,item.title])],
    state.template||state.drafts.roles?.template);
  if(!fixedTemplate)card.append(field('本片模板',template));
  card.append(primary(state.guided_course?'确认素材并生成视频':'生成 MG 并预览',async()=>{
    const saved=await advance('approve',{cast:Object.fromEntries(Object.entries(cast).map(([name,item])=>[name,item.value])),
      ...(fixedTemplate?{}:{template:template.value})});
    if(saved)await renderProduction();
  }));
  return card;
}
async function advance(action,data={},create=null){
  if(busy||chatBusy()||!space.can_edit)return false;
  const stage=state?.stage;
  const initial={title:'正在提交',detail:create?'创建视频项目':'提交当前制作步骤',step:0,total:1};
  const unlock=lockProduction(initial,{reveal:action!=='save'});
  let stop, saved=false;
  try{
    if(create){
      const created=await api('production-new',{folder,...create});
      state=created.state;project=created.project;video=state.id;
      const url=new URL(location.href);url.searchParams.set('video',video);history.replaceState(null,'',url);
      updateVideoList();navigation();
      controls(project.name);
      showProductionProgress({...initial,detail:'提交制作需求'});
    }
    const request=api('production-step',{id:video,folder,version:state.version,action,...data});
    stop=watchProduction(video);
    const updated=await request;
    stop();stop=undefined;
    saved=true;
    state=updated.state;project=updated.project;
    updateVideoList();
    if(!state.preview){clearTimeout(pollTimeout);jobStatus=null;dockOpen=false;}
    if(updated.asset)assets=[...assets.filter(item=>item.id!==updated.asset.id),updated.asset];
    else if(state.drafts.audio?.asset&&!getAsset(state.drafts.audio.asset))await getLibrary();
    if(updated.assets?.length){
      const added=new Set(updated.assets.map(item=>item.id));
      assets=[...assets.filter(item=>!added.has(item.id)),...updated.assets];
    }
    showProductionProgress({status:'done',detail:'处理完成'});
    return true;
  }catch(error){
    stop?.();stop=undefined;
    if(saved)report('结果已保存，页面更新失败。'+error.message);
    showProductionProgress(null,saved?'':error.message);
    return saved;
  }finally{
    stop?.();
    unlock(!saved);
    if(saved){
      draw();
      if(state.guided_course&&stage!==state.stage)$('content').querySelector('.course-review')?.scrollIntoView({block:'start'});
    }
  }
}
async function renderProduction(){
  const target=video;
  const job=await api('production-render',{id:target,folder});
  if(video!==target||view!=='chat')return;
  const current=await readProduction(target);
  if(video!==target||view!=='chat')return;
  state=current.state;project=current.project;
  jobStatus=job;videoJobs.set(job.id,job);
  if(job.status==='done'&&job.video){
    clearTimeout(pollTimeout);draw();scrollThread();
  }else{
    draw();scrollThread();loadOlderVideos();trackJob(job.id);
  }
}
function drawCurrentPreview(id){
  const slots=[...document.querySelectorAll('.chat-video')].filter(slot=>slot.dataset.job===id);
  if(!slots.length){draw();return;}
  const thread=$('conversation-scroll');
  const nearBottom=thread.scrollHeight-thread.clientHeight-thread.scrollTop<48;
  for(const slot of slots){
    const progress=slot.querySelector('.render-task-progress');
    if(progress&&['queued','running'].includes(jobStatus.status))updateRenderProgress(progress,jobStatus);
    else slot.replaceChildren(previewCard());
  }
  if(nearBottom)scrollThread();
  if(jobStatus.status==='done')controls(project?.name);
  if(dockOpen&&jobStatus.status!=='running')drawDock();
}
function trackJob(id){
  clearTimeout(pollTimeout);
  const original=video;
  jobStatus={status:'checking',...videoJobs.get(id),id};drawCurrentPreview(id);
  const poll=async()=>{
    try{
      const status=await api('export/'+id);
      if(original!==video||state?.preview!==id||view!=='chat')return;
      jobStatus={id,...status};videoJobs.set(id,jobStatus);drawCurrentPreview(id);
      if(['queued','running'].includes(status.status)){
        pollTimeout=setTimeout(poll,900);
      }
    }catch(error){
      if(original!==video||state?.preview!==id||view!=='chat')return;
      jobStatus={id,status:'failed',error:error.message};drawCurrentPreview(id);
    }
  };
  poll();
}
function updateRenderProgress(panel,job){
  const total=job.total||0, value=job.frames||0;
  const label=job.status==='queued'?'正在等待渲染':!total?'正在准备素材':value>=total?'正在封装视频':'正在渲染视频';
  paintProgress(panel,{label,total,value,badge:total?`${Math.min(100,Math.floor(value*100/total))}%`:''});
}
function renderProgressCard(job,timeline){
  const panel=el('div',undefined,'render-task-progress');
  updateRenderProgress(panel,job);
  return block('视频渲染',panel,timeline);
}
function previewCard(){
  if(!jobStatus||jobStatus.id!==state.preview||jobStatus.status==='checking')return block('视频预览',state.preview?el('p','正在检查视频') :
    primary('渲染当前工程',renderProduction),link('打开时间线',editorURL()));
  if(['queued','running'].includes(jobStatus.status))return renderProgressCard(jobStatus,link('打开时间线',editorURL()));
  if(jobStatus.status==='failed')return block('渲染失败',el('p',jobStatus.error),
    group(jobStatus.log?link('查看日志',jobStatus.log):null,primary('重试',renderProduction)));
  const player=VideoPreview({src:studioPath('/preview/'+state.preview+'.mp4'),
    poster:studioPath('/preview/'+state.preview+'.jpg'),ratio:project.ratio});
  player.addEventListener('loadedmetadata',()=>{player.currentTime=previewTime;});
  player.ontimeupdate=()=>{previewTime=player.currentTime;};
  player.id='movie';
  const card=block('视频预览',player,group(link('下载 MP4',jobStatus.video),jobStatus.captions?link('下载 SRT',jobStatus.captions):null,
    link('打开时间线',editorURL(previewTime)),btn('重新渲染当前工程',renderProduction)));
  card.querySelectorAll('a').forEach(a=>{if(a.textContent==='打开时间线')a.onclick=()=>{a.href=editorURL(previewTime);};});
  return card;
}
function drawDock(){
  const dock=$('review-dock');
  const open=dockOpen&&view==='chat'&&jobStatus?.status==='done';
  $('shell').classList.toggle('dock-open',open);dock.hidden=!open;dock.replaceChildren();
  if(!open)return;
  const head=el('div',undefined,'between');head.append(el('h2','AI 修改'),btn('收起',()=>{dockOpen=false;drawDock();}));
  const total=duration(project), start=Math.min(previewTime,Math.max(0,total-.033));
  const from=input(start.toFixed(3),'number'), end=input(Math.min(total,start+3).toFixed(3),'number');
  from.step=end.step='.001';
  const prompt=textarea('',5);prompt.placeholder='例如：新增文本框「先定验收标准」';
  const scope=el('div',undefined,'pair');
  scope.append(field('入点（秒）',from),field('出点（秒）',end));
  const preview=primary('发送到对话',async()=>{
    const start=from.valueAsNumber, stop=end.valueAsNumber;
    if(!(start>=0&&stop>start&&stop<=total+.001))throw Error('请填写有效的时间区间');
    if(!prompt.value.trim())throw Error('请填写修改意见');
    dockOpen=false;
    await sendChat(prompt.value,{action:'edit-video',scope:{start,end:stop}});
  });
  sendOnEnter(prompt,preview);
  const timeline=link('在时间线按轨选择',editorURL(previewTime));
  timeline.onclick=()=>{timeline.href=editorURL(previewTime);};
  const form=el('div');
  form.append(head,scope,prompt,preview,timeline);
  dock.append(form);
}
function chooseUpload(handler,filesOnly=false){uploadTo={handler,filesOnly};$('uploads').click();}
function attachItems(draft,items){
  const merged=[...new Set([...draft.refs,...items.map(item=>item.id)])];
  draft.refs=merged.slice(0,12);
  if(merged.length>12)report('一条消息最多引用 12 项。其他文件已存入项目资产库。');
}
function isUploading(item){return ['queued','uploading','processing'].includes(item.phase);}
function uploadWithProgress(item,changed){
  return new Promise((resolve,reject)=>{
    const request=new XMLHttpRequest();
    const url=studioPath('/api/upload?'+new URLSearchParams({folder:item.folder,name:item.name}));
    request.open('POST',url);request.responseType='json';request.timeout=300000;
    if (studioCsrf()) request.setRequestHeader('X-Studio-CSRF', studioCsrf());
    request.upload.onprogress=event=>{
      if(item.phase!=='uploading'||!event.lengthComputable||!event.total)return;
      const percent=Math.min(100,Math.floor(event.loaded*100/event.total));
      if(item.percent!==percent){item.percent=percent;changed();}
    };
    request.upload.onload=()=>{if(item.phase==='uploading'){item.phase='processing';item.percent=100;changed();}};
    request.onload=()=>{
      checkStudioSession(request.status);
      const asset=request.response;
      if(request.status>=200&&request.status<300&&asset?.id)resolve(asset);
      else reject(Error(asset?.error||`文件上传失败（HTTP ${request.status}）`));
    };
    request.onerror=()=>reject(Error('上传连接中断，请重试'));
    request.onabort=()=>reject(Error('上传已取消'));
    request.ontimeout=()=>reject(Error('上传超时，请重试'));
    request.send(item.file);
  });
}
function pumpComposerUploads(draft){
  const records=draft.uploads||[];
  const active=records.filter(item=>item.phase==='uploading'||item.phase==='processing').length;
  const ready=records.filter(item=>item.phase==='queued').slice(0,Math.max(0,3-active));
  const changed=(refsChanged=false)=>composerUploadViews.get(draft)?.(refsChanged);
  for(const item of ready){
    item.phase='uploading';changed();
    uploadWithProgress(item,changed).then(asset=>{
      if(folder===item.folder)assets=[asset,...assets.filter(candidate=>candidate.id!==asset.id)];
      if(asset.kind==='视频'&&!draft.uploads.some(record=>record.asset?.id===asset.id)){
        item.asset=asset;item.phase='done';delete item.file;
      }else draft.uploads=draft.uploads.filter(record=>record!==item);
      attachItems(draft,[asset]);changed(true);
    },error=>{
      item.phase='failed';item.error=error.message;changed();
    }).finally(()=>pumpComposerUploads(draft));
  }
}
function attachComposerFiles(draft,files,uploadFolder){
  if(!files.length)return;
  const queued=files.map(file=>{
    const video=/\.(mp4|webm)$/i.test(file.name);
    if(uploadLimit&&file.size>uploadLimit)return {name:file.name,video,phase:'failed',tooLarge:true,
      error:`文件超过 ${uploadLimit / 1024 ** 2} MB，请缩小后重新添加。`};
    return {file,name:file.name,folder:uploadFolder,phase:'queued',percent:null,video};
  });
  draft.uploads=[...(draft.uploads||[]),...queued];
  composerUploadViews.get(draft)?.(false);
  pumpComposerUploads(draft);
}
async function uploadFiles(files,uploadFolder,onError=report){
  const parsed=[],errors=[];
  for(let i=0;i<files.length;i+=3){
    const batch=files.slice(i,i+3);
    const results=await Promise.allSettled(batch.map(file=>uploadAsset(file,uploadFolder)));
    results.forEach((item,j)=>item.status==='fulfilled'?parsed.push(item.value):errors.push(batch[j].name+'：'+item.reason.message));
  }
  if(folder===uploadFolder&&parsed.length)await getLibrary();
  if(errors.length)onError(errors.join(' · '));
  return parsed;
}
async function importAssetDirectory(target,feedback=report){
  const selection=await chooseAssetDirectory();
  if(!selection)return false;
  const {files,skipped}=selection;
  feedback(`正在导入 ${files.length} 个素材…`);
  let errors='';
  const items=await uploadFiles(files,target,message=>{errors=message;});
  if(folder===target&&view==='media')draw();
  feedback([`已导入 ${items.length}/${files.length} 个素材`,skipped?`跳过 ${skipped} 个不支持的文件`:'',errors]
    .filter(Boolean).join(' · '));
  return items.length>0;
}
$('uploads').onchange=async event=>{
  const files=[...event.target.files];event.target.value='';
  const uploadFolder=folder, receive=uploadTo;
  uploadTo=null;
  if(!files.length)return;
  try{
    if(receive?.filesOnly){receive.handler(files);return;}
    const items=await uploadFiles(files,uploadFolder);
    if(receive&&items.length)await receive.handler(items);else draw();
  }catch(error){report(error.message);}
};
function dropData(event){
  return [...(event.dataTransfer?.types||[])].some(type=>type==='Files'||type==='text/plain');
}
function highlightDrop(active){
  const box=$('composer-host').querySelector('.composer');
  if(!box)return;
  box.classList.toggle('drop-active',active);
  box.querySelector('.drop-message').hidden=!active;
}
$('main').addEventListener('dragover',event=>{
  if(view!=='chat'||!dropData(event))return;
  event.preventDefault();event.dataTransfer.dropEffect='copy';highlightDrop(true);
});
$('main').addEventListener('dragleave',event=>{
  if(!$('main').contains(event.relatedTarget))highlightDrop(false);
});
$('main').addEventListener('drop',event=>{
  if(view!=='chat'||!dropData(event))return;
  event.preventDefault();highlightDrop(false);
  const draft=composerDraft();
  const files=[...event.dataTransfer.files];
  if(!files.length){
    const value=event.dataTransfer.getData('text/plain').trim();
    if(value){draft.text=[draft.text,value].filter(Boolean).join('\n\n');draw();$('composer-host').querySelector('textarea')?.focus();}
    return;
  }
  attachComposerFiles(draft,files,folder);
});
async function openAttachedVideo(asset,refs,area){
  if(busy)return;
  const subtitles=refs.filter(id=>getAsset(id)?.kind==='字幕');
  const controls=[...area.querySelectorAll('button:enabled')];
  for(const control of controls)control.disabled=true;
  const status=el('div',undefined,'attachment-status attachment-processing');
  const spinner=el('span',undefined,'upload-meter spinning');spinner.setAttribute('aria-hidden','true');
  status.append(spinner,el('span','正在复刻镜头、原声和字幕…'));status.setAttribute('role','status');area.append(status);
  busy=true;
  const sourceFolder=folder;
  try{
    if(editorSession)await saveEditor();
    await recreateVideo(asset,sourceFolder,subtitles.length===1?subtitles[0]:undefined,editorSession?window.parent:window);
  }
  finally{busy=false;status.remove();for(const control of controls)control.disabled=false;}
}
async function importLibrary(kind){
  const available=folders.filter(item=>item.id!==folder);
  if(!available.length)throw Error('先创建另一个项目才能导入');
  const origin=await buttonDialog('从其他项目导入',[['来源项目',select(available.map(item=>[item.id,item.name]))]]);
  if(!origin)return;
  const inventory=await api('folder?id='+encodeURIComponent(origin[0]));
  const items=kind==='template'?inventory.templates:inventory.assets;
  if(!items.length)throw Error('源项目没有对应内容');
  const choice=await buttonDialog('选择要导入的内容',[['素材或模板',select(items.map(item=>[item.id,item.title]))]]);
  if(choice){await api('import',{folder,source:origin[0],id:choice[0],kind});await getLibrary();draw();}
}
function drawLibrary(root){
  const isTemplate=view==='templates', list=isTemplate?templates:assets;
  const filterKey=folder+'/'+view, saved=libraryFilters.get(filterKey)||{};
  const grid=el('div',undefined,'library-grid');
  const title=el('div',undefined,'between');
  title.append(el('h2',isTemplate?'模板库':'资产库'),group(
    isTemplate?btn('生成模板',newTemplate):btn('上传素材',()=>chooseUpload(()=>draw())),
    isTemplate?null:btn('导入文件夹',()=>importAssetDirectory(folder)),
    btn('从其他项目导入',()=>importLibrary(isTemplate?'template':'asset'))));
  const search=input(saved.query,'search');search.placeholder='搜索本项目';
  const kind=select([['','全部类型'],...assetKinds.map(label=>[label,label])],saved.kind);
  kind.setAttribute('aria-label','素材类型');
  const directories=assetFolders(assets);
  const directory=select([['','全部文件夹'],...directories.map(path=>[path,path])],saved.directory);
  directory.setAttribute('aria-label','素材文件夹');
  function show(){
    const query=search.value.trim().toLowerCase();
    libraryFilters.set(filterKey,{query:search.value,kind:kind.value,directory:directory.value});
    grid.replaceChildren(...list.filter(item=>(isTemplate||((!kind.value||item.kind===kind.value)&&assetInFolder(item,directory.value)))&&
      [item.title,...(item.tags||[]),...(item.directories||[])].join(' ').toLowerCase().includes(query)).map(item=>{
      const card=el('article',undefined,'library-item');
      if(isTemplate)card.append(templateThumbnail(item,folder,api));
      else if(item.kind==='图片'||item.cover){
        const img=el('img');
        img.src=studioPath(item.cover?'/media/'+encodeURIComponent(item.cover):item.url);
        img.alt=item.title;img.loading='lazy';card.append(img);
      }
      card.append(el('strong',item.title),el('small',(item.role_name||item.ratio||item.kind)+' · '+((item.tags||[]).join(' / ')||item.source||'版式')));
      if(isTemplate){
        card.append(btn('套用模板',()=>openNewChat([],item)),group(
          btn('编辑',()=>editLibraryTemplate(item)),btn('删除',()=>deleteLibraryTemplate(item),'template-delete')));
      }else{
        if(item.directories?.length)card.append(el('small',item.directories.join(' · '),'asset-directory'));
        card.append(btn('引用到新对话',()=>openNewChat([item.id])));
      }
      if(item.kind==='动效'){
        const preview=btn('预览动效',async()=>{
          const scene=await api('motion-asset',{folder,asset:item.id});
          card.append(motionPreview(scene));preview.remove();
        });
        card.append(preview);
      }
      return card;
    }));
    if(!grid.childElementCount)grid.append(el('p','暂无匹配内容'));
  }
  search.oninput=kind.onchange=directory.onchange=show;
  show();
  root.append(title,isTemplate?search:group(search,kind,directories.length?directory:null),grid);
}
const openTemplateBuilder=mountTemplateBuilder({api,
  async upload(file,toFolder){
    const [item]=await uploadFiles([file],toFolder);
    if(!item)throw Error('无法上传模板参考文件');
    return item;
  },
  async onSaved(_item,sourceFolder,edited){
    if(sourceFolder===folder){await getLibrary();draw();}
    report(edited?'模板已更新':'已存入模板库');
  }
});
function newTemplate(){openTemplateBuilder({folder,ratio:project?.ratio,assets});}
async function editLibraryTemplate(item){
  const sourceFolder=folder;
  const template=await api('template',{folder:sourceFolder,id:item.id,detail:true});
  if(sourceFolder===folder&&view==='templates')openTemplateBuilder({folder,assets,template,ratio:template.ratio});
}
async function deleteLibraryTemplate(item){
  const sourceFolder=folder;
  if(!await buttonDialog('从模板库删除「'+item.title+'」？',[]))return;
  await api('template-delete',{folder:sourceFolder,id:item.id,revision:item.revision});
  templateLibraryChanged(sourceFolder);
  if(folder===sourceFolder){await getLibrary();draw();}
  report('模板已删除');
}
watchTemplateLibrary(async sourceFolder=>{
  if(sourceFolder!==folder)return;
  try{await getLibrary();if(view==='templates'&&sourceFolder===folder)draw();}
  catch(error){report(error.message);}
});
$('video-library-link').onclick=event=>{
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
  event.preventDefault();openVideoLibrary().catch(error=>report(error.message));
};
$('new-folder').onclick=async()=>{
  if(busy)return;
  try{const values=await buttonDialog('新建项目',[['项目名称',input('')]]);
    if(!values)return;
    const row=await api('folder-new',{name:values[0]});await bootstrap();await openFolder(row.id);
  }catch(error){report(error.message);}
};
bootstrap().then(async()=>{
  if(space.id)setInterval(liveTeamConversation,5000);
  if(navRevision){navigation();return;}
  const params=new URLSearchParams(location.search);
  const target=params.get('video'), template=params.get('template'), sourceFolder=params.get('folder');
  if(target){
    const deletedFrom=folders.find(item=>item.deleted?.some(row=>row.id===target));
    if(deletedFrom&&!editorSession){
      await openFolder(deletedFrom.id,'deleted');
      report('这条对话已删除，可在这里恢复');return;
    }
    await openVideo(target);
    return;
  }
  await openFolder(folders.some(item=>item.id===sourceFolder)?sourceFolder:'taoke',
    params.get('view')==='deleted'?'deleted':'chat');
  if(params.get('view')==='videos'){
    await openVideoLibrary();
    return;
  }
  if(template){
    const selected=templates.find(item=>item.id===template);
    if(selected)openNewChat([],selected);
    else report('所选模板不在当前项目的模板库');
  }
}).catch(error=>report(error.message));
