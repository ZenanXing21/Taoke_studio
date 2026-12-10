"""淘课 8 秒 A3 片头及 4.2 秒经典片头。

两人沿曲线相遇 → 牵手触发 → 向右收束成流光 → 原始企业 Logo 成形 → 标题停留。
所有参数由帧号确定；按配置输出同步铃声或无声版。
"""
from pathlib import Path
from math import sin, cos, pi
import argparse
import hashlib
import json
import re
import subprocess
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT=Path(__file__).resolve().parents[1]
LOGO_PATH=ROOT/'assets/logo.png'
LOGO=Image.open(LOGO_PATH).convert('RGBA')
FONT=ROOT/'assets/NotoSansSC.ttf'
W,H,FPS,N=960,540,30,126
FIXED_TOP='TAOKE  /  AI 落地官赋能营'
FIXED_BOTTOM='从认知走向业务落地'
LOGO_SHA256='5c78651666eb054e3a91d63d7aeb657092ea3850d02bc02561287510355672ad'
BELL_PATH=ROOT/'assets/intro_bell_3s.wav'
BELL_SHA256='ca6efdd4e8f8224f9bf5295fb948f6e348cc142ac10ee3ca0e72ed9db6ce5833'

def load_config(path):
    cfg=json.loads(Path(path).read_text(encoding='utf-8'))
    if not re.fullmatch(r'\d{2}',cfg.get('course_no','')):
        raise ValueError('course_no 必须是两位数字，例如 01')
    for field,n in [('title_line1',3),('title_line2',5)]:
        value=cfg.get(field,'')
        if not re.fullmatch(r'[\u4e00-\u9fff]{'+str(n)+r'}',value):
            raise ValueError(f'{field} 必须是 {n} 个汉字，当前为 {value!r}')
    config_dir=Path(path).resolve().parent
    ppt=Path(cfg.get('source_ppt',''))
    if not ppt.is_absolute(): ppt=config_dir/ppt
    if not ppt.is_file(): raise ValueError(f'找不到源 PPT：{ppt}')
    actual=hashlib.sha256(ppt.read_bytes()).hexdigest()
    if cfg.get('source_ppt_sha256')!=actual:
        raise ValueError('源 PPT 指纹不匹配；请重新提取标题并核对版本')
    catalog_path=Path(cfg.get('poster_catalog',''))
    if not catalog_path.is_absolute(): catalog_path=config_dir/catalog_path
    if not catalog_path.is_file(): raise ValueError(f'找不到宣传海报索引：{catalog_path}')
    if hashlib.sha256(catalog_path.read_bytes()).hexdigest()!=cfg.get('poster_catalog_sha256'):
        raise ValueError('宣传海报索引版本发生变化；请重新提取并人工确认')
    catalog=json.loads(catalog_path.read_text(encoding='utf-8'))
    poster=(catalog_path.parent/catalog['poster_image']).resolve()
    if hashlib.sha256(poster.read_bytes()).hexdigest()!=catalog['poster_image_sha256']:
        raise ValueError('宣传海报指纹不匹配')
    if cfg.get('poster_image_sha256')!=catalog['poster_image_sha256']:
        raise ValueError('配置对应的宣传海报版本不一致')
    evidence=cfg.get('evidence',{})
    if cfg['course_no']=='00':
        if (cfg.get('poster_stage') is not None or cfg.get('poster_item') is not None
                or cfg.get('poster_topic')!='开营导览（海报课程前）'
                or cfg.get('numbering_decision')!='poster_prelude_00'
                or evidence.get('filename_no')!='00'):
            raise ValueError('COURSE 00 须记录为经人工确认的海报课程前导览，并绑定 00 PPT')
    else:
        match=next((x for x in catalog['items'] if x['stage']==cfg.get('poster_stage')
                    and x['item']==cfg.get('poster_item')),None)
        if not match or cfg.get('poster_topic')!=match['topic']:
            raise ValueError('尚未确认 PPT 对应的宣传海报阶段与条目')
        if match['stage']==1 and cfg['course_no']!=f"{match['item']:02d}":
            raise ValueError('第一阶段 COURSE 编号应与海报条目一致')
        if match['stage']>1 and not cfg.get('numbering_decision'):
            raise ValueError('海报第二、三阶段从 1 重新编号，须记录人工确认的显示编号规则')
    slide_no=evidence.get('slide_no')
    if slide_no and cfg['course_no']!=str(slide_no).zfill(2) and not cfg.get('number_override_reason'):
        raise ValueError('COURSE 编号与 PPT 首页不一致；如有正式改号请填写 number_override_reason')
    if hashlib.sha256(LOGO_PATH.read_bytes()).hexdigest()!=LOGO_SHA256:
        raise ValueError('企业 Logo 指纹不匹配')
    if cfg.get('status')!='approved' or not cfg.get('human_approval_evidence'):
        raise ValueError('海报归属、COURSE 编号和标题尚未通过人工审核；禁止生成关键帧或 MP4')
    sound=cfg.get('sound', 'rising_bell' if cfg.get('visual_profile')=='classic_4_2s' else 'soft_performance')
    profile=cfg.get('visual_profile', 'a3_8s' if sound=='soft_performance' else 'classic_4_2s')
    if profile not in ('a3_8s','classic_4_2s'):
        raise ValueError('visual_profile 仅支持 a3_8s 或 classic_4_2s')
    if sound not in ('soft_performance','rising_bell','silent'):
        raise ValueError('sound 仅支持 soft_performance、rising_bell 或 silent')
    if (profile,sound) in (('a3_8s','rising_bell'),('classic_4_2s','soft_performance')):
        raise ValueError('柔和演奏对应 8 秒 A3，原铃声对应 4.2 秒经典版；请选择匹配的画面和音轨')
    if profile=='a3_8s':
        from a3_intro import verify_assets
        verify_assets(sound)
    if sound=='rising_bell':
        if not BELL_PATH.is_file() or hashlib.sha256(BELL_PATH.read_bytes()).hexdigest()!=BELL_SHA256:
            raise ValueError('片头铃声资产缺失或指纹不匹配')
    cfg['sound']=sound
    cfg['visual_profile']=profile
    return cfg

def clamp(x): return max(0,min(1,x))
def smooth(x): x=clamp(x); return x*x*(3-2*x)
def ease_out(x): x=clamp(x); return 1-(1-x)**3
def seg(t,a,b,e=smooth): return e((t-a)/(b-a))
def lerp(a,b,p): return a+(b-a)*p
def font(n): return ImageFont.truetype(str(FONT),n)

# 预生成深绿渐变背景，帧间不闪烁。
BASE=Image.new('RGBA',(W,H)); px=BASE.load()
for x in range(W):
    u=x/(W-1)
    for y in range(H):
        v=4*sin(pi*y/H)
        px[x,y]=(round(11+13*u+v),round(50+34*u+v),round(42+24*u+v),255)

def glow(im,x,y,r,alpha=80,blur=25,color=(43,220,151)):
    layer=Image.new('RGBA',(W,H),(0,0,0,0)); d=ImageDraw.Draw(layer)
    d.ellipse((x-r,y-r,x+r,y+r),fill=(*color,round(alpha)))
    im.alpha_composite(layer.filter(ImageFilter.GaussianBlur(blur)))
def txt(im,xy,s,n,color,opacity=1):
    layer=Image.new('RGBA',(W,H)); d=ImageDraw.Draw(layer)
    d.text(xy,s,font=font(n),fill=color)
    layer.putalpha(layer.getchannel('A').point(lambda a:round(a*clamp(opacity))))
    im.alpha_composite(layer)
def line_glow(im,pts,color,width,alpha=1):
    layer=Image.new('RGBA',(W,H)); d=ImageDraw.Draw(layer)
    d.line(pts,fill=(*color,round(255*alpha)),width=width,joint='curve')
    im.alpha_composite(layer.filter(ImageFilter.GaussianBlur(max(3,width*2))))
    im.alpha_composite(layer)
def figure(im,x,y,kind,scale=1,opacity=1):
    layer=Image.new('RGBA',(W,H)); d=ImageDraw.Draw(layer)
    pale='#A6F6D2'; green='#2AC493'; r=16*scale
    head=(x-r,y-76*scale-r,x+r,y-76*scale+r)
    if kind=='outline':
        d.ellipse(head,outline=pale,width=max(2,round(4*scale)))
        d.line([(x,y-54*scale),(x-6*scale,y-8*scale),(x-30*scale,y+36*scale)],fill=pale,width=max(3,round(8*scale)),joint='curve')
        d.line([(x-5*scale,y-6*scale),(x+14*scale,y+38*scale)],fill=pale,width=max(3,round(8*scale)))
        d.line([(x-18*scale,y-48*scale),(x+26*scale,y-25*scale)],fill=pale,width=max(3,round(7*scale)))
    else:
        d.ellipse(head,fill=green)
        d.line([(x,y-52*scale),(x+3*scale,y+4*scale),(x+29*scale,y+39*scale)],fill=green,width=max(4,round(11*scale)),joint='curve')
        d.line([(x+2*scale,y+2*scale),(x-12*scale,y+39*scale)],fill=green,width=max(4,round(11*scale)))
        d.line([(x+16*scale,y-43*scale),(x-25*scale,y-24*scale)],fill=green,width=max(3,round(8*scale)))
    layer.putalpha(layer.getchannel('A').point(lambda a:round(a*clamp(opacity))))
    im.alpha_composite(layer)
def arc(im,box,a,b,color,width=2,alpha=1):
    layer=Image.new('RGBA',(W,H)); d=ImageDraw.Draw(layer)
    d.arc(box,a,b,fill=(*color,round(255*alpha)),width=width)
    im.alpha_composite(layer)

def render(frame,cfg):
    t=frame/FPS; im=BASE.copy()
    # 0–1.12s：两人有加减速地沿曲线靠近；到达后用短暂停顿确认牵手。
    approach=seg(t,.05,1.04)
    left_x=lerp(232,431,approach); right_x=lerp(728,529,approach)
    lift=sin(pi*approach)*11
    absorb=seg(t,1.32,1.72)
    # 参考 converge-merge 的三段式吸收：前 75% 缓慢收成小人，最后 25% 快速归零。
    size=(1-.70*(absorb/.75)) if absorb<.75 else .30*(1-(absorb-.75)/.25)
    person_scale=1.28*max(0,size)
    person_op=1-seg(t,1.69,1.72)
    draw_left_x=lerp(left_x,480,absorb)
    draw_right_x=lerp(right_x,480,absorb)
    draw_y=lerp(298-lift,259+18*person_scale,absorb)
    if person_scale>.015 and person_op>.01:
        glow(im,draw_left_x,269-lift,58,36*person_op,26)
        glow(im,draw_right_x,269-lift,58,36*person_op,26)
        # 快速段两层透明尾影，轻量运动模糊。
        if .12<t<.91:
            for delay,op in [(.05,.09),(.1,.05)]:
                q=seg(t-delay,.05,1.04)
                figure(im,lerp(232,431,q),298-sin(pi*q)*11,'outline',1.28,op)
                figure(im,lerp(728,529,q),298-sin(pi*q)*11,'fill',1.28,op)
        figure(im,draw_left_x,draw_y,'outline',person_scale,person_op)
        figure(im,draw_right_x,draw_y,'fill',person_scale,person_op)
    touch=seg(t,.92,1.11,ease_out)*(1-seg(t,1.39,1.65))
    if touch>0:
        line_glow(im,[(left_x+30,263-lift),(480,259),(right_x-30,263-lift)],(177,255,208),max(2,round(5*touch)),touch)
        glow(im,480,259,48+round(55*touch),115*touch,25)
        d=ImageDraw.Draw(im); r=2+9*touch
        d.ellipse((480-r,259-r,480+r,259+r),fill=(225,255,231,round(225*touch)))
        if t>1.04:
            p=seg(t,1.04,1.43); radius=22+132*p
            arc(im,(480-radius,259-radius,480+radius,259+radius),195,345,(142,245,188),2,1-p)
    # 1.35–2.12s：人物能量沿同一收束路径飞向右侧，尾迹跟随头部加速。
    fly=seg(t,1.27,2.10,lambda q:q*q)
    if 1.35<=t<=2.33:
        head=lerp(480,770,fly)
        fade=1-seg(t,2.12,2.34)
        for j,(off,w,col) in enumerate([(-20,3,(93,215,169)),(-7,7,(82,223,169)),(7,11,(183,255,210)),(22,4,(93,215,169))]):
            tail=max(448,head-lerp(90,240,fly))
            pts=[(tail,259+off*1.4),(lerp(tail,head,.42),259+off*.7),(head,259+off*.14)]
            line_glow(im,pts,col,w,fade*(.75 if j<3 else .52))
        d=ImageDraw.Draw(im)
        for j in range(8):
            u=(j*.173+.08)%1; xx=lerp(max(448,head-205),head,u)
            yy=259+sin(j*2.4+frame*.11)*(8+j*1.5)
            rr=1.8+(j%3)
            d.ellipse((xx-rr,yy-rr,xx+rr,yy+rr),fill=(187,255,212,round(190*fade)))
    # 1.9–2.6s：流光直接沿品牌图形填充成 Logo；最后交回原始素材。
    form=seg(t,2.08,2.65,ease_out)
    if form>0:
        glow(im,771,259,80+round(70*(1-form)),120*(1-form)+45,26)
        ring=seg(t,2.12,2.65)
        rr=lerp(78,119,ring)
        arc(im,(771-rr,255-rr,771+rr,255+rr),0,359,(126,225,172),2,ring*.92)
        arc(im,(771-rr-15,255-rr-15,771+rr+15,255+rr+15),202,292,(179,252,203),2,ring*.85)
        arc(im,(771-rr-15,255-rr-15,771+rr+15,255+rr+15),21,76,(179,252,203),2,ring*.85)
        logo=LOGO.copy(); logo.thumbnail((148,148),Image.Resampling.LANCZOS)
        mask=logo.getchannel('A'); mp=mask.load()
        for x in range(logo.width):
            reveal=clamp((form*1.65-x/logo.width)/.65)
            for y in range(logo.height): mp[x,y]=round(mp[x,y]*reveal)
        logo.putalpha(mask)
        im.alpha_composite(logo,(701,186))
        # 成形瞬间的发光层随后消退，末帧只留原色原形。
        emission=(1-seg(t,2.42,2.73))*.58
        if emission>.01:
            lit=Image.new('RGBA',logo.size,(165,255,206,0))
            lit.putalpha(mask.point(lambda v:round(v*emission)))
            im.alpha_composite(lit,(701,186))
    # 2.5–3.15s：标题顺次落定；最后至少停留 1s。
    title=seg(t,2.56,2.94,ease_out)
    second=seg(t,2.70,3.08,ease_out)
    cap=seg(t,2.89,3.19,ease_out)
    txt(im,(74,54),FIXED_TOP,21,'#D7EEE2',seg(t,2.53,2.88))
    txt(im,(76,161),'COURSE '+cfg['course_no'],18,'#8AE3B8',title)
    txt(im,(72,round(211+19*(1-title))),cfg['title_line1'],68,'#F5FFF9',title)
    txt(im,(72,round(293+19*(1-second))),cfg['title_line2'],65,'#F5FFF9',second)
    if cap>.01:
        layer=Image.new('RGBA',(W,H)); d=ImageDraw.Draw(layer)
        d.rectangle((76,388,round(76+84*cap),392),fill=(138,227,184,round(255*cap)))
        im.alpha_composite(layer)
    txt(im,(76,421),FIXED_BOTTOM,22,'#D1E9DB',cap)
    return im.convert('RGB')

if __name__=='__main__':
    ap=argparse.ArgumentParser(description='根据已审标题配置渲染淘课片头')
    ap.add_argument('--config',required=True)
    ap.add_argument('--out',help='MP4 输出路径；默认写到配置文件同级的 exports/ 目录')
    ap.add_argument('--check',action='store_true',help='只验证配置和源 PPT，不渲染')
    ap.add_argument('--frames-only',action='store_true',help='只生成审核关键帧，不渲染 MP4')
    args=ap.parse_args()
    try: cfg=load_config(args.config)
    except (ValueError,KeyError,FileNotFoundError) as exc: raise SystemExit(str(exc))
    if args.check:
        print('配置通过：COURSE '+cfg['course_no']+' / '+cfg['title_line1']+' / '+cfg['title_line2'])
        raise SystemExit(0)
    use_a3=cfg['visual_profile']=='a3_8s'
    length='8秒' if use_a3 else '4.2秒'
    out=Path(args.out) if args.out else Path(args.config).resolve().parent/'exports'/f"COURSE_{cfg['course_no']}_片头_{length}.mp4"
    out.parent.mkdir(parents=True,exist_ok=True)
    keyframes=[0,34,46,61,76,94,125]
    if use_a3:
        import a3_intro
        keyframes=a3_intro.KEYFRAMES
    if args.frames_only:
        existing=[out.parent/f'{out.stem}_帧{frame:03}.png' for frame in keyframes]
        if any(p.exists() for p in existing):
            raise SystemExit('该版本关键帧已存在；请提高 --out 版本号，保留已审核的帧图')
        if use_a3:
            a3_intro.write_review_frames(out,cfg)
        else:
            for frame in keyframes:
                render(frame,cfg).save(out.parent/f'{out.stem}_帧{frame:03}.png')
        print(f'已生成 {len(keyframes)} 张关键帧：{out.parent}')
        raise SystemExit(0)
    if not cfg.get('keyframe_approval_evidence') or cfg.get('keyframe_approved_stem')!=out.stem:
        raise SystemExit('当前版本关键帧尚未通过人工审核 B；填写审核依据与对应的 --out 文件名后才可渲染 MP4')
    if out.exists():
        raise SystemExit(f'输出已存在，请用 --out 指定新版本路径，避免覆盖：{out}')
    if use_a3:
        a3_intro.render_mp4(out,cfg,cfg['sound'])
        print(out)
        raise SystemExit(0)
    cmd=['ffmpeg','-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}',
         '-r',str(FPS),'-i','-']
    if cfg['sound']=='rising_bell':
        cmd+=['-i',str(BELL_PATH),'-filter_complex',f'[1:a]apad=pad_dur=1.2,atrim=duration={N/FPS}[a]',
              '-map','0:v:0','-map','[a]','-c:a','aac','-b:a','192k','-ar','48000']
    cmd+=['-vf','scale=1920:1080:flags=lanczos','-c:v','libx264',
          '-crf','18','-preset','medium','-pix_fmt','yuv420p','-movflags','+faststart',str(out)]
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE)
    for frame in range(N):
        im=render(frame,cfg)
        if frame in keyframes:
            im.save(out.parent/f'{out.stem}_帧{frame:03}.png')
        proc.stdin.write(im.tobytes())
    proc.stdin.close(); code=proc.wait()
    if code: raise SystemExit(f'ffmpeg exited with {code}')
    print(out)
