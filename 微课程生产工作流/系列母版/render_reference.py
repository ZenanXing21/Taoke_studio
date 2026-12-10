"""Capture an editable HTML series master as a 1920×1080 PNG reference."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
import time
from urllib.request import urlopen

import websocket


def locate_chrome() -> Path:
    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ]
    return next((path for path in candidates if path.exists()), None)


class CDP:
    def __init__(self, socket):
        self.socket = socket
        self.counter = 0

    def call(self, method, params=None):
        self.counter += 1
        request_id = self.counter
        self.socket.send(json.dumps({"id": request_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.socket.recv())
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})

    def evaluate(self, expression):
        response = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True})
        if response.get("exceptionDetails"):
            raise RuntimeError(response["exceptionDetails"])
        return response.get("result", {}).get("value")


def main():
    parser = argparse.ArgumentParser(description="从 HTML/CSS 母版生成审核 PNG")
    parser.add_argument("--html", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    html = Path(args.html).resolve()
    output = Path(args.output).resolve()
    chrome_path = locate_chrome()
    if not html.is_file() or not chrome_path:
        raise FileNotFoundError("母版 HTML 或 Chrome/Edge 不存在")
    output.parent.mkdir(parents=True, exist_ok=True)
    profile = output.parent / ".chrome-reference-profile"
    chrome = subprocess.Popen([str(chrome_path), "--headless=new", "--disable-gpu", "--no-first-run",
                               "--no-default-browser-check", "--remote-debugging-port=9231",
                               "--remote-allow-origins=*", "--allow-file-access-from-files",
                               f"--user-data-dir={profile}", "--window-size=1920,1080", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    socket = None
    try:
        tabs = None
        for _ in range(100):
            try:
                tabs = json.load(urlopen("http://127.0.0.1:9231/json", timeout=1))
                break
            except Exception:
                time.sleep(.1)
        if not tabs:
            raise RuntimeError("离屏浏览器调试接口未启动")
        page = next(tab for tab in tabs if tab.get("type") == "page")
        socket = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=30, suppress_origin=True)
        cdp = CDP(socket)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {"width": 1920, "height": 1080,
                                                        "deviceScaleFactor": 1, "mobile": False})
        cdp.call("Page.navigate", {"url": html.as_uri()})
        for _ in range(100):
            try:
                ready = cdp.evaluate("document.readyState==='complete' && document.fonts.status==='loaded' && "
                                     "[...document.images].every(img=>img.complete && img.naturalWidth>0)")
                if ready:
                    break
            except RuntimeError:
                pass
            time.sleep(.1)
        else:
            raise RuntimeError("字体或图片未加载，拒绝生成不完整样图")
        size = cdp.evaluate("({w:document.documentElement.scrollWidth,h:document.documentElement.scrollHeight})")
        if size != {"w": 1920, "h": 1080}:
            raise RuntimeError(f"母版画布尺寸不是 1920×1080：{size}")
        encoded = cdp.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})["data"]
        output.write_bytes(base64.b64decode(encoded))
        print(output)
    finally:
        if socket:
            socket.close()
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()


if __name__ == "__main__":
    main()
