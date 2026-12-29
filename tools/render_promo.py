# -*- coding: utf-8 -*-
"""把 AudioStrip-promo.html 逐帧渲染成 MP4（无头 Chrome + CDP + ffmpeg）。"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

import websocket
from imageio_ffmpeg import get_ffmpeg_exe

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = "file:///" + os.path.join(HERE, "AudioStrip-promo.html").replace("\\", "/") + "?render=1"
OUT = os.path.join(HERE, "AudioStrip-promo.mp4")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9337
FPS = 30
W, H = 1920, 1080


def main():
    frames = tempfile.mkdtemp(prefix="promo_frames_")
    profile = tempfile.mkdtemp(prefix="promo_chrome_")
    print("frames ->", frames)
    chrome = subprocess.Popen([
        CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
        "--remote-debugging-port=%d" % PORT, "--user-data-dir=" + profile,
        "--window-size=%d,%d" % (W, H), "--force-device-scale-factor=1",
        "--disable-lcd-text", "--allow-file-access-from-files",
        "about:blank",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ws = None
    try:
        targets = []
        for _ in range(120):
            try:
                targets = json.load(urlopen("http://127.0.0.1:%d/json" % PORT, timeout=1))
                if targets:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        page = [t for t in targets if t.get("type") == "page"][0]
        ws = websocket.create_connection(page["webSocketDebuggerUrl"], max_size=80 * 1024 * 1024)
        mid = [0]

        def cmd(method, params=None):
            mid[0] += 1
            ws.send(json.dumps({"id": mid[0], "method": method, "params": params or {}}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == mid[0]:
                    return msg

        cmd("Page.enable")
        cmd("Runtime.enable")
        cmd("Emulation.setDeviceMetricsOverride",
            {"width": W, "height": H, "deviceScaleFactor": 1, "mobile": False})
        cmd("Page.navigate", {"url": PAGE})

        ok = False
        for _ in range(150):
            r = cmd("Runtime.evaluate", {"expression": "window.__ready===true", "returnByValue": True})
            if r.get("result", {}).get("result", {}).get("value"):
                ok = True
                break
            time.sleep(0.1)
        if not ok:
            raise RuntimeError("页面没准备好：__ready 未置位")

        total = cmd("Runtime.evaluate",
                    {"expression": "window.__total", "returnByValue": True})["result"]["result"]["value"]
        count = int(total / 1000.0 * FPS)
        print("总时长 %.1fs，渲染 %d 帧 @%dfps" % (total / 1000.0, count, FPS))

        t0 = time.time()
        for i in range(count):
            ms = i * 1000.0 / FPS
            cmd("Runtime.evaluate", {"expression": "window.__seek(%f)" % ms, "returnByValue": True})
            shot = cmd("Page.captureScreenshot", {"format": "png", "fromSurface": True})
            data = base64.b64decode(shot["result"]["data"])
            with open(os.path.join(frames, "f%05d.png" % i), "wb") as f:
                f.write(data)
            if i % 60 == 0:
                el = time.time() - t0
                print("  %4d/%d  %.0fs" % (i, count, el), flush=True)

        # 结尾多停 0.5s
        last = os.path.join(frames, "f%05d.png" % (count - 1))
        for k in range(int(FPS * 0.5)):
            shutil.copyfile(last, os.path.join(frames, "f%05d.png" % (count + k)))
        total_frames = count + int(FPS * 0.5)
    finally:
        try:
            if ws:
                ws.close()
        except Exception:
            pass
        chrome.terminate()
        try:
            chrome.wait(timeout=8)
        except Exception:
            chrome.kill()

    ff = get_ffmpeg_exe()
    print("ffmpeg:", ff)
    cmdline = [ff, "-y", "-framerate", str(FPS), "-i", os.path.join(frames, "f%05d.png"),
               "-c:v", "libx264", "-preset", "medium", "-crf", "19",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", OUT]
    subprocess.run(cmdline, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    print("done:", OUT, "%.1f MB" % (os.path.getsize(OUT) / 1048576.0),
          "%.1fs" % (total_frames / float(FPS)))
    shutil.rmtree(frames, ignore_errors=True)
    shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    main()
