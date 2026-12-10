"""Render variable course titles onto the approved eight-second Taoke A3 plate."""

import hashlib
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw, ImageFont


ASSETS = Path(__file__).resolve().parents[1] / 'assets'
PLATE = ASSETS / 'intro_a3_plate_8s.mp4'
SOFT_SCORE = ASSETS / 'intro_a3_soft_performance_8s.wav'
PLATE_HASH = '144bc3f1bcfd197b5484a67ae87e33064d6fe34f93f1c019d0393a3779dbccf9'
SCORE_HASH = '46c52ee4a29839054fd0e7bc7f4cc4eb82f36cf7fa84c6c9e8be59934b1aee8c'
FONT = ASSETS / 'NotoSansSC.ttf'
WIDTH, HEIGHT, FPS, FRAME_COUNT = 1920, 1080, 30, 240
FRAME_BYTES = WIDTH * HEIGHT * 3
KEYFRAMES = (13, 101, 145, 167, 187, 211, 239)


def verify_assets(sound):
    expected = [(PLATE, PLATE_HASH)]
    if sound == 'soft_performance':
        expected.append((SOFT_SCORE, SCORE_HASH))
    for path, fingerprint in expected:
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != fingerprint:
            raise ValueError(f'8 秒片头素材缺失或指纹不匹配：{path.name}')


def title_layers(config):
    specs = (
        (f"COURSE {config['course_no']}", (74,149,206,183), (99,158), 6.44, 6.82, 15, 580, (132,244,186)),
        (config['title_line1'], (73,201,523,273), (74,201), 6.40, 6.93, 69, 620, (238,255,245)),
        (config['title_line2'], (73,283,541,349), (74,283), 6.58, 7.16, 57, 530, (215,251,232)),
    )
    for text, bounds, anchor, start, end, size, weight, color in specs:
        x0, y0, x1, y1 = bounds
        font = ImageFont.truetype(str(FONT), size * 2)
        font.set_variation_by_axes([weight])
        layer = Image.new('RGBA', ((x1 - x0) * 2, (y1 - y0) * 2))
        ImageDraw.Draw(layer).text(((anchor[0] - x0) * 2, (anchor[1] - y0) * 2), text,
                                   font=font, fill=color, anchor='lt')
        yield x0 * 2, y0 * 2, start, end, layer


def paint(frame, raw, layers):
    im = Image.frombytes('RGB', (WIDTH, HEIGHT), raw).convert('RGBA')
    t = frame / FPS
    for x, y, start, end, layer in layers:
        p = max(0, min(1, (t - start) / (end - start)))
        width = round(layer.width * p * p * (3 - 2 * p))
        if width:
            im.alpha_composite(layer.crop((0, 0, width, layer.height)), (x, y))
    return im.convert('RGB')


def read_plate(process, frame):
    raw = process.stdout.read(FRAME_BYTES)
    if len(raw) != FRAME_BYTES:
        raise RuntimeError(f'A3 画面底版在第 {frame} 帧无法解码')
    return raw


def plate_decoder():
    return subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(PLATE), '-map', '0:v:0',
                             '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE)


def frame_path(output, frame):
    return output.with_name(f'{output.stem}_帧{frame:03}.png')


def write_review_frames(output, config):
    layers = tuple(title_layers(config))
    with plate_decoder() as reader:
        for frame in range(FRAME_COUNT):
            raw = read_plate(reader, frame)
            if frame in KEYFRAMES:
                paint(frame, raw, layers).save(frame_path(output, frame))
        if reader.stdout.read(1) or reader.wait():
            raise RuntimeError('A3 画面底版不是指定的 240 帧')


def render_mp4(output, config, sound):
    layers = tuple(title_layers(config))
    with TemporaryDirectory(dir=output.parent) as temp:
        scratch = Path(temp)
        picture = scratch / 'picture.mp4'
        poster = scratch / 'poster.png'
        muxed = scratch / 'output.mp4'
        command = ['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                   '-video_size', f'{WIDTH}x{HEIGHT}', '-framerate', str(FPS), '-i', '-',
                   '-c:v', 'libx264', '-preset', 'fast', '-crf', '14', '-pix_fmt', 'yuv420p', str(picture)]
        with plate_decoder() as reader, subprocess.Popen(command, stdin=subprocess.PIPE) as writer:
            for frame in range(FRAME_COUNT):
                raw = read_plate(reader, frame)
                if frame >= 192 or (frame in KEYFRAMES and not frame_path(output, frame).exists()):
                    im = paint(frame, raw, layers)
                    if frame in KEYFRAMES and not frame_path(output, frame).exists():
                        im.save(frame_path(output, frame))
                    raw = im.tobytes()
                writer.stdin.write(raw)
            writer.stdin.close()
            if reader.stdout.read(1) or reader.wait() or writer.wait():
                raise RuntimeError('A3 影片编解码失败')

        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(picture), '-vf', r'select=eq(n\,239)',
                        '-frames:v', '1', '-update', '1', str(poster)], check=True)
        command = ['ffmpeg', '-v', 'error', '-i', str(picture), '-i', str(poster)]
        if sound == 'soft_performance':
            command += ['-i', str(SOFT_SCORE)]
        command += ['-map', '0:v:0']
        if sound == 'soft_performance':
            command += ['-map', '2:a:0', '-c:a', 'aac', '-b:a', '256k']
        command += ['-map', '1:v:0', '-c:v', 'copy', '-disposition:v:1', 'attached_pic',
                    '-movflags', '+faststart', str(muxed)]
        subprocess.run(command, check=True)
        if output.exists():
            raise FileExistsError(output)
        muxed.rename(output)
