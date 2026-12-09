"""Player controls for a Gemini Connect-owned game on its own private X server only."""
import subprocess
import time
from typing import Annotated, Literal

from pydantic import BaseModel, Field


KEYS = {"up": "Up", "down": "Down", "left": "Left", "right": "Right",
        "confirm": "z", "cancel": "x", "menu": "Escape", "space": "space", "tab": "Tab"}


class GameStep(BaseModel, extra="forbid"):
    action: Literal["up", "down", "left", "right", "confirm", "cancel", "menu", "space", "tab", "wait"]
    repeat: Annotated[int, Field(ge=1, le=20)] = 1
    hold_ms: Annotated[int, Field(ge=35, le=2000)] = 85
    after_ms: Annotated[int, Field(ge=0, le=5000)] = 200


def play(session, steps, find_window, capture=None, before=None, key_event=None):
    if not session.runtime.private_display:
        raise ValueError("Game input requires a run_godot session opened with interactive=true (private display).")
    taps = sum(s.repeat for s in steps)
    millis = sum(s.repeat * (s.after_ms + (0 if s.action == "wait" else s.hold_ms)) for s in steps)
    if taps > 40 or millis > 25_000:
        raise ValueError("Split into smaller calls: at most 40 steps/repetitions and 25 seconds per call.")
    env = session.runtime.env

    def alive():
        if session.proc.poll() is not None or session.runtime.display.poll() is not None:
            raise RuntimeError("This private game session has ended.")

    def xdo(*args):
        return subprocess.run(["xdotool", *args], env=env, capture_output=True,
                              text=True, timeout=2, check=True).stdout.strip()

    with session.input_lock:
        alive()
        until = time.monotonic() + 4
        while not (win := find_window(session.proc.pid, env)):
            alive()
            if time.monotonic() >= until:
                raise RuntimeError("No visible game window for this session yet. Check get_godot_logs.")
            time.sleep(.1)
        wid, w, h = win
        # No -activate or global input on the user's desktop. XTEST runs on our
        # single-game Xvfb (no window manager); check the focus before every press.
        xdo("windowfocus", wid)
        if before:
            before(wid, env)
        for step in steps:
            for _ in range(step.repeat):
                alive()
                if step.action != "wait":
                    if xdo("getwindowfocus", "-f") != wid:
                        raise RuntimeError("The private game window lost focus; stopped before the next key.")
                    key = KEYS[step.action]
                    xdo("keydown", key)
                    try:
                        if key_event:
                            key_event(step.action, "down", time.time())
                        time.sleep(step.hold_ms / 1000)
                    finally:
                        xdo("keyup", key)
                        if key_event:
                            key_event(step.action, "up", time.time())
                time.sleep(step.after_ms / 1000)
        alive()
        info = {"game_session_id": session.game_session_id, "steps": len(steps), "elapsed_input_ms": millis,
                "target": f"private Godot window ({w}x{h})",
                "keys_sent": sum(s.repeat for s in steps if s.action != "wait")}
        return info, capture(wid, env) if capture else None
