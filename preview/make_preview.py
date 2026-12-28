#!/usr/bin/env python3
"""Render preview.png: the panel's four pages, side by side.

Builds a desktop (ESPHome "host") copy of ../office-panel.yaml in which only the
ESP32 hardware is swapped out: the screen becomes a headless SDL display and the
clock reads this computer's time. Every page, style and font comes from the real
config, so the picture shows exactly what the panel draws. Sample weather, music
and button states are filled in, each page is captured, and the four captures
are joined with gray gutters.

Needs: uv (runs ESPHome), SDL2 and ImageMagick.
Run:   python3 preview/make_preview.py
"""

import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CONFIG = REPO / "office-panel.yaml"
OUT = REPO / "preview.png"
BUILD = HERE / "preview.yaml"  # generated, git-ignored

PAGES = ["today_tile", "music_tile", "lights_tile", "settings_tile"]
GUTTER = 20
GUTTER_COLOR = "#787878"

# Top-level sections that only make sense on the ESP32
DROP = {
    "esp32", "psram", "safe_mode", "ota", "wifi", "captive_portal",
    "button", "spi", "i2c", "touchscreen",
}


def split_sections(text):
    """Split a YAML file into (key, text) pairs, one per top-level key."""
    sections, key, lines = [], None, []
    for line in text.splitlines(keepends=True):
        m = re.match(r"^([a-z_]+):", line)
        if m:
            sections.append((key, "".join(lines)))
            key, lines = m.group(1), []
        lines.append(line)
    sections.append((key, "".join(lines)))
    return sections


def preview_sequence(art_url):
    steps = [
        "- delay: 3s",
        "- lvgl.widget.hide: offline_icon",
        "- script.execute: update_clock",
        # Today
        '- lvgl.label.update: {id: temp_label, text: "47°"}',
        '- lvgl.label.update: {id: weather_icon, text: "\\U000F0595"}',
        '- lvgl.label.update: {id: forecast_label, text: "High 50°  Low 38°"}',
        # Music
        '- lvgl.label.update: {id: title_label, text: "Sample Song Title"}',
        '- lvgl.label.update: {id: artist_label, text: "Sample Artist"}',
        '- lvgl.label.update: {id: play_icon, text: "\\U000F03E4"}',
        "- lvgl.slider.update: {id: volume_slider, value: 55}",
        f'- online_image.set_url: {{id: album_art, url: "{art_url}"}}',
        "- component.update: album_art",
        # Lights
        "- lvgl.widget.update: {id: lamps_button, state: {checked: true}}",
        '- lvgl.label.update: {id: garage_status, text: "Closed"}',
        # Settings
        "- light.turn_on: {id: backlight, brightness: 80%}",
        "- delay: 3s",
    ]
    for i, page in enumerate(PAGES, 1):
        steps += [
            f"- lvgl.tileview.select: {{id: screens, tile_id: {page}, animated: false}}",
            "- delay: 1s",
            f'- snapshot.take: {{id: panel_display, filename: "page{i}"}}',
            "- delay: 500ms",
        ]
    steps.append("- lambda: exit(0);")
    return "".join(f"        {s}\n" for s in steps)


def build_config(art_url):
    out = []
    for key, text in split_sections(CONFIG.read_text()):
        if key in DROP:
            continue
        if key == "esphome":
            text = (
                "esphome:\n"
                "  name: office-panel-preview\n"
                "  friendly_name: Office Panel Preview\n"
                "  on_boot:\n"
                "    - priority: -100\n"
                "      then:\n"
                "        - script.execute: sync_screen_slider\n"
                "    - priority: -200\n"
                "      then:\n"
                + preview_sequence(art_url)
                + "\nhost:\n\n"
            )
        elif key == "logger":
            text = "logger:\n  level: WARN\n\n"
        elif key == "api":
            text = "api:\n\n"
        elif key == "output":
            text = (
                "output:\n"
                "  - platform: template\n"
                "    id: backlight_pwm\n"
                "    type: float\n"
                "    write_action:\n"
                '      - lambda: ""\n\n'
            )
        elif key == "display":
            text = (
                "display:\n"
                "  - platform: sdl\n"
                "    id: panel_display\n"
                "    headless: true\n"
                "    dimensions: 480x480\n"
                "    update_interval: never\n"
                "    auto_clear_enabled: false\n\n"
            )
        elif key == "time":
            text = text.replace("platform: homeassistant", "platform: host", 1)
        elif key == "lvgl":
            # A headless display has no touchscreen
            text = text.replace("  touchscreens: panel_touch\n", "", 1)
        elif key == "sensor":
            # The Wi-Fi signal sensor needs the ESP32's Wi-Fi
            text = re.sub(r"  - platform: wifi_signal\n(?:    .*\n|\n)*", "", text)
        out.append(text)
    BUILD.write_text("".join(out))


def main():
    tmp = Path(tempfile.mkdtemp(prefix="office-panel-preview-"))
    try:
        # Stand-in album art, served on localhost for the panel to download
        art_dir = tmp / "art"
        art_dir.mkdir()
        subprocess.run(
            ["magick", "-size", "480x480", "xc:", "-sparse-color", "Bilinear",
             "0,0 #3b3fb5 479,0 #c8325a 0,479 #2d8a6a 479,479 #e07a2e",
             "-quality", "90", str(art_dir / "art.jpg")],
            check=True,
        )
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(  # noqa: E731
            *a, directory=str(art_dir), **k)
        http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        art_url = f"http://127.0.0.1:{server.server_address[1]}/art.jpg"

        build_config(art_url)
        shots = tmp / "shots"
        shots.mkdir()
        env = dict(os.environ, ESPHOME_SNAPSHOT_DIR=str(shots), SDL_VIDEODRIVER="offscreen")
        subprocess.run(
            ["uvx", "esphome", "run", "--no-logs", str(BUILD)],
            cwd=HERE, env=env, check=False, timeout=1800,
        )
        pages = [shots / f"page{i}.bmp" for i in range(1, len(PAGES) + 1)]
        missing = [p.name for p in pages if not p.exists()]
        if missing:
            sys.exit(f"No capture for: {', '.join(missing)} (found: {sorted(os.listdir(shots))})")

        subprocess.run(
            ["magick", *map(str, pages), "-background", GUTTER_COLOR,
             "-splice", f"{GUTTER}x0", "+append", "-chop", f"{GUTTER}x0",
             "-strip", str(OUT)],
            check=True,
        )
        print(f"Wrote {OUT}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
