"""只读提取整份 PPT 的文字与备注，生成等待人工审核的片头配置。"""
import argparse
import hashlib
import json
import re
import zipfile
import posixpath
from pathlib import Path
from xml.etree import ElementTree as ET

SKILL_ROOT=Path(__file__).resolve().parents[1]
DEFAULT_CATALOG=SKILL_ROOT/'assets/poster_index.json'
A='{http://schemas.openxmlformats.org/drawingml/2006/main}'
P='{http://schemas.openxmlformats.org/presentationml/2006/main}'

def slide_text(z,n):
    name=f'ppt/slides/slide{n}.xml'
    if name not in z.namelist(): return []
    doc=ET.fromstring(z.read(name))
    blocks=[]
    for shape in doc.findall(f'.//{P}sp'):
        value=''.join((node.text or '') for node in shape.iter(f'{A}t')).strip()
        if value: blocks.append(value)
    return blocks

def notes_text(z,n):
    rels=f'ppt/slides/_rels/slide{n}.xml.rels'
    if rels not in z.namelist(): return []
    doc=ET.fromstring(z.read(rels))
    relation=next((x for x in doc.iter() if x.tag.endswith('Relationship')
                   and x.attrib.get('Type','').endswith('/notesSlide')),None)
    if relation is None: return []
    target=relation.attrib.get('Target','')
    path=target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join('ppt/slides',target))
    if path not in z.namelist(): return []
    doc=ET.fromstring(z.read(path))
    return [''.join((t.text or '') for t in shape.iter(f'{A}t')).strip()
            for shape in doc.findall(f'.//{P}sp')
            if ''.join((t.text or '') for t in shape.iter(f'{A}t')).strip()]

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--pptx',required=True)
    ap.add_argument('--out',required=True)
    ap.add_argument('--catalog',default=str(DEFAULT_CATALOG),help='已核对的宣传海报索引 JSON；默认使用 skill 内置海报')
    args=ap.parse_args()
    ppt=Path(args.pptx).resolve()
    if not ppt.is_file() or ppt.suffix.lower()!='.pptx': raise SystemExit('请提供存在的 .pptx 文件')
    with zipfile.ZipFile(ppt) as z:
        slide_nums=sorted((int(m.group(1)) for n in z.namelist()
                           if (m:=re.fullmatch(r'ppt/slides/slide(\d+)\.xml',n))))
        slides=[{'slide':i,'text':slide_text(z,i),'notes':notes_text(z,i)} for i in slide_nums]
    if not slides: raise SystemExit('PPT 中没有可读取的幻灯片')
    first=slides[0]['text']
    slide_no=next((x for x in first if re.fullmatch(r'\d{1,2}',x)),None)
    filename_match=re.match(r'^(\d{1,2})(?:\s|_|-|$)',ppt.stem)
    file_no=filename_match.group(1) if filename_match else None
    conflict=bool(slide_no and file_no and int(slide_no)!=int(file_no))
    catalog_path=Path(args.catalog).resolve()
    catalog=json.loads(catalog_path.read_text(encoding='utf-8'))
    poster=(catalog_path.parent/catalog['poster_image']).resolve()
    if hashlib.sha256(poster.read_bytes()).hexdigest()!=catalog['poster_image_sha256']:
        raise SystemExit('宣传海报图片指纹不匹配，请先核对来源')
    joined=' '.join(x for slide in slides for x in slide['text']+slide['notes'])
    candidates=[]
    for row in catalog['items']:
        head=row['topic'].split('：')[0]
        score=2 if any(head==x for x in first) else (1 if head in joined else 0)
        if score: candidates.append({**row,'score':score})
    candidates.sort(key=lambda x:(-x['score'],x['stage'],x['item']))
    # 首页只提取事实性候选；第二行需根据 PPT 全文语义提炼，不由脚本猜测。
    title=next((x for x in first if re.fullmatch(r'[\u4e00-\u9fff]{3}',x)), '')
    data={
      'status':'pending_human_review',
      'source_ppt':str(ppt),
      'source_ppt_sha256':hashlib.sha256(ppt.read_bytes()).hexdigest(),
      'poster_catalog':str(catalog_path),
      'poster_catalog_sha256':hashlib.sha256(catalog_path.read_bytes()).hexdigest(),
      'course_no':'',
      'poster_stage':None,
      'poster_item':None,
      'poster_topic':'',
      'poster_image_sha256':catalog['poster_image_sha256'],
      'poster_match_candidates':candidates,
      'title_line1':title,
      'title_line2':'',
      'visual_profile':'a3_8s',
      'sound':'soft_performance',
      'evidence':{'slides':slides,'slide1_text':first,'slide2_text':slides[1]['text'] if len(slides)>1 else [],'slide3_text':slides[2]['text'] if len(slides)>2 else [],
                  'slide_no':slide_no,'filename_no':file_no,'number_conflict':conflict},
      'review_note':'先人工确认 PPT 对应海报的阶段与条目，再确认片头显示的 COURSE 编号；结合 PPT 全文及备注提炼 3 字＋5 字标题。批准前不得生成关键帧或 MP4。',
      'human_approval_evidence':''
    }
    out=Path(args.out); out.parent.mkdir(parents=True,exist_ok=True)
    if out.exists(): raise SystemExit(f'输出已存在，请换一个待审版本路径：{out}')
    out.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(out)
    if conflict: print('警告：首页编号与文件名编号冲突，请人工核定')

if __name__=='__main__': main()
