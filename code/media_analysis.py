"""Small, bounded contact sheets for model inspection."""
import hashlib
import json
import subprocess
from pathlib import Path
from io import BytesIO
from PIL import Image, ImageOps, ImageDraw, ImageStat
import imageio_ffmpeg
from database import DATASET


def analyze(e, cache):
    cache.mkdir(parents=True, exist_ok=True)
    links = {d['delivery_id']: d['ad_id'] for d in e['deliveries']}
    observations, attachments = [], []
    for c in e['creatives']:
        if not c['media_available']:
            continue
        path = (DATASET / c['media_path']).resolve()
        if not path.is_relative_to(DATASET.resolve()):
            raise ValueError('Unsafe media path')
        windows = sorted({(x['segment_start_ms'], x['segment_end_ms'])
                          for x in e['video_segment_metrics']
                          if links.get(x['delivery_id']) == c['ad_id']})
        key = hashlib.sha256((str(path) + str(path.stat().st_mtime_ns) + str(windows)).encode()).hexdigest()
        target = cache / (key + '.jpg')
        info = target.with_suffix('.json')
        if target.exists() and info.exists():
            if target not in attachments:
                attachments.append(target)
            note = json.loads(info.read_text(encoding='utf8'))
            note.update(ad_id=c['ad_id'],attachment=attachments.index(target)+1,asset=c['media_path'])
            observations.append(note)
            continue
        times = []
        if c['media_type'] == 'video':
            reader = imageio_ffmpeg.read_frames(str(path))
            meta = next(reader)
            reader.close()
            end = max(0, int(meta['duration'] * 1000) - 150)
            times = sorted({min(end, (x+y)//2) for x,y in windows} |
                           {int(end*i/5) for i in range(6)})[:18]
        if not target.exists():
            if times:
                img = Image.new('RGB', (960, 304*((len(times)+2)//3)), 'white')
                for i, t in enumerate(times):
                    data = subprocess.check_output([imageio_ffmpeg.get_ffmpeg_exe(), '-v','error',
                        '-threads','1','-ss',str(t/1000),'-i',str(path),'-frames:v','1',
                        '-vf','scale=320:280:force_original_aspect_ratio=decrease',
                        '-f','image2pipe','-vcodec','png','-'], timeout=30)
                    frame = Image.open(BytesIO(data))
                    x,y = i%3*320, i//3*304
                    img.paste(frame, (x,y))
                    ImageDraw.Draw(img).text((x,y+281), f'{t} ms', fill='black')
            else:
                img = ImageOps.exif_transpose(Image.open(path)).convert('RGB')
                img.thumbnail((1000,1000))
            img.save(target, quality=90)
        if target not in attachments:
            attachments.append(target)
        with Image.open(target) as img:
            observations.append(dict(ad_id=c['ad_id'], attachment=attachments.index(target)+1,
                sampled_ms=times, reported_windows_ms=windows, preview_size=img.size,
                mean_rgb=[round(v) for v in ImageStat.Stat(img).mean], asset=c['media_path']))
        info.write_text(json.dumps(observations[-1]),encoding='utf8')
    return observations, attachments

