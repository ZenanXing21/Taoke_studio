"""Draw static palette mockups when the HTML renderer is unavailable."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent / "v1"
FONT = ROOT / "assets/NotoSansSC.ttf"
W, H = 1920, 1080


def font(size):
    return ImageFont.truetype(str(FONT), size)


def color(hex_value):
    return tuple(bytes.fromhex(hex_value.lstrip("#")))


def draw(mode):
    light, dark = color("F4F8F5"), color("395446")
    image = Image.new("RGB", (W, H), light)
    px = image.load()
    if mode == "dark":
        image.paste(dark, (0, 0, W, H))
    elif mode == "gradient":
        for x in range(W):
            if x < .28 * W:
                a, b, t = light, color("DFEDE2"), x / (.28 * W)
            elif x < .55 * W:
                a, b, t = color("DFEDE2"), dark, (x - .28 * W) / (.27 * W)
            else:
                a, b, t = dark, dark, 0
            rgb = tuple(round(v * (1 - t) + w * t) for v, w in zip(a, b))
            for y in range(H):
                px[x, y] = rgb
    d = ImageDraw.Draw(image)
    ink = color("F0F4EA") if mode == "dark" else color("293F36")
    right_ink = color("F0F4EA") if mode in {"dark", "gradient"} else ink
    mid = color("C8DEC9") if mode == "dark" else color("527A65")
    d.text((70, 52), "淘课 · AI落地官赋能营 · 01懂萃取", font=font(32), fill=ink)
    d.line((70, 144, 1850, 144), fill=color("789582"), width=2)
    logo = Image.open(ROOT / "assets/logo.png").convert("RGBA")
    logo.thumbnail((76, 76))
    d.rounded_rectangle((1772, 45, 1850, 123), 9, fill=color("F0F4EA"))
    image.paste(logo, (1773 + (76 - logo.width)//2, 46 + (76 - logo.height)//2), logo)
    d.text((70, 189), "懂萃取 · 认知与实操", font=font(28), fill=mid)
    d.text((70, 240), "从看懂方法到亲手完成", font=font(64), fill=ink)
    d.line((100, 382, 100, 758), fill=mid, width=8)
    d.text((130, 398), "认知", font=font(26), fill=ink)
    d.text((130, 452), "先识别可复用的经验", font=font(43), fill=ink)
    d.text((130, 530), "看清问题、做法与结果之间的关系", font=font(30), fill=ink)
    x = 130
    for i, label in enumerate(["问题", "做法", "结果"]):
        d.rounded_rectangle((x, 635, x+135, 707), 12, fill=color("C3D9C9") if mode != "dark" else color("527A65"))
        d.text((x+33, 647), label, font=font(32), fill=color("293F36") if mode != "dark" else color("F0F4EA"))
        x += 135
        if i < 2:
            d.text((x+12, 647), "→", font=font(34), fill=mid)
            x += 77
    d.line((1000, 382, 1000, 758), fill=color("B8D3BC"), width=8)
    d.text((1030, 398), "实操", font=font(26), fill=right_ink)
    d.text((1030, 452), "再走完一次萃取流程", font=font(43), fill=right_ink)
    for i, label in enumerate(["1  选定案例", "2  拆解关键动作", "3  提炼可复用方法"]):
        d.text((1030, 535+i*63), label, font=font(33), fill=right_ink)
    d.text((70, 930), "先理解萃取的思路，再完成一次实操", font=font(36), fill=ink)
    out = ROOT / f"sample-{mode}.png"
    image.save(out)
    print(out)


if __name__ == "__main__":
    for option in ("light", "dark", "gradient"):
        draw(option)
