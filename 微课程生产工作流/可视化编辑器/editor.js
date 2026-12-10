const $ = id => document.getElementById(id);
const frame = $('canvas');
const stage = $('stage');
const viewport = $('viewport');
const labels = {
  header: '页眉区域', headerText: '页眉文字', logo: '淘课 Logo',
  title: '小节主标题', sub: '副标题', flow: '流程整体',
  step1: '流程卡片 1', step2: '流程卡片 2', step3: '流程卡片 3',
  step1title: '卡片 1 标题', step2title: '卡片 2 标题', step3title: '卡片 3 标题',
  step1desc: '卡片 1 说明', step2desc: '卡片 2 说明', step3desc: '卡片 3 说明',
  arrow1: '箭头 1', arrow2: '箭头 2', character: '示例人物',
  interface: '操作界面', interfaceHead: '界面标题', interfaceButton: '界面按钮',
  note: '示例说明', captionArea: '字幕区域', caption: '字幕文字'
};
const targetSpecs = [
  ['header','.series-header'],['headerText','.series-name'],['logo','.series-logo'],
  ['title','.demo-title'],['sub','.demo-sub'],['flow','.demo-flow'],
  ['step1','.demo-step:nth-child(1)'],['arrow1','.demo-arrow:nth-child(2)'],
  ['step2','.demo-step:nth-child(3)'],['arrow2','.demo-arrow:nth-child(4)'],
  ['step3','.demo-step:nth-child(5)'],
  ['step1title','.demo-step:nth-child(1) b'],['step1desc','.demo-step:nth-child(1) span'],
  ['step2title','.demo-step:nth-child(3) b'],['step2desc','.demo-step:nth-child(3) span'],
  ['step3title','.demo-step:nth-child(5) b'],['step3desc','.demo-step:nth-child(5) span'],
  ['character','.demo-character'],['interface','.demo-interface'],
  ['interfaceHead','.interface-head'],['interfaceButton','.interface-button'],
  ['note','.demo-note'],['captionArea','.series-caption'],['caption','.series-caption span']
];
const shellSelectors = ['header','headerText','logo','captionArea','caption'];
let style = 'soft_light', version = 'v1', source = null, selected = null, selectedId = null;
let scale = 0.5, userZoom = null, dirty = false, drag = null;
let backgroundDataUrl = null, removeBackground = false;

function feedback(message, kind = '') {
  const box = $('feedback'); box.textContent = message; box.className = `feedback ${kind}`;
}
function rgbHex(value, fallback = '#ffffff') {
  if (!value || value === 'transparent' || value === 'rgba(0, 0, 0, 0)') return fallback;
  const match = value.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  if (!match) return /^#[0-9a-f]{6}$/i.test(value) ? value : fallback;
  return '#' + match.slice(1,4).map(n => Number(n).toString(16).padStart(2,'0')).join('');
}
function editableText(el) {
  return !!el && el.tagName !== 'IMG' && el.children.length === 0 && el.dataset.kind !== 'shape';
}
function doc() { return frame.contentDocument; }
function win() { return frame.contentWindow; }
function findNode(id) { return doc()?.querySelector(`[data-editor-id="${id}"]`); }
function markDirty() { dirty = true; $('saveBtn').textContent = '保存为待审新版 *'; }
function clearDirty() { dirty = false; $('saveBtn').textContent = '保存为待审新版'; }

async function getJson(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `请求失败：${response.status}`);
  return result;
}
async function refreshStyles(preferVersion) {
  const data = await getJson('/api/styles');
  const item = data.styles.find(x => x.style === style);
  const select = $('versionSelect'); select.innerHTML = '';
  [...item.versions].reverse().forEach(v => {
    const option = document.createElement('option');
    option.value = v.version; option.textContent = `${v.version} · ${v.status === 'approved' ? '已批准' : '待审'}`;
    select.append(option);
  });
  version = preferVersion || (item.versions.at(-1)?.version || 'v1');
  select.value = version;
}
async function loadDocument() {
  try {
    feedback('正在加载母版…');
    source = await getJson(`/api/source?style=${encodeURIComponent(style)}&version=${encodeURIComponent(version)}`);
    backgroundDataUrl = null; removeBackground = false; $('backgroundFile').value = '';
    $('backgroundStatus').textContent = source.has_background_image ? '当前版本含背景图，可选择新图替换' : '当前使用纯色或渐变底色';
    selected = null; selectedId = null; $('selectionBox').hidden = true;
    $('documentTitle').textContent = ({soft_light:'浅色 · 软技能母版',dark_practice:'深绿 · 实操母版',mixed_gradient:'渐变绿 · 认知＋实操母版'})[style];
    $('versionStatus').textContent = `${version} · ${source.preview_kind === 'conceptual_mockup' ? '配色示意待实渲' : source.status === 'approved' ? '已批准' : '待审'}`;
    frame.onload = () => {
      installTargets(); fitCanvas(); selectElement(null);
      const bg = win().getComputedStyle(doc().body).backgroundColor;
      $('pageBg').value = rgbHex(bg, '#f4f8f5');
      $('pageBg').disabled = style === 'mixed_gradient';
      $('pageBg').title = style === 'mixed_gradient' ? '渐变色停点在 theme.css 中编辑；此处单色设置已禁用' : '';
      clearDirty(); feedback('画布已就绪。拖动图层或双击文字即可修改。');
    };
    frame.src = `${source.template_url}?t=${Date.now()}`;
  } catch (error) { feedback(error.message, 'error'); }
}
function installTargets() {
  const d = doc();
  const editorStyles = d.createElement('style');
  editorStyles.textContent = '[data-editor-id]{cursor:move}[data-editor-id][contenteditable=true]{cursor:text}';
  d.head.append(editorStyles);
  for (const [id, selector] of targetSpecs) {
    const el = d.querySelector(selector);
    if (el) { el.dataset.editorId = id; if (el.tagName === 'IMG') el.draggable = false; }
  }
  d.querySelectorAll('[data-user-layer]').forEach(el => { el.dataset.editorId = el.dataset.userLayer; });
  d.addEventListener('pointerdown', onCanvasPointerDown);
  d.addEventListener('dblclick', onCanvasDoubleClick);
  d.addEventListener('click', event => {
    if (event.target === d.body || event.target.classList.contains('series-body')) selectElement(null);
  });
  renderLayers();
}
function renderLayers() {
  const list = $('layerList'); list.innerHTML = '';
  const entries = [...targetSpecs].filter(([id]) => !!findNode(id));
  doc()?.querySelectorAll('[data-user-layer]').forEach(el => entries.push([el.dataset.editorId, null]));
  $('layerCount').textContent = `${entries.length} 个`;
  entries.forEach(([id]) => {
    const button = document.createElement('button');
    button.className = `layer-item${id === selectedId ? ' active' : ''}`;
    button.innerHTML = `<span></span><small>${id.startsWith('custom-') ? '新增' : '母版'}</small>`;
    button.querySelector('span').textContent = labels[id] || findNode(id)?.textContent?.trim().slice(0,10) || '图层';
    button.onclick = () => selectElement(id);
    list.append(button);
  });
}
function selectElement(id) {
  selectedId = id;
  selected = id ? findNode(id) : null;
  $('selectedName').textContent = id ? (labels[id] || '新增图层') : '画布';
  $('pageProps').hidden = !!selected;
  $('elementProps').hidden = !selected;
  if (selected) {
    const style = win().getComputedStyle(selected), rect = selected.getBoundingClientRect();
    $('textRow').hidden = !editableText(selected);
    $('textValue').value = editableText(selected) ? selected.textContent : '';
    $('fontSize').value = Math.round(parseFloat(style.fontSize)) || 36;
    $('fontWeight').value = Number(style.fontWeight) >= 700 ? '800' : Number(style.fontWeight) >= 500 ? '600' : '400';
    $('textAlign').value = ['left','center','right'].includes(style.textAlign) ? style.textAlign : 'left';
    $('textColor').value = rgbHex(style.color, '#293f36');
    $('fillColor').value = rgbHex(style.backgroundColor, '#ffffff');
    $('posX').value = Math.round(rect.left); $('posY').value = Math.round(rect.top);
    $('sizeW').value = Math.round(rect.width); $('sizeH').value = Math.round(rect.height);
    $('deleteElement').disabled = !selected.dataset.userLayer;
    const fonts = [...$('fontFamily').options];
    $('fontFamily').value = fonts.find(x => style.fontFamily.includes(x.value.split(',')[0].replaceAll("'",'')))?.value || fonts[0].value;
  }
  updateSelection(); renderLayers();
}
function updateSelection() {
  const box = $('selectionBox');
  if (!selected || !selected.isConnected) { box.hidden = true; return; }
  const rect = selected.getBoundingClientRect();
  box.hidden = false;
  Object.assign(box.style, {left: `${rect.left}px`, top: `${rect.top}px`, width: `${rect.width}px`, height: `${rect.height}px`});
}
function onCanvasPointerDown(event) {
  const target = event.target.closest?.('[data-editor-id]');
  if (!target || event.button !== 0 || target.isContentEditable) return;
  event.preventDefault();
  selectElement(target.dataset.editorId);
  const old = target.style.translate.match(/-?\d+(?:\.\d+)?/g)?.map(Number) || [0,0];
  drag = {target, x: event.clientX, y: event.clientY, tx: old[0], ty: old[1], moved: false};
  target.setPointerCapture(event.pointerId);
  target.addEventListener('pointermove', onCanvasPointerMove);
  target.addEventListener('pointerup', onCanvasPointerUp, {once:true});
}
function onCanvasPointerMove(event) {
  if (!drag) return;
  const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
  if (Math.abs(dx) + Math.abs(dy) > 2) drag.moved = true;
  if (!drag.moved) return;
  drag.target.style.translate = `${Math.round(drag.tx + dx)}px ${Math.round(drag.ty + dy)}px`;
  const rect = drag.target.getBoundingClientRect();
  $('posX').value = Math.round(rect.left); $('posY').value = Math.round(rect.top);
  updateSelection(); markDirty();
}
function onCanvasPointerUp(event) {
  if (!drag) return;
  drag.target.removeEventListener('pointermove', onCanvasPointerMove);
  try { drag.target.releasePointerCapture(event.pointerId); } catch (_) {}
  drag = null;
}
function onCanvasDoubleClick(event) {
  const el = event.target.closest?.('[data-editor-id]');
  if (!editableText(el)) return;
  selectElement(el.dataset.editorId);
  el.contentEditable = 'true'; el.focus();
  const selection = win().getSelection(), range = doc().createRange();
  range.selectNodeContents(el); selection.removeAllRanges(); selection.addRange(range);
  el.addEventListener('blur', () => {
    el.removeAttribute('contenteditable');
    $('textValue').value = el.textContent; markDirty(); updateSelection(); renderLayers();
  }, {once:true});
}
function fitCanvas() {
  const w = Math.max(100, viewport.clientWidth - 48), h = Math.max(100, viewport.clientHeight - 48);
  const value = userZoom || Math.min(w / 1920, h / 1080, 1);
  scale = Math.max(.2, Math.min(1.25, value));
  stage.style.transform = `scale(${scale})`;
  stage.style.margin = `${-(1080 * (1-scale))/2}px ${-(1920 * (1-scale))/2}px`;
  $('zoomLabel').textContent = `${Math.round(scale * 100)}%`;
}
function applyProperty(id, property, value) {
  if (!selected) return;
  selected.style[property] = value;
  markDirty(); updateSelection();
}
function moveTo(x, y) {
  if (!selected) return;
  const rect = selected.getBoundingClientRect();
  const old = selected.style.translate.match(/-?\d+(?:\.\d+)?/g)?.map(Number) || [0,0];
  selected.style.translate = `${Math.round(old[0] + x - rect.left)}px ${Math.round(old[1] + y - rect.top)}px`;
  markDirty(); updateSelection();
}
function addLayer(kind) {
  const layer = doc().createElement('div');
  const id = `custom-${Date.now()}`;
  layer.dataset.userLayer = id; layer.dataset.editorId = id; layer.dataset.kind = kind;
  layer.className = 'editor-custom-layer';
  Object.assign(layer.style, {position:'absolute',left:'610px',top:'320px',zIndex:'10',
    width:kind === 'shape' ? '260px' : 'auto',height:kind === 'shape' ? '130px' : 'auto',
    fontSize:'38px',fontWeight:'600',color:'#293f36',background:kind === 'shape' ? '#c3d9c9' : 'transparent',
    borderRadius:kind === 'shape' ? '16px' : '0'});
  if (kind === 'text') layer.textContent = '双击编辑文字';
  doc().querySelector('.series-body').append(layer);
  selectElement(id); markDirty();
}
function serialize() {
  const d = doc(), parser = new DOMParser();
  const shell = parser.parseFromString(source.shell_html, 'text/html');
  for (const [id, selector] of targetSpecs) {
    if (!shellSelectors.includes(id)) continue;
    const live = findNode(id), target = shell.querySelector(selector);
    if (live && target) {
      if (live.hasAttribute('style')) target.setAttribute('style', live.getAttribute('style'));
      else target.removeAttribute('style');
    }
  }
  const bodyClone = d.querySelector('.series-body').cloneNode(true);
  bodyClone.querySelectorAll('[data-editor-id], [contenteditable]').forEach(el => {
    el.removeAttribute('data-editor-id'); el.removeAttribute('contenteditable');
  });
  let css = source.theme_css.replace(/\/\* visual editor:begin \*\/[\s\S]*?\/\* visual editor:end \*\//g, '').trimEnd();
  if (style !== 'mixed_gradient') {
    const bg = rgbHex(win().getComputedStyle(d.body).backgroundColor, '#f4f8f5');
    css += `\n/* visual editor:begin */\nhtml,body{background:${bg}}\n/* visual editor:end */\n`;
  }
  if (style === 'mixed_gradient') shell.body.dataset.hasImage = (backgroundDataUrl || (source.has_background_image && !removeBackground)) ? 'true' : 'false';
  return {style, from_version:version, background_image_data_url:backgroundDataUrl, remove_background:removeBackground,
    shell_html:'<!doctype html>\n' + shell.documentElement.outerHTML + '\n',
    body_html:bodyClone.innerHTML.trim() + '\n', theme_css:css,
    header_text:d.querySelector('.series-name').textContent.trim(),
    caption_text:d.querySelector('.series-caption span').textContent.trim()};
}
function overlaps(first, second, padding = 0) {
  if (!first || !second) return false;
  const a = first.getBoundingClientRect(), b = second.getBoundingClientRect();
  return a.left < b.right - padding && a.right > b.left + padding &&
         a.top < b.bottom - padding && a.bottom > b.top + padding;
}
function preflight() {
  const d = doc(), errors = [];
  const header = d.querySelector('.series-name'), logo = d.querySelector('.series-logo');
  const title = d.querySelector('.demo-title'), sub = d.querySelector('.demo-sub');
  const body = d.querySelector('.series-body'), caption = d.querySelector('.series-caption');
  const captionText = caption?.querySelector('span');
  if (overlaps(header, logo, 4)) errors.push('页眉文字与 Logo 重叠');
  if (overlaps(title, sub, 4)) errors.push('小节主标题与副标题重叠');
  for (const [name, el] of [['主标题',title],['副标题',sub]]) {
    if (!el) continue;
    const a = el.getBoundingClientRect(), b = body.getBoundingClientRect();
    if (a.left < b.left - 1 || a.right > b.right + 1 || a.top < b.top - 1 || a.bottom > b.bottom + 1)
      errors.push(`${name}超出主体安全区`);
    if (overlaps(el, caption, 4)) errors.push(`${name}进入字幕区域`);
  }
  if (captionText) {
    const a = captionText.getBoundingClientRect(), b = caption.getBoundingClientRect();
    if (a.left < b.left || a.right > b.right || a.top < b.top || a.bottom > b.bottom)
      errors.push('字幕文字超出字幕区域');
  }
  return errors;
}
async function save() {
  if (!source) return;
  const problems = preflight();
  if (problems.length) {
    feedback(`保存前请处理：${problems.join('；')}。可拖回画布，或点击“恢复当前版本”重新开始。`, 'error');
    return;
  }
  try {
    $('saveBtn').disabled = true; feedback('正在保存新版本并生成审核 PNG，通常需要几秒…');
    const result = await getJson('/api/save', {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(serialize())});
    await refreshStyles(result.version); await loadDocument();
    feedback(`已保存 ${result.version}：待你审核。原版本仍保留。`, 'success');
  } catch (error) { feedback(`保存失败：${error.message}`, 'error'); }
  finally { $('saveBtn').disabled = false; }
}

$('styleSelect').onchange = async event => { style = event.target.value; await refreshStyles(); await loadDocument(); };
$('versionSelect').onchange = async event => { version = event.target.value; await loadDocument(); };
$('reloadBtn').onclick = loadDocument;
$('saveBtn').onclick = save;
$('addText').onclick = () => addLayer('text');
$('addRect').onclick = () => addLayer('shape');
$('pageBg').oninput = event => { doc().body.style.backgroundColor = event.target.value; doc().documentElement.style.backgroundColor = event.target.value; markDirty(); };
$('backgroundFile').onchange = async event => {
  const file = event.target.files?.[0];
  if (!file) return;
  if (!['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 10_000_000) {
    feedback('背景图须为 10 MB 以内的 PNG、JPEG 或 WebP', 'error'); return;
  }
  backgroundDataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.onerror = reject; reader.readAsDataURL(file);
  });
  removeBackground = false;
  if (style === 'mixed_gradient') {
    doc().body.dataset.hasImage = 'true';
    doc().querySelector('.background-image').style.backgroundImage = `url("${backgroundDataUrl}")`;
  } else {
    const tint = style === 'soft_light' ? 'rgba(244,248,245,.85)' : 'rgba(41,63,54,.84)';
    doc().body.style.backgroundImage = `linear-gradient(${tint},${tint}),url("${backgroundDataUrl}")`;
    doc().body.style.backgroundSize = 'cover';
  }
  $('backgroundStatus').textContent = `待保存：${file.name}`;
  markDirty();
};
$('removeBackground').onclick = () => {
  backgroundDataUrl = null; removeBackground = true; $('backgroundFile').value = '';
  if (style === 'mixed_gradient') {
    doc().body.dataset.hasImage = 'false';
    doc().querySelector('.background-image').style.backgroundImage = 'none';
  } else doc().body.style.backgroundImage = 'none';
  $('backgroundStatus').textContent = '待保存：移除背景图'; markDirty();
};
$('textValue').oninput = event => { if (editableText(selected)) { selected.textContent = event.target.value; markDirty(); updateSelection(); renderLayers(); } };
$('fontFamily').onchange = event => applyProperty('fontFamily','fontFamily',event.target.value);
$('fontSize').oninput = event => applyProperty('fontSize','fontSize',`${event.target.value}px`);
$('fontWeight').onchange = event => applyProperty('fontWeight','fontWeight',event.target.value);
$('textAlign').onchange = event => applyProperty('textAlign','textAlign',event.target.value);
$('textColor').oninput = event => applyProperty('color','color',event.target.value);
$('fillColor').oninput = event => applyProperty('background','background',event.target.value);
$('clearFill').onclick = () => applyProperty('background','background','transparent');
$('posX').oninput = event => moveTo(Number(event.target.value), Number($('posY').value));
$('posY').oninput = event => moveTo(Number($('posX').value), Number(event.target.value));
$('sizeW').oninput = event => applyProperty('width','width',`${event.target.value}px`);
$('sizeH').oninput = event => applyProperty('height','height',`${event.target.value}px`);
$('bringFront').onclick = () => { if (selected) applyProperty('zIndex','zIndex','20'); };
$('deleteElement').onclick = () => { if (selected?.dataset.userLayer) { selected.remove(); selected = null; selectElement(null); markDirty(); } };
$('zoomOut').onclick = () => { userZoom = scale / 1.2; fitCanvas(); };
$('zoomIn').onclick = () => { userZoom = scale * 1.2; fitCanvas(); };
window.addEventListener('resize', () => { if (!userZoom) fitCanvas(); });
const handle = $('selectionBox').querySelector('.resize-handle');
handle.addEventListener('pointerdown', event => {
  if (!selected) return;
  event.preventDefault(); event.stopPropagation();
  const startX = event.clientX, startY = event.clientY;
  const rect = selected.getBoundingClientRect(), width = rect.width, height = rect.height;
  handle.setPointerCapture(event.pointerId);
  const moving = e => {
    selected.style.width = `${Math.max(20, Math.round(width + (e.clientX - startX)/scale))}px`;
    selected.style.height = `${Math.max(20, Math.round(height + (e.clientY - startY)/scale))}px`;
    $('sizeW').value = Math.round(selected.getBoundingClientRect().width);
    $('sizeH').value = Math.round(selected.getBoundingClientRect().height);
    updateSelection(); markDirty();
  };
  handle.addEventListener('pointermove', moving);
  handle.addEventListener('pointerup', () => { handle.removeEventListener('pointermove', moving); }, {once:true});
});

(async () => { await refreshStyles(); await loadDocument(); })();
