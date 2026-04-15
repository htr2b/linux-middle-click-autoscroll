#!/usr/bin/env python3

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from pynput import mouse


DEADZONE_RADIUS = 18
TICK_INTERVAL = 0.0025

MIN_VERTICAL_SPEED = 0.0
MAX_VERTICAL_SPEED = 11.0

MIN_HORIZONTAL_SPEED = 0.0
MAX_HORIZONTAL_SPEED = 5.0

MEDIUM_ZONE_RADIUS = 240
FAST_ZONE_RADIUS = 560

ENABLE_HORIZONTAL = False
INVERT_VERTICAL = False
INVERT_HORIZONTAL = False

XDOTOOL_CLICK_DELAY_MS = 0

SMOOTHING_UP = 0.18
SMOOTHING_DOWN = 0.12
STOP_DAMPING = 0.82

APP_NAME = "Middle Scroll"
SCRIPT_PATH = str(Path.home() / ".local" / "bin" / "middle_scroll.py")
AUTOSTART_PATH = Path.home() / ".config" / "autostart" / "middle_scroll.desktop"


@dataclass
class ScrollState:
    active: bool = False
    middle_down: bool = False
    anchor_x: int = 0
    anchor_y: int = 0
    current_x: int = 0
    current_y: int = 0
    last_tick: float = 0.0
    vertical_remainder: float = 0.0
    horizontal_remainder: float = 0.0
    current_vertical_speed: float = 0.0
    current_horizontal_speed: float = 0.0


state = ScrollState()
lock = threading.Lock()


def is_x11_session() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "x11"


def run_command(args: list[str]) -> None:
    subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def clamp(value: float, min_value: float, max_value: float) -> float:
    return max(min_value, min(value, max_value))


def smoothstep(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def compute_target_speed(distance: float, min_speed: float, max_speed: float) -> float:
    magnitude = abs(distance)

    if magnitude <= DEADZONE_RADIUS:
        return 0.0

    effective = magnitude - DEADZONE_RADIUS

    if effective <= MEDIUM_ZONE_RADIUS:
        ratio = effective / MEDIUM_ZONE_RADIUS
        speed = min_speed + (2.0 - min_speed) * smoothstep(ratio)
    elif effective <= FAST_ZONE_RADIUS:
        ratio = (effective - MEDIUM_ZONE_RADIUS) / (FAST_ZONE_RADIUS - MEDIUM_ZONE_RADIUS)
        speed = 2.0 + (5.0 - 2.0) * smoothstep(ratio)
    else:
        overflow = effective - FAST_ZONE_RADIUS
        speed = 5.0 + (overflow ** 0.58) * 0.10

    speed = clamp(speed, min_speed, max_speed)
    return speed if distance > 0 else -speed


def smooth_velocity(current: float, target: float) -> float:
    if target == 0.0:
        next_speed = current * STOP_DAMPING
        if abs(next_speed) < 0.03:
            return 0.0
        return next_speed

    factor = SMOOTHING_UP if abs(target) > abs(current) else SMOOTHING_DOWN
    return current + (target - current) * factor


def emit_batched_scroll(clicks: int, positive_button: str, negative_button: str) -> None:
    if clicks == 0:
        return

    button = positive_button if clicks > 0 else negative_button
    repeat = str(abs(clicks))

    run_command(
        [
            "xdotool",
            "click",
            "--repeat",
            repeat,
            "--delay",
            str(XDOTOOL_CLICK_DELAY_MS),
            button,
        ]
    )


def install_autostart() -> None:
    AUTOSTART_PATH.parent.mkdir(parents=True, exist_ok=True)
    content = f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Exec=/usr/bin/python3 {SCRIPT_PATH}
X-GNOME-Autostart-enabled=true
NoDisplay=false
Hidden=false
Terminal=false
"""
    AUTOSTART_PATH.write_text(content, encoding="utf-8")
    print(f"Autostart kuruldu: {AUTOSTART_PATH}")


def uninstall_autostart() -> None:
    if AUTOSTART_PATH.exists():
        AUTOSTART_PATH.unlink()
        print(f"Autostart silindi: {AUTOSTART_PATH}")
    else:
        print("Autostart zaten yok.")


def worker() -> None:
    while True:
        now = time.perf_counter()

        with lock:
            if state.last_tick == 0.0:
                state.last_tick = now

            dt = now - state.last_tick
            state.last_tick = now

            active = state.active and state.middle_down
            dx = state.current_x - state.anchor_x
            dy = state.current_y - state.anchor_y

            vertical_remainder = state.vertical_remainder
            horizontal_remainder = state.horizontal_remainder
            current_vertical_speed = state.current_vertical_speed
            current_horizontal_speed = state.current_horizontal_speed

        dt = clamp(dt, 0.0005, 0.02)

        if active:
            target_vertical_speed = compute_target_speed(
                dy,
                MIN_VERTICAL_SPEED,
                MAX_VERTICAL_SPEED,
            )
            target_horizontal_speed = (
                compute_target_speed(
                    dx,
                    MIN_HORIZONTAL_SPEED,
                    MAX_HORIZONTAL_SPEED,
                )
                if ENABLE_HORIZONTAL
                else 0.0
            )

            if INVERT_VERTICAL:
                target_vertical_speed *= -1.0

            if INVERT_HORIZONTAL:
                target_horizontal_speed *= -1.0

            next_vertical_speed = smooth_velocity(current_vertical_speed, target_vertical_speed)
            next_horizontal_speed = smooth_velocity(current_horizontal_speed, target_horizontal_speed)
        else:
            next_vertical_speed = smooth_velocity(current_vertical_speed, 0.0)
            next_horizontal_speed = smooth_velocity(current_horizontal_speed, 0.0)

        vertical_total = vertical_remainder + (next_vertical_speed * dt * 60.0)
        horizontal_total = horizontal_remainder + (next_horizontal_speed * dt * 60.0)

        vertical_clicks = int(vertical_total)
        horizontal_clicks = int(horizontal_total)

        emit_batched_scroll(vertical_clicks, positive_button="5", negative_button="4")

        if ENABLE_HORIZONTAL:
            emit_batched_scroll(horizontal_clicks, positive_button="7", negative_button="6")

        with lock:
            state.vertical_remainder = vertical_total - vertical_clicks
            state.horizontal_remainder = horizontal_total - horizontal_clicks
            state.current_vertical_speed = next_vertical_speed
            state.current_horizontal_speed = next_horizontal_speed

            if not active and state.current_vertical_speed == 0.0:
                state.vertical_remainder = 0.0

            if not active and state.current_horizontal_speed == 0.0:
                state.horizontal_remainder = 0.0

        time.sleep(TICK_INTERVAL)


def on_move(x: int, y: int) -> None:
    with lock:
        state.current_x = x
        state.current_y = y


def on_click(x: int, y: int, button: mouse.Button, pressed: bool) -> None:
    if button != mouse.Button.middle:
        return

    with lock:
        state.current_x = x
        state.current_y = y

        if pressed:
            state.middle_down = True
            state.active = True
            state.anchor_x = x
            state.anchor_y = y
            state.vertical_remainder = 0.0
            state.horizontal_remainder = 0.0
            state.current_vertical_speed = 0.0
            state.current_horizontal_speed = 0.0
        else:
            state.middle_down = False
            state.active = False


def cleanup(signum: int, frame: object) -> None:
    sys.exit(0)


def main() -> None:
    if len(sys.argv) > 1:
        arg = sys.argv[1].strip().lower()
        if arg == "--install-autostart":
            install_autostart()
            return
        if arg == "--remove-autostart":
            uninstall_autostart()
            return

    if not is_x11_session():
        print("Bu script X11 oturumunda çalışır. Wayland tespit edildi.")
        sys.exit(1)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    with mouse.Listener(on_move=on_move, on_click=on_click) as listener:
        listener.join()


if __name__ == "__main__":
    main()
