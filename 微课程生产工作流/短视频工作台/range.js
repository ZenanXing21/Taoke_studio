import {clamp,duration,shotWindows} from './scene.js';

const $ = id => document.getElementById(id);
const frame = seconds => +(Math.round(seconds * 30) / 30).toFixed(3);

export function rangeController({get, apply, preview, chat, changed, seek, report, api, format, pixels}) {
  let enabled = false, scope, selected = new Set(), proposal, showing = false, request = 0;
  const timeline = $('timeline-content');
  const button = $('range-tool');
  const tracks = $('range-tracks');
  const frameButton = $('range-frame');

  function options() {
    const context = get();
    if (!context.project || !scope) return [];
    const result = [{id:'main',name:'主画面',locked:true},{id:'mg',name:'MG · 新增元素'}];
    for (const {shot,start:offset,end} of shotWindows(context.project)) {
      if (offset < scope.end && end > scope.start) {
        if (!shot.locked) result[0].locked = false;
        const groups = new Map((shot.groups || []).map(group => [group.id,group]));
        for (const group of groups.values()) result.push({id:'group:'+group.id,
          name:shot.name+' / '+group.name+' · 组',locked:group.locked});
        for (const layer of shot.layers) {
          if (offset + layer.start >= scope.end || offset + layer.end <= scope.start) continue;
          let group = groups.get(layer.group), locked = Boolean(layer.locked);
          const name = [shot.name,group?.name,layer.name].filter(Boolean).join(' / ');
          while (group) {locked ||= group.locked;group = groups.get(group.parent);}
          result.push({id:'layer:'+layer.id,name,locked});
        }
      }
    }
    for (const clip of context.project.audio) {
      if (clip.start < scope.end && clip.end > scope.start) result.push({
        id:'audio:'+clip.id,name:context.audioName(clip),locked:clip.locked,reviewable:clip.role==='voice'
      });
    }
    if (context.project.captions.some(cue => cue.start < scope.end && cue.end > scope.start)) {
      result.push({id:'captions',name:'字幕',locked:context.project.captions_locked,reviewable:true});
    }
    return result;
  }

  const selectable = item => !item.locked || item.reviewable;
  function selection() {
    if (!enabled || !scope) return null;
    const allowed = options().filter(item => selected.has(item.id) && selectable(item));
    return {...scope,tracks:allowed.map(item=>item.id),names:allowed.map(item=>item.name)};
  }
  const updateChat = () => changed?.(selection());

  function clearProposal() {
    request++;
    proposal = undefined;
    showing = false;
    $('range-on').textContent = '查看修改';
    $('range-apply').hidden = true;
    $('range-on').hidden = true;
    $('range-original').hidden = true;
    $('range-summary').textContent = '';
    preview(null);
  }

  function showScope() {
    const all = options();
    tracks.replaceChildren();
    for (const item of all) {
      const line = document.createElement('label');
      line.className = 'range-track-option';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = selected.has(item.id) && selectable(item);
      box.disabled = !selectable(item);
      box.addEventListener('change', () => toggle(item.id));
      line.append(box, document.createTextNode(item.name + (item.locked ? item.reviewable?' · 对话审核':' · 已锁定' : '')));
      tracks.append(line);
    }
    $('range-label').textContent = scope ? format(scope.start) + '–' + format(scope.end) : '在时间线上拖选时间段';
    if (scope) {
      $('range-start').value = scope.start;
      $('range-end').value = scope.end;
    }
    $('range-start').disabled = $('range-end').disabled = !scope;
    $('range-generate').disabled = !scope || !all.some(item => selected.has(item.id) && !item.locked);
    $('range-chat').disabled = !scope || !all.some(item => selected.has(item.id) && selectable(item));
    $('range-all').disabled = !scope;
    frameButton.hidden = !scope || ![...shotWindows(get().project)].some(({shot,start,end}) =>
      shot.asset && !shot.locked && start <= scope.start + .001 && end >= scope.end - .001);
    frameButton.disabled = !get().frameEdit || !selected.has('main') || !selected.has('mg');
    frameButton.title = get().frameEdit ? '提取所选镜头的一帧，生成可预览的 MG 图层'
      : '需要配置百炼或火山方舟的视觉模型';
  }

  function decorate() {
    const scale = pixels();
    timeline.classList.toggle('range-mode',enabled);
    for (const row of timeline.querySelectorAll('[data-track-id]')) {
      const id = row.dataset.trackId;
      const active = Boolean(enabled && scope && selected.has(id));
      row.classList.toggle('scope-active',active);
      if (scope) {
        row.style.setProperty('--scope-start',scope.start*scale+'px');
        row.style.setProperty('--scope-width',(scope.end-scope.start)*scale+'px');
      }
    }
    const ruler = timeline.querySelector('.ruler .track-body');
    if (ruler) {
      ruler.classList.toggle('scope-ruler',!!(enabled && scope));
      if (scope) {
        ruler.style.setProperty('--scope-start',scope.start*scale+'px');
        ruler.style.setProperty('--scope-width',(scope.end-scope.start)*scale+'px');
      }
    }
  }

  function toggle(id) {
    if (!scope || !options().some(item => item.id === id && selectable(item))) return;
    if (selected.has(id)) selected.delete(id); else selected.add(id);
    clearProposal();decorate();showScope();updateChat();
  }

  function setEnabled(value) {
    enabled = value;
    button.setAttribute('aria-pressed',String(value));
    if (value) {
      $('range-pane').hidden = false;
      $('inspector').hidden = true;
      $('inspector-title').textContent = 'AI 修改';
      showScope();
    } else {
      $('range-pane').hidden = true;
      $('inspector').hidden = false;
      $('inspector-title').textContent = '属性检查器';
      clearProposal();
    }
    decorate();updateChat();
  }

  function updateBoundaries() {
    try {
      const start = frame(Number($('range-start').value)), end = frame(Number($('range-end').value));
      if (!scope || !Number.isFinite(start) || !Number.isFinite(end) ||
          start < 0 || start >= end || end > duration(get().project)) throw Error('时间范围无效');
      scope = {start,end};
      clearProposal();decorate();showScope();updateChat();
    } catch (error) {report(error.message);showScope();}
  }

  function targetTime(event) {
    const body = timeline.querySelector('.ruler .track-body');
    return clamp(frame((event.clientX-body.getBoundingClientRect().left)/pixels()),0,duration(get().project));
  }

  timeline.addEventListener('pointerdown', event => {
    if (!enabled || event.button !== 0 || !event.target.closest('.track')) return;
    event.preventDefault();event.stopImmediatePropagation();
    const row = event.target.closest('[data-track-id]');
    const id = row?.dataset.trackId;
    const anchor = targetTime(event), x = event.clientX, y = event.clientY;
    const canDrag = !!event.target.closest('.track-body');
    const old = scope, oldTracks = selected;
    let moved = false;
    timeline.setPointerCapture(event.pointerId);
    const move = next => {
      if (!canDrag || Math.abs(next.clientX-x) < 4 && !moved) return;
      if (!moved) {clearProposal();moved = true;}
      const point = targetTime(next);
      if (point === anchor) return;
      scope = {start:Math.min(anchor,point),end:Math.max(anchor,point)};
      selected = new Set(options().filter(selectable).map(item => item.id));
      decorate();
    };
    const release = next => {
      timeline.removeEventListener('pointermove',move);
      timeline.removeEventListener('pointerup',release);
      timeline.removeEventListener('pointercancel',release);
      if (next.type === 'pointercancel') {scope = old;selected = oldTracks;}
      else if (!moved && Math.hypot(next.clientX-x,next.clientY-y) < 5) {
        if (id) toggle(id); else seek(anchor);
      }
      decorate();showScope();updateChat();
    };
    timeline.addEventListener('pointermove',move);
    timeline.addEventListener('pointerup',release);
    timeline.addEventListener('pointercancel',release);
  },true);
  timeline.addEventListener('click',event => {
    if (enabled && event.target.closest('.track')) {
      event.preventDefault();event.stopImmediatePropagation();
    }
  },true);
  button.onclick = () => setEnabled(!enabled);
  $('range-close').onclick = () => setEnabled(false);
  $('range-start').onchange = $('range-end').onchange = updateBoundaries;
  $('range-prompt').oninput = clearProposal;
  $('range-all').onclick = () => {
    selected = new Set(options().filter(selectable).map(item => item.id));
    clearProposal();decorate();showScope();updateChat();
  };

  async function generateProposal(sourceFrame) {
    const context = get(), prompt = $('range-prompt').value.trim();
    if (!scope || !prompt) {report('请先框选一段并输入修改意见');return;}
    clearProposal();
    const ticket = request;
    $('range-generate').disabled = frameButton.disabled = true;
    $('range-summary').textContent = '正在生成局部修改…';
    try {
      const allowed = options().filter(item => selected.has(item.id) && !item.locked).map(item => item.id);
      const result = await api('range-proposal',{folder:context.folder,project:context.project,...scope,tracks:allowed,
        prompt,...(sourceFrame ? {source_frame:true} : {})});
      if (ticket !== request) return;
      if (context.version !== get().version || context.id !== get().id) throw Error('工程已变动，请重新生成提案');
      proposal = {...result,version:context.version,id:context.id};
      showing = true;
      $('range-summary').textContent = result.summary.join('；');
      $('range-apply').hidden = $('range-on').hidden = $('range-original').hidden = false;
      seek(Math.min(scope.end-.001, (scope.start+scope.end)/2),false);
      preview(result.project);
    } catch (error) {
      if (ticket === request) {report(error.message);$('range-summary').textContent = error.message;}
    } finally {showScope();}
  }
  $('range-generate').onclick = () => generateProposal(false);
  $('range-chat').onclick = () => {
    const current = selection();
    if (!current?.tracks.length) return;
    chat(current, $('range-prompt').value.trim());
  };
  frameButton.onclick = () => generateProposal(true);
  $('range-on').onclick = () => {if (proposal) {showing = true;preview(proposal.project);}};
  $('range-original').onclick = () => {showing = false;preview(null);};
  $('range-apply').onclick = () => {
    if (!proposal || proposal.id !== get().id || proposal.version !== get().version) {
      report('工程已变动，请重新生成提案');clearProposal();return;
    }
    const output = proposal.project;
    clearProposal();
    apply(output);
    $('range-summary').textContent = '已应用到所选时间段';
    showScope();
  };
  return {
    active: () => enabled,
    selection,
    project: () => showing ? proposal?.project : null,
    decorate,
    use(start,end,ids) {
      const total=duration(get().project);
      scope={start:clamp(frame(start),0,total),end:clamp(frame(end),0,total)};
      if (scope.end<=scope.start) {scope=undefined;report('该片段太短，无法划出一帧');return;}
      selected=new Set(options().filter(item=>ids.includes(item.id)&&selectable(item)).map(item=>item.id));
      clearProposal();
      setEnabled(true);
      $('range-prompt').focus();
    },
    reset() {
      scope = undefined;selected.clear();clearProposal();
      $('range-prompt').value = '';showScope();decorate();
    },
    invalidate() {
      if (proposal) clearProposal();
      if (scope && scope.end > duration(get().project)) {
        scope = undefined;selected.clear();clearProposal();
      }
      showScope();decorate();
    }
  };
}
