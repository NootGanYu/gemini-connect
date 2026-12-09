import asyncio
import json
import math
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations
from pydantic import Field
from .game_input import GameStep, play


SLOTS = threading.BoundedSemaphore(2)


def record(session, find_window, steps, seconds, fps, style):
    nominal = sum(s.repeat*((0 if s.action=="wait" else s.hold_ms)+s.after_ms) for s in steps)
    if nominal > seconds*1000 - 150:
        raise ValueError("The input sequence must fit in the clip; shorten it or use a longer recording.")
    if not SLOTS.acquire(blocking=False):
        raise RuntimeError("Two clips are already recording/encoding.")
    try:
        with tempfile.TemporaryDirectory(prefix="bridge-clip-",dir=session.runtime.dir.parent) as tmp:
            folder = Path(tmp)
            with (folder/"capture.log").open("wb") as log:
                proc = None
                events = []
                def begin(wid,env):
                    nonlocal proc
                    proc = subprocess.Popen([
                        "ffmpeg","-nostdin","-hide_banner","-nostats","-loglevel","info","-y",
                        "-f","x11grab","-probesize","32","-analyzeduration","0","-window_id",wid,
                        "-framerate",str(fps),"-draw_mouse","0","-i",env["DISPLAY"],
                        "-t",str(seconds),"-frames:v",str(math.ceil(seconds*fps)),
                        "-vf","setpts=PTS-STARTPTS,scale=w='min(iw,896)':h='min(ih,640)':force_original_aspect_ratio=decrease:force_divisible_by=2,showinfo",
                        "-fps_mode","passthrough","-threads","1","-q:v","3","-atomic_writing","1",
                        str(folder/"frame-%03d.jpg")],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=log)
                    deadline=time.monotonic()+4
                    while not (folder/"frame-001.jpg").is_file():
                        if proc.poll() is not None or time.monotonic()>deadline:
                            raise RuntimeError("Could not capture a first frame from this private Godot window.")
                        time.sleep(.01)
                def finish(wid,env):
                    if proc.wait(timeout=seconds+4) != 0:
                        raise RuntimeError("Game window capture failed: "+(folder/"capture.log").read_text(errors="replace")[-400:])
                try:
                    info,_ = play(session,steps,find_window,finish,before=begin,
                                  key_event=lambda action,edge,t: events.append((action,edge,t)))
                finally:
                    if proc and proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
            count = len(list(folder.glob("frame-*.jpg")))
            trace = (folder/"capture.log").read_text(errors="replace")
            stamps = [round(1000*float(m)) for m in re.findall(r"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:([0-9.eE+-]+)",trace)][:count]
            if len(stamps)!=count or count<2 or stamps[-1]<seconds*1000-350:
                raise RuntimeError("Incomplete game clip; no partial animation was published.")
            stamps = [t-stamps[0] for t in stamps]
            start = re.search(r"Duration: N/A, start: (\d+\.\d+)",trace)
            if start and abs(float(start[1])-time.time())<60:
                info["key_events"] = [{"action":a,"edge":e,"ms":round(1000*(t-float(start[1])))} for a,e,t in events]
                info["all_keys_in_clip"] = all(0<=s["ms"]<=seconds*1000 for s in info["key_events"])
            (folder/"times.json").write_text(json.dumps(stamps))
            encoded = subprocess.run([sys.executable,"-I",str(Path(__file__).with_name("clip_encode.py")),
                      str(folder),style,str(round(seconds*1000))],capture_output=True,text=True,timeout=40)
            if encoded.returncode:
                raise RuntimeError("Could not encode game clip: "+encoded.stderr[-400:])
            info.update(duration_s=seconds,requested_fps=fps,frames=count,frame_times_ms=stamps,
                        max_frame_gap_ms=max(b-a for a,b in zip(stamps,stamps[1:])),
                        **json.loads(encoded.stdout))
            return info,{kind:(folder/name).read_bytes() for kind,name in (("webp","clip.webp"),("jpeg","sheet.jpg"))
                         if (folder/name).exists()}
    finally:
        SLOTS.release()


def add_clip(mcp, runner, find_window, publish):
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
    async def capture_clip(game_session_id: str, seconds: Annotated[float,Field(ge=2,le=4)]=3,
                           fps: Annotated[int,Field(ge=8,le=30)]=20,
                           output: Literal["both","webp","sheet"]="both",
                           steps: Annotated[list[GameStep],Field(max_length=32)]=[]) -> list:
        """Record 2–4s of a private Gemini Connect Godot session (never the desktop). Optional player steps begin after the first captured frame. Returns a timed animated WebP and/or a labelled contact sheet sampled about every 150 ms, plus download links and measured frame times."""
        session = runner.get(game_session_id)
        if session is None or not session.runtime.private_display:
            raise ValueError("Use a live run_godot interactive=true, keep_running=true game_session_id.")
        info, media = await asyncio.to_thread(record,session,find_window,steps,seconds,fps,output)
        for fmt,data in media.items():
            info["animation" if fmt=="webp" else "contact_sheet"] = await asyncio.to_thread(publish,data,fmt)
        # Some MCP clients decode only the first WebP frame: prefer the entire sheet inline.
        fmt = "jpeg" if "jpeg" in media else "webp"
        return [json.dumps(info,ensure_ascii=False), Image(data=media[fmt],format=fmt)]
