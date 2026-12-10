import {duration, makeStage, paint} from './scene.js';
import {studioPath} from './web-paths.js';
import {assetFolders,assetInFolder,assetKinds} from './asset-library.js';

function element(tag, text, className='') {
  const node=document.createElement(tag);
  node.className=className;
  if(text!==undefined)node.textContent=text;
  return node;
}
function button(text, action, className='') {
  const node=element('button',text,className);
  node.type='button';
  node.onclick=async()=>{
    node.disabled=true;
    try{await action();}
    catch(error){node.closest('dialog')?.querySelector('.workspace-feedback')?.replaceChildren(error.message);}
    finally{node.disabled=false;}
  };
  return node;
}
function menu(options, value) {
  const node=element('select');
  for(const [id,label] of options)node.append(new Option(label,id));
  if(value!==undefined)node.value=value;
  return node;
}
function field(label, node) {
  const item=element('label');
  item.append(element('span',label),node);
  return item;
}
function box(title) {
  const dialog=element('dialog',undefined,'workspace-dialog');
  const heading=element('h2',title);
  const body=element('div',undefined,'workspace-body');
  const feedback=element('p',undefined,'workspace-feedback');
  feedback.setAttribute('role','status');
  dialog.setAttribute('aria-label',title);
  dialog.append(actions(heading,button('关闭',()=>dialog.close())),body,feedback);
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  document.body.append(dialog);
  dialog.showModal();
  return {dialog,body,feedback};
}
function actions(...nodes) {
  const bar=element('div',undefined,'workspace-actions');
  bar.append(...nodes.filter(Boolean));
  return bar;
}
function openLink(label, path) {
  const node=element('a',label);
  node.href=studioPath(path);
  node.target='_blank';
  node.rel='noopener';
  return node;
}
function date(value) {
  return value?new Date(value).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'';
}
export const roleNames={admin:'管理员',editor:'编辑者',reviewer:'审阅者'};
const choices=Object.entries(roleNames);

export function switchSpace(id='') {
  const url=new URL(studioPath('/'),location.origin);
  if(id)url.searchParams.set('space',id);
  else url.searchParams.delete('space');
  (window.parent===window?window:window.parent).location.assign(url);
}

export async function invitations(api, report) {
  const {dialog,body}=box('团队邀请');
  const {invitations:rows}=await api('teams');
  body.replaceChildren(...(rows.length?rows.map(row=>actions(
    element('span',row.sender+' 邀请你加入「'+row.name+'」 · '+roleNames[row.role]),
    button('接受并打开团队',async()=>{
      await api('team-answer',{id:row.id,accept:true});
      switchSpace(row.team);
    },'primary'),
    button('婉拒',async()=>{await api('team-answer',{id:row.id,accept:false});dialog.close();report('已处理邀请');})
  )):[element('p','暂无团队邀请')]));
}

export async function teamMembers(api, space, confirm) {
  const {body,feedback}=box(space.name+' · 成员');
  const list=element('div',undefined,'workspace-list');
  if(space.role==='admin'){
    const search=element('input');
    search.type='search';
    search.placeholder='输入姓、姓名或组织编号';
    search.autocomplete='off';
    search.setAttribute('aria-label','搜索同事');
    const results=element('div',undefined,'member-suggestions');
    results.setAttribute('aria-label','同企业匹配姓名');
    let timer, revision=0, composing=false;
    const name=row=>row.name+(row.org_id?' · 组织 '+row.org_id:'');
    function selectMember(row){
      ++revision;
      search.value=row.name;
      const role=menu(choices,'editor');
      results.replaceChildren(actions(element('strong',name(row)),field('角色',role),button('邀请',async()=>{
        await api('team-invite',{team:space.id,user:row.id,role:role.value});
        feedback.textContent='已向 '+row.name+' 发送站内邀请';
        search.value='';
        results.replaceChildren();
        await refresh();
      },'primary')));
      role.focus();
    }
    function searchPeople(delay=160){
      clearTimeout(timer);
      const ticket=++revision, query=search.value.trim();
      if(!query){results.replaceChildren();return;}
      timer=setTimeout(async()=>{
        try{
          const directory=await api('team-members?'+new URLSearchParams({team:space.id,q:query}));
          if(ticket!==revision||!results.isConnected)return;
          results.replaceChildren(...(directory.members.length?directory.members.map(row=>
            button(name(row),()=>selectMember(row),'member-suggestion')):[element('p','没有找到本企业可邀请的同事')]));
        }catch(error){if(ticket===revision)feedback.textContent=error.message;}
      },delay);
    }
    search.addEventListener('compositionstart',()=>{composing=true;clearTimeout(timer);++revision;});
    search.addEventListener('compositionend',()=>{composing=false;searchPeople();});
    search.addEventListener('input',event=>{if(!composing&&!event.isComposing)searchPeople();});
    search.addEventListener('keydown',event=>{
      if(composing||event.isComposing)return;
      if(event.key==='Enter'){event.preventDefault();searchPeople(0);}
      if(event.key==='ArrowDown'&&results.querySelector('.member-suggestion')){
        event.preventDefault();results.querySelector('.member-suggestion').focus();
      }
    });
    body.append(field('搜索本企业同事',search),results);
  }
  body.append(list);
  async function refresh(){
    const result=await api('team-members?'+new URLSearchParams({team:space.id}));
    list.replaceChildren(element('h3','已加入'));
    for(const row of result.members){
      const editable=space.role==='admin'&&row.id!==space.owner;
      const change=editable?button('调整角色',async()=>{
        const role=menu(choices,row.role);
        const review=menu([['no','否'],['yes','是']],row.librarian?'yes':'no');
        const response=await confirm('管理 '+row.name,[['团队角色',role],['资产库管理员',review]]);
        if(response){
          await api('team-member',{team:space.id,user:row.id,role:response[0],librarian:response[1]==='yes'});
          await refresh();
        }
      }):null;
      const remove=editable?button('移出团队',async()=>{
        if(await confirm('移出 '+row.name+'？',[],{description:'这位同事将失去对团队视频和素材的访问权限。',confirm:'移出团队'})){
          await api('team-member',{team:space.id,user:row.id,role:'remove'});
          await refresh();
        }
      }):null;
      list.append(actions(element('span',row.name+' · '+roleNames[row.role]+(row.librarian?' · 资产库管理员':'')),change,remove));
    }
    if(result.pending.length){
      list.append(element('h3','等待接受'));
      for(const row of result.pending){
        list.append(actions(element('span',row.name+' · '+roleNames[row.role]),button('撤回邀请',async()=>{
          await api('team-revoke',{team:space.id,id:row.id});await refresh();
        })));
      }
    }
  }
  await refresh();
}

export async function shareAsset(api, confirm, asset, teams, project=false, selectedTeam='', sourceFolder='') {
  const targets=teams.filter(team=>!project||team.role!=='reviewer');
  if(!targets.length)throw Error(project?'请先加入一个可编辑的团队':'请先加入一个团队');
  const team=menu(targets.map(row=>[row.id,row.name]),selectedTeam||targets[0].id);
  const note=element('textarea');note.rows=2;note.placeholder='可说明适合什么视频';
  if(!project){
    const answer=await confirm('申请加入团队资产库',[['目标团队',team],['用途说明',note]],
      {description:asset.title+' · 通过目标团队的审核后可供同事复用。',confirm:'提交申请'});
    if(answer)await api('asset-submit',{team:answer[0],asset:asset.id,note:answer[1],source_folder:sourceFolder});
    return !!answer;
  }
  const target=await confirm('复制到哪个团队',[['团队',team]],{description:asset.title,confirm:'选择项目'});
  if(!target)return false;
  const {folders}=await api('workspace?'+new URLSearchParams({space:target[0]}));
  const folder=menu(folders.map(row=>[row.id,row.name]));
  const result=await confirm('复制到团队项目',[['项目',folder]],{description:asset.title,confirm:'复制'});
  if(result)await api('asset-copy',{team:target[0],folder:result[0],asset:asset.id,source_folder:sourceFolder});
  return !!result;
}

export async function shareProject(api, confirm, id, teams) {
  const editable=teams.filter(team=>team.role!=='reviewer');
  if(!editable.length)throw Error('请先加入一个可编辑的团队');
  const details=await api('project-copy?id='+encodeURIComponent(id));
  const targets=menu(editable.map(team=>[team.id,team.name]));
  const selected=await confirm('复制视频工程到团队',[['团队',targets]],{confirm:'选择项目'});
  if(!selected)return;
  const {folders}=await api('workspace?'+new URLSearchParams({space:selected[0]}));
  const materials=details.assets.length
    ? ('包括工程用到的 '+details.assets.length+' 份素材。'+details.assets.slice(0,12).join('、'))
    : '将复制这份可编辑的视频工程。';
  const dest=await confirm('复制「'+details.name+'」',[['团队项目',menu(folders.map(row=>[row.id,row.name]))]],
    {description:materials,confirm:'复制到项目'});
  if(!dest)return;
  const result=await api('project-copy',{id,revision:details.revision,team:selected[0],folder:dest[0]});
  const url=new URL(studioPath('/'),location.origin);
  url.searchParams.set('space',result.team);
  url.searchParams.set('video',result.id);
  location.assign(url);
}

export async function assetLibrary(api, space, teams, confirm, importDirectory) {
  const {body,feedback}=box(space.id?space.name+' · 资产库':'我的资产库');
  let {assets}=await api('space-assets');
  const filter=element('input');filter.placeholder='搜索素材';
  filter.setAttribute('aria-label','搜索素材');
  const kind=menu([['','全部类型'],...assetKinds.map(label=>[label,label])]);
  kind.setAttribute('aria-label','素材类型');
  const directory=menu([]);
  directory.setAttribute('aria-label','素材文件夹');
  const list=element('div',undefined,'workspace-list');
  body.append(actions(filter,kind,directory,importDirectory?button('导入文件夹',async()=>{
    if(await importDirectory(message=>feedback.textContent=message)){
      ({assets}=await api('space-assets'));updateFolders();draw();
    }
  }):null,button(space.can_review_assets?'入库审核':'我的申请',
    ()=>assetRequests(api,space,teams,confirm))),list);
  function updateFolders(){
    const paths=assetFolders(assets), selected=directory.value;
    directory.replaceChildren(new Option('全部文件夹',''),...paths.map(path=>new Option(path,path)));
    directory.value=paths.includes(selected)?selected:'';
    directory.hidden=!paths.length;
  }
  function draw(){
    const match=filter.value.trim().toLowerCase();
    const found=assets.filter(item=>(!kind.value||item.kind===kind.value)&&assetInFolder(item,directory.value)&&
      [item.title,...(item.directories||[])].join(' ').toLowerCase().includes(match));
    list.replaceChildren(...(found.length?found.map(item=>{
      const label=element('span',[item.title,item.kind,...(item.directories||[])].join(' · '),'asset-directory');
      const preview=item.url?openLink('查看',item.url):null;
      const submit=!space.id?button('申请加入团队资产库',async()=>{
        if(await shareAsset(api,confirm,item,teams))feedback.textContent='已提交。可以在「我的申请」看进度。';
      }):null;
      const copy=!space.id?button('复制到团队项目',async()=>{
        if(await shareAsset(api,confirm,item,teams,true))feedback.textContent='已复制到所选项目。';
      }):null;
      return actions(label,preview,submit,copy);
    }):[element('p','暂无符合条件的素材')]));
  }
  filter.oninput=kind.onchange=directory.onchange=draw;
  updateFolders();draw();
}

async function assetRequests(api, space, teams, confirm) {
  const {body,feedback}=box(space.can_review_assets?'团队入库审核':'我的入库申请');
  const team=menu(teams.map(row=>[row.id,row.name]),space.id||teams[0]?.id);
  if(!teams.length){body.append(element('p','加入团队后即可提交素材入库申请。'));return;}
  const list=element('div',undefined,'workspace-list');
  body.append(field('团队',team),list);
  const status={pending:'待审核',approved:'已通过',returned:'已退回',withdrawn:'已撤回'};
  async function draw(){
    const target=team.value, review=target===space.id&&space.can_review_assets;
    const {requests}=await api('asset-requests?'+new URLSearchParams({team:target,mine:review?'0':'1'}));
    if(target!==team.value)return;
    list.replaceChildren(...(requests.length?requests.map(row=>{
      const link=openLink('查看素材','/review-asset/'+row.id+'?'+new URLSearchParams({team:target}));
      const labels=element('div');
      labels.append(element('strong',row.title+' · '+status[row.status]),
        element('p',row.applicant+' · '+date(row.submitted)+(row.reviewer?' · 处理人 '+row.reviewer:'')),
        ...[row.note,row.result_note].filter(Boolean).map(text=>element('p',text)));
      async function decide(choice){
        let note='';
        if(choice==='returned'){
          const reason=element('textarea');
          const answer=await confirm('退回素材',[['退回意见',reason]],{confirm:'退回'});
          if(!answer)return;
          note=answer[0];
        }
        await api('asset-review',{team:target,id:row.id,choice,note});await draw();
      }
      const tools=actions(link,
        row.status==='pending'&&review?button('通过',()=>decide('approved'),'primary'):null,
        row.status==='pending'&&review?button('退回',()=>decide('returned')):null,
        row.can_withdraw?button('撤回申请',()=>decide('withdrawn')):null);
      const card=element('section',undefined,'workspace-card');card.append(labels,tools);return card;
    }):[element('p','暂无入库申请')]));
  }
  team.onchange=()=>draw().catch(error=>feedback.textContent=error.message);
  await draw();
}

export async function showVideoHistory(api, opts) {
  const {dialog,body,feedback}=box('历史版本');
  const search=element('input');search.placeholder='搜索姓名、时间或改动';search.value=opts.query||'';
  search.setAttribute('aria-label','搜索历史版本');
  const list=element('div',undefined,'workspace-list history-list');
  const preview=element('div',undefined,'history-preview');
  const layout=element('div',undefined,'history-layout');layout.append(list,preview);
  body.append(actions(search,button('搜索',()=>refresh())),layout);
  let latest, order=0;
  async function refresh(){
    const sequence=++order;
    const result=await api('history?'+new URLSearchParams({id:opts.id,q:search.value.trim()}));
    if(sequence!==order)return;
    latest=result.latest;
    list.replaceChildren(...(result.entries.length?result.entries.map(row=>
      button(date(row.saved)+' · '+row.actor+' · '+row.title,()=>choose(row.number),'history-row')):
      [element('p','没有找到相关改动')]));
    if(result.origin&&opts.onOpen)list.prepend(button('打开原视频',()=>{dialog.close();opts.onOpen(result.origin.video);}));
  }
  async function choose(number){
    const sequence=++order;
    const point=await api('history-point?'+new URLSearchParams({id:opts.id,number,chat_channel:opts.chatChannel||'main'}));
    if(sequence!==order)return;
    const stage=makeStage(point.project);
    function draw(t){paint(stage,point.project,t,id=>studioPath('/media/'+encodeURIComponent(id)));}
    const total=duration(point.project);
    const position=element('input');position.type='range';position.min=0;position.max=total;position.step=.02;
    position.value=Math.min(.5,total);position.setAttribute('aria-label','查看这版视频的时间点');position.oninput=()=>draw(+position.value);
    const visual=element('div',undefined,'history-canvas');
    visual.style.aspectRatio=point.project.ratio.replace(':',' / ');
    visual.append(stage);draw(+position.value);
    const script=point.script?.text||point.script?.narration;
    const audio=point.narration?.asset?element('audio'):null;
    if(audio){audio.controls=true;audio.preload='none';audio.src=studioPath('/media/'+encodeURIComponent(point.narration.asset));}
    const headline=element('h3',date(point.saved)+' · '+point.actor+' · '+point.title);
    preview.replaceChildren(headline,visual,field('拖动查看画面',position));
    if(audio)preview.append(audio);
    if(script)preview.append(element('p',script.slice(0,1200)));
    if(opts.canEdit===false)return;
    preview.append(actions(
      button('另做一版',async()=>{
        const name=element('input');name.value=point.project.name.slice(0,86)+' · 另做一版';
        const values=await opts.confirm('另做一版',[['新视频名称',name]],{confirm:'创建视频'});
        if(!values)return;
        const fromMessage=[opts.before,opts.after].includes(number)?opts.message:'';
        const result=await api('history-copy',{id:opts.id,number,name:values[0],message:fromMessage,chat_channel:opts.chatChannel||'main'});
        dialog.close();await opts.onOpen(result.id);
      },'primary'),
      !opts.inherited?button('恢复成这版',async()=>{
        const confirmed=await opts.confirm('把当前视频恢复成这版？',[],
          {description:'当前视频会改回预览中的样子。现在这一版可以从历史里找回。',confirm:'恢复成这版'});
        if(!confirmed)return;
        const result=await api('history-restore',{id:opts.id,number,latest,chat_channel:opts.chatChannel||'main'});
        dialog.close();await opts.onOpen(result.id);
      }):null
    ));
  }
  search.addEventListener('keydown',event=>{if(event.key==='Enter')refresh().catch(error=>feedback.textContent=error.message);});
  await refresh();
  if(opts.before||opts.after){
    if(opts.before&&opts.after&&opts.before!==opts.after){
      list.prepend(actions(button('改动前',()=>choose(opts.before)),button('改动后',()=>choose(opts.after))));
    }
    await choose(opts.after||opts.before);
  }
}
