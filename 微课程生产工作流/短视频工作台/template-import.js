const textFile = /\.(md|markdown|txt|json)$/i;
const officeFile = /\.(docx|pptx|pdf)$/i;
const imageFile = /\.(png|jpe?g|webp)$/i;
const designName = /规范|标准|设计|母版|模板|style|design|template/i;
const referenceName = /参考|背景|底图|样图|封面|reference|sample|preview|cover|background/i;
const excluded = /(?:^|\/)(?:\.[^/]+|node_modules|__pycache__|dist)(?:\/|$)/i;

export const templateTextLimit = 12000;

export async function readDesignFile(file, limit = templateTextLimit) {
  if (!file) return '';
  return (await file.slice(0, limit * 4).text()).replace(/\r\n?/g, '\n').trim().slice(0, limit);
}

function pathOf(file) {
  return file.webkitRelativePath || file.name;
}

function prioritize(files, preferred, extensions) {
  return files.filter(file => extensions.test(file.name) && file.size > 0).sort((a, b) =>
    Number(preferred.test(b.name)) - Number(preferred.test(a.name)) ||
    pathOf(a).split('/').length - pathOf(b).split('/').length ||
    pathOf(a).localeCompare(pathOf(b), 'zh-CN'));
}

export async function recognizeTemplateFolder(files) {
  const usable = [...files].filter(file => !excluded.test(pathOf(file)));
  const byPath = new Map(usable.map(file => [pathOf(file).toLowerCase(), file]));
  const masters = [];
  for (const file of usable) {
    if (file.name.toLowerCase() !== 'reference-content.json') continue;
    const dir = pathOf(file).slice(0, -file.name.length);
    const find = name => byPath.get((dir + name).toLowerCase());
    const theme = find('theme.css');
    if (!theme) continue;
    const label = dir.replace(/\/$/, '').split('/').slice(-2).join(' / ');
    const logo = ['assets/logo.png', 'assets/logo.webp', 'assets/logo.jpg'].map(find).find(Boolean);
    masters.push({label, content:file, theme, body:find('demo-body.html'), logo});
  }
  if (masters.length) {
    return {masters:masters.sort((a,b) => a.label.localeCompare(b.label,'zh-CN')), text:'', documents:[]};
  }

  const texts = [];
  let remaining = templateTextLimit;
  for (const file of prioritize(usable,designName,textFile).slice(0,6)) {
    const heading = '# ' + file.name + '\n';
    if (remaining <= heading.length + 1) break;
    const content = await readDesignFile(file,Math.min(4000,remaining - heading.length - 2));
    if (!content) continue;
    const segment = heading + content;
    texts.push({file,segment});
    remaining -= segment.length + 2;
  }
  const documents = texts.length ? [] : prioritize(usable,designName,officeFile)
    .filter(file => file.size <= 20 * 1024 * 1024).slice(0,3);
  const reference = prioritize(usable,referenceName,imageFile).find(file => file.size <= 8 * 1024 * 1024);
  if (!texts.length && !documents.length && !reference) {
    throw new Error('文件夹里没有可用的设计稿、系列母版或 8 MB 内的参考图');
  }
  return {masters,documents,reference,text:texts.map(item=>item.segment).join('\n\n'),
    sources:[...texts.map(item=>item.file),...documents,...(reference ? [reference] : [])]};
}
