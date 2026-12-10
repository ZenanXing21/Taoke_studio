"""Rebuild repeated chapter rails from the source video's bottom strip."""

from collections import Counter
import re
from statistics import median
import subprocess

import model as m


SAMPLE_FPS = 2
MAX_CHAPTERS = 12
FOOTER = re.compile(r"页脚|footer|底部(?:标签|导航|进度|选中)|章节导航|进度(?:线|条|标签)|当前选中项背景", re.I)


def navigation_layer(layer):
    return (layer.get("visual_role") == "chapter_navigation" or bool(layer.get("chapter"))
            or layer.get("y", 0) >= 860 and bool(FOOTER.search(layer.get("name", ""))))


def color_hex(rgb):
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def runs(marked, gap=0):
    intervals = []
    for i, value in enumerate(marked):
        if value:
            if intervals and i - intervals[-1][1] <= gap:
                intervals[-1] = (intervals[-1][0], i + 1)
            else:
                intervals.append((i, i + 1))
    return intervals


def footer_background(row):
    margin = max(3, len(row)//32)
    return Counter([*row[:margin], *row[-margin:]]).most_common(1)[0][0]


def distance(left, right):
    return max(abs(a-b) for a,b in zip(left,right))


def close_geometry(first, second):
    return len(first)==len(second) and all(abs(a-c)<=3 and abs(b-d)<=3 for (a,b),(c,d) in zip(first,second))


def rail_geometry(image):
    width, height = image.size
    matches = []
    for y in range(max(0, round(height*.30)),height-1):
        row = list(image.crop((0,y,width,y+1)).getdata())
        background = footer_background(row)
        spans = [span for span in runs([distance(rgb,background)>=17 for rgb in row],1)
                 if span[1]-span[0]>=width*.035]
        if not 2 <= len(spans) <= MAX_CHAPTERS:
            continue
        widths = [right-left for left,right in spans]
        spaces = [right[0]-left[1] for left,right in zip(spans,spans[1:])]
        if max(widths) > min(widths)*1.22 or min(spaces)<3 or max(spaces)>min(spaces)*1.45 or sum(widths)<width*.48:
            continue
        shades = [rgb for left,right in spans for rgb in row[left+2:right-2]]
        flat = Counter(shades).most_common(1)[0][1] / len(shades)
        colored = [rgb for rgb in shades if max(rgb)-min(rgb)>=30]
        if flat < .29 or len(colored)<2:
            continue
        contrast = sum(distance(rgb,background) for rgb in shades) / len(shades)
        matches.append((y,spans,contrast))
    if not matches:
        return None
    center, spans, _ = max(matches,key=lambda item:(len(item[1]),item[2],item[0]))
    related = [y for y, edges, _ in matches if abs(y-center)<=4 and close_geometry(spans,edges)]
    return {"y":min(related),"height":max(related)-min(related)+1,"row":center,"spans":spans}


def same_accent(rgb, accent):
    low, high = min(rgb), max(rgb)
    if high-low < 26:
        return False
    lo2, hi2 = min(accent), max(accent)
    return max(abs((value-low)/(high-low)-(target-lo2)/(hi2-lo2)) for value,target in zip(rgb,accent)) < .28


def track_row(image, geometry):
    return list(image.crop((0,geometry["row"],image.width,geometry["row"]+1)).getdata())


def card_bounds(image, geometry, span):
    left,right = span
    y = geometry["y"]
    begin = max(0,y-round(image.height*.68))
    tagged = []
    for top in range(begin,y):
        inside = image.getpixel((left+max(2,round((right-left)*.09)),top))
        outside = image.getpixel((max(0,left-3),top))
        tagged.append(distance(inside,outside)>=9 and max(inside)-min(inside)>=8)
    blocks = [part for part in runs(tagged) if part[1]-part[0]>=3]
    if blocks:
        top,bottom = max(blocks,key=lambda part:part[1]-part[0])
        return begin+top,begin+bottom
    return None


def analyze_samples(samples, *, canvas_height, offset, seconds):
    match = [(i,rail_geometry(image)) for i,(_,image) in enumerate(samples)
             if i==0 or i==len(samples)-1 or i % max(1,len(samples)//7)==0]
    match = [(i,geometry) for i,geometry in match if geometry]
    if not match:
        return None
    index, geometry = max(match,key=lambda pair:sum(close_geometry(pair[1]["spans"],other["spans"])
                                                    and abs(pair[1]["y"]-other["y"])<=2 for _,other in match))
    support = sum(close_geometry(geometry["spans"],other["spans"]) and abs(geometry["y"]-other["y"])<=2
                  for _,other in match)
    if support<min(2,len(samples)):
        return None
    reference = samples[index][1]
    row = track_row(reference,geometry)
    spans = geometry["spans"]
    colors = [rgb for left,right in spans for rgb in row[left+2:right-2]]
    accent = Counter(rgb for rgb in colors if max(rgb)-min(rgb)>=30).most_common(1)[0][0]
    neutrals = [rgb for rgb in colors if max(rgb)-min(rgb)<20]
    rail = Counter(neutrals).most_common(1)[0][0] if neutrals else footer_background(row)
    observation = []
    bounds = None
    card_color = None
    for at,image in samples:
        stripe = track_row(image,geometry)
        lengths = []
        cards = []
        for left,right in spans:
            active_pixels = [same_accent(rgb,accent) for rgb in stripe[left:right]]
            run = next(((a,b) for a,b in runs(active_pixels,1) if a<=3 and b-a>=2),None)
            lengths.append(run[1] if run else 0)
            card = card_bounds(image,geometry,(left,right))
            if card:
                x = left+max(2,round((right-left)*.09))
                colors = [image.getpixel((x,y)) for y in range(*card)]
                cards.append((card,Counter(colors).most_common(1)[0][0]))
            else:
                cards.append((None,None))
        current = next((i for i,(_,color) in enumerate(cards) if color),None)
        if current is None:
            current = next((i for i in reversed(range(len(lengths))) if lengths[i]>0),0)
        if bounds is None and cards[current][1]:
            bounds,card_color = cards[current]
        observation.append((at,current,lengths))
    if bounds is None:
        y = geometry["y"]
        bounds = y-max(12,round(reference.height*.46)),y-max(3,round(reference.height*.10))
    values = list(zip(*(lengths for _,_,lengths in observation)))
    fixed = [round(median(column)) if max(column)-min(column)<=2 else None for column in values]
    timing = [{"t":round(at,3),"active":active,
               "fills":[round((fixed[i] if fixed[i] is not None else length)/(spans[i][1]-spans[i][0]),4)
                        for i,length in enumerate(lengths)]}
              for at,active,lengths in observation]
    if timing[-1]["t"]<seconds:
        timing.append({**timing[-1],"t":seconds})
    return {"spans":spans,"scale_x":1920/reference.width,"scale_y":1080/canvas_height,
            "line_y":offset+geometry["y"],"line_h":geometry["height"],
            "card_y":offset+bounds[0],"card_h":bounds[1]-bounds[0],"fill":color_hex(accent),
            "rail":color_hex(rail),"card":color_hex(card_color) if card_color else None,"timing":timing}


def read_source_progress(source, ratio):
    from PIL import Image

    if not source.get("path"):
        return None
    width,height = (960,540) if ratio=="16:9" else (540,960)
    band = round(height*.11)
    offset = height-band
    filter_chain = (f"fps={SAMPLE_FPS},scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=rgb24,crop={width}:{band}:0:{offset}")
    try:
        data = subprocess.run([m.ff("ffmpeg"),"-v","error","-i",str(source["path"]),"-map","0:v:0",
                               "-vf",filter_chain,"-an","-f","rawvideo","pipe:1"],
                              capture_output=True,check=True,timeout=60).stdout
    except (KeyError,ValueError,OSError,subprocess.SubprocessError):
        return None
    size = width*band*3
    samples = [(i/SAMPLE_FPS,Image.frombytes("RGB",(width,band),data[i*size:(i+1)*size]))
               for i in range(len(data)//size) if i/SAMPLE_FPS<source["seconds"]]
    if not samples:
        return None
    return analyze_samples(samples,canvas_height=height,offset=offset,seconds=source["seconds"])


def agreed_labels(scenes, count):
    votes = [[] for _ in range(count)]
    for shot in scenes:
        declared = shot.get("_navigation", [])
        labels = declared if isinstance(declared,list) and len(declared)==count else [
            layer["text"] for layer in sorted(shot["layers"],key=lambda row:row.get("x",0))
            if layer["type"]=="text" and navigation_layer(layer) and layer.get("text","").strip()]
        if len(labels)==count and all(isinstance(value,str) and 1<=len(value.strip())<=40 for value in labels):
            for column,label in zip(votes,labels):
                column.append(" ".join(label.split()))
    if not votes[0]:
        return []
    return [Counter(column).most_common(1)[0][0] for column in votes]


def timing_at(timing, time):
    right = next((i for i,row in enumerate(timing) if row["t"]>time),len(timing))
    row = timing[max(0,right-1)]
    if right==0 or right==len(timing) or row["active"]!=timing[right]["active"]:
        return {**row,"t":time}
    later = timing[right]
    mix = (time-row["t"])/(later["t"]-row["t"])
    return {"t":time,"active":row["active"],
            "fills":[round(a+(b-a)*mix,4) for a,b in zip(row["fills"],later["fills"])]}


def restore_chapter_strip(project, observed, labels=None):
    if not observed:
        return project
    shots = project["scenes"]
    count = len(observed["spans"])
    labels = labels or agreed_labels(shots,count)
    if len(labels)!=count:
        return project
    keys = []
    for label in labels:
        key = label[0]
        keys.append(key if key not in keys else next(c for c in "ABCDEFGHIJKL" if c not in keys))
    scale_x,scale_y = observed["scale_x"],observed["scale_y"]
    card_y,card_h = observed["card_y"]*scale_y,observed["card_h"]*scale_y
    line_y,line_h = observed["line_y"]*scale_y,observed["line_h"]*scale_y
    measured = observed["timing"]
    result,start = [],0
    for shot in shots:
        end=round(start+shot["duration"],3)
        if shot.get("recreation_pending"):
            result.append(shot)
            start=end
            continue
        layers = [layer for layer in shot["layers"] if not navigation_layer(layer)]
        if len(layers)+(4 if observed["card"] else 3)*count>60:
            return project
        group=m.uid()
        groups=[*shot.get("groups",[]),{"id":group,"name":"章节进度条"}]
        for order,((left,right),label) in enumerate(zip(observed["spans"],labels)):
            key=keys[order]
            common={"x":left*scale_x,"w":(right-left)*scale_x,"group":group}
            for part,name,y,h,color in [
                ("highlight","高亮底",card_y,card_h,observed["card"]),
                ("label","章节标签",card_y+max(1,card_h*.08),card_h,"#8A8A8A"),
                ("rail","底轨",line_y,line_h,observed["rail"]),
                ("fill","进度填充",line_y,line_h,observed["fill"]),
            ]:
                if color is None:
                    continue
                layers.append({**common,"type":"shape","name":f"{label} · {name}","y":y,"h":h,"color":color,
                               "radius":2.5,"chapter":{"key":key,"part":part,"order":order}})
                if part=="label":
                    layers[-1].update(type="text",text=label,size=max(8,card_h*.69),align="center",weight=500)
        first,last=timing_at(measured,start),timing_at(measured,end)
        timeline=[first,*[row for row in measured if start<row["t"]<end],last]
        compact=[]
        for i,row in enumerate(timeline):
            signature=(row["active"],row["fills"])
            if 0<i<len(timeline)-1 and all((v["active"],v["fills"])==signature for v in (timeline[i-1],timeline[i+1])):
                continue
            compact.append({**row,"t":round(row["t"]-start,3)})
        result.append({**shot,"layers":layers,"groups":groups,"chapter_timing":compact})
        start=end
    return {**project,"scenes":result}
