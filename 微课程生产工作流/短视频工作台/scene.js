export const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
const ms = time => +time.toFixed(3);

export function* shotWindows(project) {
  let cursor = 0;
  for (const shot of project.scenes) {
    const start = shot.start ?? cursor;
    const end = ms(start + shot.duration);
    yield {shot,start,end};
    cursor = Math.max(cursor,end);
  }
}

export function duration(project) {
  let total = project.canvas_duration ?? 0;
  for (const {end} of shotWindows(project)) total = Math.max(total,end);
  return total;
}

export function shotStart(project,shot) {
  for (const window of shotWindows(project)) if (window.shot === shot) return window.start;
}

const fittedText = new WeakMap();
const svgNS = 'http://www.w3.org/2000/svg';
export const pathShapes = new Set(['line','ring','arc','check']);
const shapeClips = {
  triangle:'polygon(50% 0,100% 100%,0 100%)',
  diamond:'polygon(50% 0,100% 50%,50% 100%,0 50%)',
  hexagon:'polygon(22% 0,78% 0,100% 50%,78% 100%,22% 100%,0 50%)',
};
const arrowClip = {
  right:'polygon(0 42%,70% 42%,70% 7%,100% 50%,70% 93%,70% 58%,0 58%)',
  left:'polygon(100% 42%,30% 42%,30% 7%,0 50%,30% 93%,30% 58%,100% 58%)',
  down:'polygon(42% 0,42% 70%,7% 70%,50% 100%,93% 70%,58% 70%,58% 0)',
  up:'polygon(42% 100%,42% 30%,7% 30%,50% 0,93% 30%,58% 30%,58% 100%)',
};

const linePaths = {right:'M 6 50 H 94',left:'M 94 50 H 6',down:'M 50 6 V 94',up:'M 50 94 V 6'};
const pointOnArc = (radius,angle) => [50+radius*Math.cos(angle),50+radius*Math.sin(angle)];

function arcPath(radius,start,sweep) {
  const first=pointOnArc(radius,start), last=pointOnArc(radius,start+sweep);
  return 'M '+first.join(' ')+' A '+radius+' '+radius+' 0 '+(sweep>Math.PI?1:0)+' 1 '+last.join(' ');
}

function ringPath(radius,start) {
  const first=pointOnArc(radius,start).join(' '), opposite=pointOnArc(radius,start+Math.PI).join(' ');
  const half=' A '+radius+' '+radius+' 0 0 1 ';
  return 'M '+first+half+opposite+half+first;
}

export function paintShape(element, shape, color, progress=1, radius='0px') {
  const kind=shape.shape || 'rect', direction=shape.motion_direction || 'right';
  const outlined=pathShapes.has(kind);
  element.style.backgroundColor=outlined?'transparent':color;
  element.style.borderRadius=kind==='ellipse'?'50%':kind==='pill'?'2000px':radius;
  element.style.clipPath=kind==='arrow'?arrowClip[direction]:shapeClips[kind]||'';
  if(!outlined){
    element.firstElementChild?.remove();
    return;
  }
  let graphic=element.firstElementChild;
  if(!graphic){
    graphic=document.createElementNS(svgNS,'svg');
    graphic.setAttribute('viewBox','0 0 100 100');
    graphic.setAttribute('preserveAspectRatio','none');
    graphic.setAttribute('aria-hidden','true');
    const stroke=document.createElementNS(svgNS,'path'), head=document.createElementNS(svgNS,'path');
    stroke.setAttribute('pathLength','1');
    stroke.setAttribute('fill','none');
    stroke.setAttribute('stroke-linecap','round');
    stroke.setAttribute('stroke-linejoin','round');
    graphic.append(stroke,head);element.append(graphic);
  }
  const [stroke,head]=graphic.children;
  const width=shape.stroke_width??7;
  const size=kind==='arc'?Math.max(18,50-width*1.65):50-width*.65;
  const start=(shape.arc_start??-90)*Math.PI/180;
  const sweep=(shape.arc_sweep??245)*Math.PI/180;
  const path=kind==='ring'?ringPath(size,start)
    :kind==='arc'?arcPath(size,start,sweep):kind==='check'?'M 13 54 L 39 79 L 87 22':linePaths[direction];
  if(stroke.getAttribute('d')!==path)stroke.setAttribute('d',path);
  stroke.setAttribute('stroke',color);
  stroke.setAttribute('stroke-width',width);
  stroke.style.strokeDasharray=progress<1?'1 1':'none';
  stroke.style.strokeDashoffset=1-progress;
  graphic.style.visibility=progress>0?'visible':'hidden';
  if(kind==='arc'){
    const angle=start+sweep*progress;
    const [x,y]=pointOnArc(size,angle);
    const dx=-Math.sin(angle),dy=Math.cos(angle);
    const tip=Math.max(3,width*1.42), flank=Math.max(2.2,width*.78);
    head.setAttribute('d','M '+[x+dx*tip,y+dy*tip].join(' ')+' L '+
      [x-dx*tip+dy*flank,y-dy*tip-dx*flank].join(' ')+' L '+
      [x-dx*tip-dy*flank,y-dy*tip+dx*flank].join(' ')+' Z');
    head.setAttribute('fill',color);
  }else if(head.hasAttribute('d'))head.removeAttribute('d');
}

export function shotAt(project, time) {
  let earliest, previous, active, lastEnding;
  for (const window of shotWindows(project)) {
    if (!earliest || window.start < earliest.start) earliest = window;
    if (!lastEnding || window.end > lastEnding.end || window.end === lastEnding.end && window.start >= lastEnding.start) lastEnding = window;
    if (time < window.start) continue;
    if (!previous || window.start >= previous.start) previous = window;
    if (time < window.end && (!active || window.start >= active.start)) active = window;
  }
  if (!active && time === lastEnding.end && time >= (project.canvas_duration ?? 0)) active = lastEnding;
  const {shot,start} = active || previous || earliest;
  return {shot,offset:start,local:clamp(time-start,0,shot.duration-.000001),gap:!active};
}

export function position(layer, time) {
  const keys = layer.keys;
  if (!keys.length) return {x: layer.x, y: layer.y};
  const before = keys.findLast(key => key.t <= time);
  const after = keys.find(key => key.t > time);
  if (!before || !after) return before || after;
  const mix = (time - before.t) / (after.t - before.t);
  return {x: before.x + (after.x - before.x) * mix, y: before.y + (after.y - before.y) * mix};
}

function changeApplies(change, time) {
  return time + .00049 >= change.start && time + .00049 < change.end;
}

export function overrideAt(item, time, field) {
  return item.changes?.findLast(change => changeApplies(change,time) && Object.hasOwn(change.fields,field))?.fields;
}

export function layerText(layer, shot, override, time=0) {
  if(override!=null)return override;
  if(layer.text_source==='shot_title')return shot.name;
  if(layer.text_source==='title_initial'){
    const title=shot.layers.find(item=>item.template_field==='title');
    const value=title ? (atTime(title,time).text ?? title.text) : shot.name;
    return /^\s*([^\s·：:])\s*[·：:]/u.exec(value)?.[1] || layer.text;
  }
  return layer.text;
}

function atTime(item, time) {
  const fields = {};
  for (const patch of item.changes || []) {
    if (changeApplies(patch,time)) Object.assign(fields, patch.fields);
  }
  return fields;
}

function animated(layer, name, time, fallback) {
  const keys = layer.keys.filter(key => key[name] != null);
  if (!keys.length) return layer[name] ?? fallback;
  const first = keys.findLast(key => key.t <= time);
  const next = keys.find(key => key.t > time);
  if (!first || !next) return (first || next)[name];
  return first[name] + (next[name] - first[name]) * (time - first.t) / (next.t - first.t);
}

function positionMedia(media, frame) {
  media.style.left = frame ? (frame.x/19.2)+'%' : '';
  media.style.top = frame ? (frame.y/10.8)+'%' : '';
  media.style.width = frame ? (frame.w/19.2)+'%' : '';
  media.style.height = frame ? (frame.h/10.8)+'%' : '';
}

function backgroundVideo(stage, shot, local, assetUrl) {
  let video = stage.querySelector('.shot-video');
  if (!shot.asset) {video?.remove();return;}
  if (!video) {
    video = document.createElement('video');
    video.className = 'shot-video';
    video.muted = true;
    video.playsInline = true;
    video.preload = 'auto';
    const backdrop = stage.querySelector('.shot-backdrop');
    if (backdrop) backdrop.after(video);
    else stage.prepend(video);
  }
  const url = assetUrl(shot.asset);
  video.style.objectFit = shot.fit || 'contain';
  positionMedia(video, shot.media_frame);
  const target = (shot.offset || 0) + local;
  const sync = () => {
    const wanted = Math.min(target, Math.max(0, video.duration - .012));
    if (Number.isFinite(wanted) && Math.abs(video.currentTime - wanted) > .009) video.currentTime = wanted;
  };
  if (video.getAttribute('src') !== url) video.src = url;
  if (video.readyState >= 1) sync();
  video.onloadedmetadata = sync;
}

function backgroundImage(stage, background, assetUrl, frame) {
  let image = stage.querySelector('.shot-backdrop');
  if (!background?.asset) {image?.remove();return;}
  if (!image) {
    image = document.createElement('img');
    image.className = 'shot-backdrop';
    image.alt = '';image.draggable = false;
    stage.prepend(image);
  }
  const url = assetUrl(background.asset);
  if (image.getAttribute('src') !== url) image.src = url;
  image.style.objectFit = background.fit || 'cover';
  positionMedia(image, frame);
}

function fitText(el, layer, viewport) {
  const signature = JSON.stringify([layer.text, layer.size, layer.weight, layer.font, layer.w, layer.h, viewport]);
  if (fittedText.get(el) === signature) return;
  el.style.fontSize = (layer.size / 19.2) + 'cqw';
  const {clientWidth, clientHeight} = el;
  if (!clientWidth || !clientHeight) return;
  const fits = () => el.scrollHeight <= clientHeight && el.scrollWidth <= clientWidth;
  if (!fits()) {
    let low = 0, high = layer.size;
    while (high - low > .5) {
      const size = (low + high) / 2;
      el.style.fontSize = (size / 19.2) + 'cqw';
      if (fits()) low = size;
      else high = size;
    }
    el.style.fontSize = (low / 19.2) + 'cqw';
  }
  fittedText.set(el, signature);
  if (document.fonts.status === 'loading') {
    document.fonts.ready.then(() => {
      if (!el.isConnected || el.hidden || fittedText.get(el) !== signature) return;
      fittedText.delete(el);
      fitText(el, layer, viewport);
    });
  }
}

function visibleAt(layer, patch, time) {
  return !(patch.hidden ?? layer.hidden) && time >= layer.start - .00049 && time + .00049 < layer.end;
}

function boundsAt(layer, patch, time) {
  const xy=position(layer,time), scale=patch.scale ?? animated(layer,'scale',time,1);
  const w=patch.w ?? layer.w, h=patch.h ?? layer.h;
  return [(patch.x ?? xy.x)+(patch.dx||0)+(w-w*scale)/2,
    (patch.y ?? xy.y)+(patch.dy||0)+(h-h*scale)/2,w*scale,h*scale];
}

function coveredWatermark(shot, watermark, patch, time) {
  if(shot.asset)return true;
  const [x,y,w,h]=boundsAt(watermark,patch,time);
  let area=0;
  for(const layer of shot.layers){
    if(layer.watermark||layer.preview_only||layer.chapter||['header','footer'].includes(layer.template_field))continue;
    const change=atTime(layer,time);
    if(!visibleAt(layer,change,time) || (change.opacity ?? animated(layer,'opacity',time,1))<.03)continue;
    if(layer.type==='text'&&!layerText(layer,shot,change.text,time).trim())continue;
    const [a,b,width,height]=boundsAt(layer,change,time);
    area+=Math.max(0,Math.min(x+w,a+width)-Math.max(x,a))*Math.max(0,Math.min(y+h,b+height)-Math.max(y,b));
    if(area/(w*h)>watermark.hide_overlap)return true;
  }
  return false;
}

function chapterAt(shot, time=0) {
  const entries=shot.layers.filter(item=>item.chapter?.part==='label');
  if(!entries.length)return null;
  const glyph=shot.layers.find(item=>item.template_field==='watermark');
  const text=glyph ? layerText(glyph,shot,atTime(glyph,time).text,time) : '';
  return entries.find(item=>item.chapter.key===text)?.chapter ?? entries[0].chapter;
}

function observedChapter(timing, time) {
  if (!timing?.length) return null;
  const index = timing.findIndex(row => row.t > time);
  if (index < 0) return timing.at(-1);
  if (index === 0) return timing[0];
  const earlier = timing[index - 1], later = timing[index];
  if (earlier.active !== later.active) return earlier;
  const mix = (time - earlier.t) / (later.t - earlier.t);
  return {active: earlier.active, fills: earlier.fills.map((fill, i) => fill + (later.fills[i] - fill) * mix)};
}

function chapterProgress(project, shot, local, active, preview) {
  if(preview)return .3;
  const current=project.scenes.indexOf(shot);
  const sameChapter=scene=>!scene.chapter_timing?.length && chapterAt(scene)?.key===active.key;
  let before=0, total=shot.duration;
  for(let i=current-1;i>=0 && sameChapter(project.scenes[i]);i--)before+=project.scenes[i].duration;
  for(let i=current+1;i<project.scenes.length && sameChapter(project.scenes[i]);i++)total+=project.scenes[i].duration;
  return clamp((before+local)/(before+total),0,1);
}

function paintEpisodeProgress(stage, project, shot, time) {
  let footer=stage.querySelector('.episode-progress');
  if (!project.episode) {footer?.remove();return;}
  const timeline=new Map(project.episode.chapters.map(({id,name})=>[id,{name,total:0,played:0}]));
  let active;
  for (const {shot:scene,start,end} of shotWindows(project)) {
    const section=timeline.get(scene.episode_chapter) || timeline.values().next().value;
    section.total+=scene.duration;
    section.played+=clamp(time-start,0,end-start);
    if (scene===shot) active=section;
  }
  const sections=[...timeline.values()].filter(item=>item.total>0);
  const names=JSON.stringify(sections.map(section=>section.name));
  if (!footer) {
    footer=document.createElement('div');
    footer.className='episode-progress';
    stage.append(footer);
  }
  if (footer.dataset.names!==names) {
    footer.dataset.names=names;
    footer.replaceChildren(...sections.map(({name})=>{
      const item=document.createElement('div'), label=document.createElement('span'), rail=document.createElement('div');
      label.textContent=name;label.title=name;
      rail.append(document.createElement('i'));
      item.append(label,rail);
      return item;
    }));
  }
  footer.style.setProperty('--chapter-fill',project.progress_bar?.color || '#2FA37E');
  sections.forEach((section,i)=>{
    const item=footer.children[i];
    item.classList.toggle('current',section===active);
    item.classList.toggle('complete',section!==active&&section.played>=section.total);
    item.lastElementChild.firstElementChild.style.transform=`scaleX(${clamp(section.played/section.total,0,1).toFixed(3)})`;
  });
}

function beatFocus(shot, time) {
  const labels = new Map(), accents = new Map(), focus = new Map();
  for (const layer of shot.layers) {
    if (!layer.group || !['label','accent'].includes(layer.beat?.part)) continue;
    const patch = atTime(layer, time);
    if (layer.beat.part === 'accent' && !(patch.hidden ?? layer.hidden)) {
      accents.set(layer.beat.id, patch.color ?? layer.color);
    }
    if (layer.beat.part === 'label' && visibleAt(layer, patch, time)) {
      const list = labels.get(layer.group) || [];
      list.push(layer);
      labels.set(layer.group, list);
    }
  }
  for (const [group, list] of labels) {
    list.sort((a,b)=>b.start-a.start);
    const [current, previous] = list;
    const mix = clamp((time-current.start)/.15,0,1);
    focus.set(group, {current:current.beat.id, previous:previous?.beat.id, mix});
  }
  return {focus, accents};
}

const blankCanvas = {bg:'#101b17',layers:[]};

export function paint(stage, project, time, assetUrl, selected = '') {
  const frame = shotAt(project,time);
  const {local} = frame;
  const shot = frame.gap ? blankCanvas : frame.shot;
  const viewport = stage.clientWidth + 'x' + stage.clientHeight;
  const change = shot.changes?.findLast(item => changeApplies(item,local) &&
    (Object.hasOwn(item.fields,'bg') || Object.hasOwn(item.fields,'background')))?.fields;
  const override = change?.bg;
  const backdrop = change?.background || project.background || shot.background;
  const baseColor=override || backdrop?.color || shot.bg;
  stage.style.background = baseColor;
  backgroundImage(stage, override ? null : backdrop, assetUrl, shot.media_frame);
  backgroundVideo(stage, shot, local, assetUrl);
  const preview=stage.dataset.templatePreview==='true';
  const observed=project.episode ? null : observedChapter(shot.chapter_timing,local);
  const chapter=project.episode || observed ? null : chapterAt(shot,local);
  const progress=chapter ? chapterProgress(project,shot,local,chapter,preview) : 0;
  const {focus, accents} = beatFocus(shot, local);
  for (const previous of [...stage.children]) {
    if (previous.dataset.id && !shot.layers.some(layer => layer.id === previous.dataset.id)) previous.remove();
  }
  shot.layers.forEach((layer, order) => {
    const patch = atTime(layer, local);
    const visibleLayer = {...layer, ...patch};
    let el = [...stage.children].find(child => child.dataset.id === layer.id);
    if (!el) {
      el = document.createElement(layer.type === 'image' ? 'img' : 'div');
      el.dataset.id = layer.id;
      if (layer.type === 'image') {
        el.alt = '';
        el.draggable = false;
      }
      stage.append(el);
    }
    if (layer.type === 'image') {
      const source=assetUrl(visibleLayer.asset);
      if (el.getAttribute('src') !== source) el.src = source;
      el.style.objectFit = visibleLayer.fit || 'contain';
      el.style.objectPosition = '50% ' + (visibleLayer.focus_y ?? 50) + '%';
    }
    let visible = visibleAt(layer,patch,local) && (!layer.preview_only||preview) && !(project.episode&&layer.chapter);
    if(layer.hide_overlap && layer.id!==selected && visible && coveredWatermark(shot,layer,patch,local))visible=false;
    if(layer.chapter && (chapter || observed)){
      const current=observed ? layer.chapter.order===observed.active : layer.chapter.key===chapter.key;
      const completed=observed ? (observed.fills[layer.chapter.order] ?? 0)>=1 && !current : layer.chapter.order<chapter.order;
      if(layer.chapter.part==='highlight')visible=visible&&current;
      if(layer.chapter.part==='fill'){
        const fill=observed ? observed.fills[layer.chapter.order] ?? 0 : completed ? 1 : current ? progress : 0;
        visibleLayer.w*=fill;
        visible=visible&&fill>0;
      }
      if(layer.chapter.part==='label'){
        visibleLayer.color=current ? '#ffffff' : completed ? '#bfbfbf' : visibleLayer.color;
        if(current)visibleLayer.weight=600;
      }
    }
    const active = visible && layer.id === selected;
    el.hidden = !visible;
    const p = clamp((local - layer.start) / (layer.motion_duration ?? .42), 0, 1);
    const ease = layer.motion_ease === 'smooth' ? p*p*(3-2*p) : 1 - (1 - p) ** 3;
    const distance = active ? 0 : (1 - ease) * (layer.motion_distance ?? 2);
    const direction = layer.motion_direction || 'right';
    const dx = layer.motion === 'slide' ? ({right:-distance,left:distance}[direction] ?? 0) : 0;
    const dy = layer.motion === 'rise' ? distance : layer.motion === 'slide'
      ? ({up:distance,down:-distance}[direction] ?? 0) : 0;
    const tracing = layer.motion === 'trace' && layer.type === 'shape' && pathShapes.has(visibleLayer.shape);
    const reveal = (layer.motion === 'reveal' || layer.motion === 'trace' && !tracing) && !active && p < 1;
    const edge = ease * 100 + '%';
    const maskDirection = ({up:'top',down:'bottom'}[direction] || direction);
    const beat = layer.beat, playingBeat = focus.get(layer.group);
    const emphasis = !beat?.part || !playingBeat ? 0 : beat.id === playingBeat.current ? playingBeat.mix
      : beat.id === playingBeat.previous ? 1-playingBeat.mix : 0;
    const panelFocus = beat?.part === 'panel' && emphasis > 0;
    const tint = panelFocus && (accents.get(beat.id) || '#8a9a91');
    const accentPart = beat?.part === 'accent' || beat?.part === 'connector';
    const emphasisOpacity = accentPart && playingBeat ? .59 + .41*emphasis : 1;
    const settle=1+2.4*(p-1)**3+1.4*(p-1)**2;
    const entryScale=active ? 1 : layer.motion==='zoom' ? .8+.2*ease : layer.motion==='pop' ? .74+.26*settle : 1;
    const flip=layer.motion==='flip' && !active && p<1?'perspective(65cqw) rotateX('+(-37*(1-ease))+'deg) ':'';
    const xy = position(layer, local);
    Object.assign(el.style, {
      zIndex: order + 1,
      left: (((patch.x ?? xy.x) + (patch.dx || 0)) / 19.2) + '%',
      top: (((patch.y ?? xy.y) + (patch.dy || 0)) / 10.8) + '%',
      width: (visibleLayer.w / 19.2) + '%', height: (visibleLayer.h / 10.8) + '%',
      color: visibleLayer.color,
      boxShadow: panelFocus ? 'inset 0 0 0 .19cqw color-mix(in srgb,' + tint + ' ' + (80*emphasis) + '%,transparent)' : '',
      maskImage: reveal ? 'linear-gradient(to ' + maskDirection + ',#000 ' + edge + ',transparent ' + edge + ')' : '',
      opacity: (active || layer.motion === 'none' || layer.motion === 'reveal' || layer.motion === 'trace' ? 1 : ease) *
        (active ? 1 : emphasisOpacity) *
        (patch.opacity ?? (preview && layer.watermark ? layer.opacity : animated(layer, 'opacity', local, 1))),
      transform: flip + 'translate(' + dx + 'cqw,' + dy + 'cqw) scale(' +
        entryScale * (patch.scale ?? animated(layer, 'scale', local, 1)) + ')',
      outline: active ? '1.5px solid #eaff7b' : '',
      fontWeight: visibleLayer.weight, textAlign: visibleLayer.align
    });
    el.className = 'element ' + layer.type + (layer.watermark ? ' watermark' : '') +
      (layer.template_field === 'title' ? ' template-title' : '') + (visibleLayer.font==='serif' ? ' serif' : '') +
      (layer.chapter?.part === 'label' ? ' chapter-label' : '');
    const radius=(visibleLayer.radius / 19.2) + 'cqw';
    if(layer.type==='shape'){
      const background=panelFocus?'color-mix(in srgb,'+tint+' '+(12*emphasis)+'%,'+visibleLayer.color+')':visibleLayer.color;
      paintShape(el,visibleLayer,background,tracing&&!active?ease:1,radius);
    }else el.style.borderRadius=radius;
    if (layer.type === 'text') {
      visibleLayer.text = layerText(layer, shot, patch.text, local);
      if (el.textContent !== visibleLayer.text) el.textContent = visibleLayer.text;
      if (visible) fitText(el, visibleLayer, viewport);
    }
  });
  const caption = project.captions.find(cue => time >= cue.start && time < cue.end);
  let subtitle = stage.querySelector('.subtitle');
  if (caption && !shot.recreation_pending) {
    if (!subtitle) {
      subtitle = document.createElement('div');
      subtitle.className = 'subtitle';
      stage.append(subtitle);
    }
    const aboveFooter=Boolean(project.episode)||shot.layers.some(layer=>
      layer.template_field==='footer' && layer.y>=930 && layer.text && !layer.hidden && local>=layer.start && local<layer.end);
    subtitle.classList.toggle('above-footer',aboveFooter);
    const rgb=parseInt(baseColor.slice(1),16);
    const brightness=(rgb>>16)*.213+((rgb>>8)&255)*.715+(rgb&255)*.072;
    subtitle.classList.toggle('light-caption',aboveFooter && !shot.asset &&
      (!backdrop?.asset || Boolean(override)) && brightness>=165);
    const style={...shot.caption_style};
    for(const patch of shot.changes||[]){
      if(patch.fields.caption_style&&changeApplies(patch,local))Object.assign(style,patch.fields.caption_style);
    }
    if(project.episode&&style.top>=930)delete style.top;
    subtitle.classList.toggle('fixed-caption',style.top!=null);
    subtitle.style.top=style.top!=null ? (style.top/10.8)+'%' : '';
    subtitle.style.color=style.color || '';
    subtitle.style.fontSize=style.size!=null ? (style.size/19.2)+'cqw' : '';
    subtitle.style.fontWeight=style.weight || '';
    if (subtitle.textContent !== caption.text) subtitle.textContent = caption.text;
  } else subtitle?.remove();
  let bar = stage.querySelector('.video-progress');
  paintEpisodeProgress(stage, project, shot, time);
  if (!project.progress_bar || project.episode || preview) {
    bar?.remove();
  } else {
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'video-progress';
      bar.setAttribute('aria-hidden','true');
      bar.append(document.createElement('div'));
      stage.append(bar);
    }
    bar.firstElementChild.style.width = (100 * clamp(time / duration(project), 0, 1)).toFixed(3) + '%';
    bar.firstElementChild.style.backgroundColor = project.progress_bar.color;
  }
}

export function makeStage(project) {
  const stage = document.createElement('div');
  stage.className = 'stage';
  stage.style.aspectRatio = project.ratio === '9:16' ? '9 / 16' : '16 / 9';
  return stage;
}
