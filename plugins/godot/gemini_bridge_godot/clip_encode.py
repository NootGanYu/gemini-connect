"""Encode trusted sampled frames with the service's Pillow (not a remote entry point)."""
import json
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def encode(folder, style, duration_ms):
    stamps = json.loads((folder/"times.json").read_text())
    paths = sorted(folder.glob("frame-*.jpg"))
    assert len(paths) == len(stamps) >= 2
    durations = [max(1,b-a) for a,b in zip(stamps,[*stamps[1:],duration_ms])]
    result = {}
    if style in ("webp","both"):
        frames = []
        for path in paths:
            with Image.open(path) as im:
                frames.append(im.convert("RGB"))
        frames[0].save(folder/"clip.webp",save_all=True,append_images=frames[1:],loop=0,
                       duration=durations,quality=72,method=2)
        del frames
        with Image.open(folder/"clip.webp") as saved:
            result["webp_frames"] = saved.n_frames  # WebP may coalesce identical samples.
    indices = []
    if style in ("sheet","both"):
        for ms in range(0,duration_ms,150):
            idx = min(range(len(stamps)),key=lambda i:abs(stamps[i]-ms))
            if not indices or idx!=indices[-1]:
                indices.append(idx)
        if indices[-1] != len(stamps)-1:
            indices.append(len(stamps)-1)
        cols = min(5,len(indices))
        width,height = 242,156
        sheet = Image.new("RGB",(cols*width,((len(indices)+cols-1)//cols)*height),"#171921")
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=15)
        for pos,idx in enumerate(indices):
            x,y = pos%cols*width,pos//cols*height
            with Image.open(paths[idx]) as im:
                im.thumbnail((width-4,height-23),Image.Resampling.LANCZOS)
                sheet.paste(im,(x+(width-im.width)//2,y+2))
            draw.text((x+7,y+height-20),f"{stamps[idx]/1000:0.3f} s",fill="#fff7dd",font=font)
        sheet.save(folder/"sheet.jpg",quality=86)
    result["sheet_frame_times_ms"] = [stamps[i] for i in indices]
    print(json.dumps(result))


if __name__=="__main__":
    encode(Path(sys.argv[1]),sys.argv[2],int(sys.argv[3]))
