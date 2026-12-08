#!/usr/bin/env python3
"""Test the phone page's firmware update against the real tag, from a PC.

Drives headless Chromium (`apt install chromium`) over the DevTools protocol
(--remote-debugging-pipe, no extra Python packages) through the same steps a
person takes on the page: Connect, pick Tag-* in Chrome's device chooser,
choose the .img file, press "Update the tag", accept the confirm box.

  python3 -I tools/web_ota_test.py check             is Web Bluetooth usable?
  python3 -I tools/web_ota_test.py ota <file.img>    run an update; hold the
                                                     tag's button for DRAWING
                                                     MODE (waits up to 5 min)
  --url <address>   another copy of the page (default: the GitHub Pages site)

Then check the version with: tools/keychain_ble.py "status" (within 1 minute
of the restart). See notes/TECHNICAL-NOTES.md section 19.
"""
import json
import os
import subprocess
import sys
import threading
import time
import queue
import tempfile

URL = "https://anhtu0310.github.io/epaper_openhaystack/"
PROFILE = tempfile.mkdtemp(prefix="kc-chromium-")      # fresh browser profile


class Chrome:
    def __init__(self):
        r_chrome, w_me = os.pipe()          # chrome reads fd 3
        r_me, w_chrome = os.pipe()          # chrome writes fd 4
        args = ["chromium", "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={PROFILE}",
                "--no-first-run", "--no-default-browser-check", "--enable-experimental-web-platform-features",
                "--enable-features=WebBluetooth", "about:blank"]
        cmd = " ".join(args) + f" 3<&{r_chrome} 4>&{w_chrome}"
        self.p = subprocess.Popen(["bash", "-c", "exec " + cmd], pass_fds=(r_chrome, w_chrome),
                                  stdout=subprocess.DEVNULL, stderr=open(os.path.join(PROFILE, "chromium.log"), "w"))
        os.close(r_chrome)
        os.close(w_chrome)
        self.w, self.r = os.fdopen(w_me, "wb", buffering=0), os.fdopen(r_me, "rb", buffering=0)
        self.n, self.replies, self.events, self.lock = 0, {}, queue.Queue(), threading.Lock()
        self.cv = threading.Condition()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        buf = b""
        while True:
            chunk = self.r.read(65536)
            if not chunk:
                return
            buf += chunk
            while b"\0" in buf:
                msg, buf = buf.split(b"\0", 1)
                m = json.loads(msg)
                if "id" in m:
                    with self.cv:
                        self.replies[m["id"]] = m
                        self.cv.notify_all()
                else:
                    self.events.put(m)

    def send(self, method, params=None, session=None, timeout=30):
        with self.lock:
            self.n += 1
            i = self.n
        m = {"id": i, "method": method, "params": params or {}}
        if session:
            m["sessionId"] = session
        self.w.write(json.dumps(m).encode() + b"\0")
        end = time.time() + timeout
        with self.cv:
            while i not in self.replies:
                if not self.cv.wait(max(0.01, end - time.time())) and time.time() > end:
                    raise TimeoutError(method)
            r = self.replies.pop(i)
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error']}")
        return r.get("result", {})

    def close(self):
        try:
            self.send("Browser.close", timeout=5)
        except Exception:
            pass
        self.p.wait(10)


def page(c):
    tid = c.send("Target.createTarget", {"url": "about:blank"})["targetId"]
    s = c.send("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]
    for m in ("Page.enable", "Runtime.enable", "DOM.enable"):
        c.send(m, session=s)
    return s


def ev(c, s, expr, gesture=False, timeout=30):
    r = c.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True,
                                    "userGesture": gesture}, session=s, timeout=timeout)
    if "exceptionDetails" in r:
        raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", r["exceptionDetails"]))
    return r["result"].get("value")


def goto(c, s):
    c.send("Page.navigate", {"url": URL + f"?t={int(time.time())}"}, session=s)
    for _ in range(100):
        if ev(c, s, "document.readyState") == "complete" and ev(c, s, "!!window.KcOta"):
            return
        time.sleep(0.2)
    raise TimeoutError("page load")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def check():
    c = Chrome()
    try:
        s = page(c)
        goto(c, s)
        log("page loaded; secure:", ev(c, s, "window.isSecureContext"),
            "| navigator.bluetooth:", ev(c, s, "!!navigator.bluetooth"))
        log("adapter available:", ev(c, s, "navigator.bluetooth ? navigator.bluetooth.getAvailability() : null"))
    finally:
        c.close()


def status(c, s):
    return ev(c, s, "document.getElementById('status').textContent")


def ota(img):
    c = Chrome()
    try:
        s = page(c)
        c.send("DeviceAccess.enable", session=s)
        goto(c, s)
        log("page loaded; bluetooth available:", ev(c, s, "navigator.bluetooth.getAvailability()"))
        deadline = time.time() + 300
        picked = False
        while not picked and time.time() < deadline:
            ev(c, s, "document.getElementById('connect').click(), 1", gesture=True)
            prompt_until = time.time() + 45
            while time.time() < prompt_until:
                try:
                    e = c.events.get(timeout=1)
                except queue.Empty:
                    continue
                if e.get("method") == "DeviceAccess.deviceRequestPrompted":
                    p = e["params"]
                    tags = [d for d in p["devices"] if (d.get("name") or "").startswith("Tag-")]
                    if tags:
                        log("chooser lists", tags[0]["name"], "- selecting it")
                        c.send("DeviceAccess.selectPrompt", {"id": p["id"], "deviceId": tags[0]["id"]}, session=s)
                        picked = True
                        break
                    last = p["id"]
            if not picked:
                log("no tag in the chooser yet (hold the button for DRAWING MODE); asking again")
                try:
                    c.send("DeviceAccess.cancelPrompt", {"id": last}, session=s)
                except Exception:
                    pass
                time.sleep(1)
        if not picked:
            raise SystemExit("gave up: the tag never showed up in the chooser")
        for _ in range(150):
            if ev(c, s, "document.getElementById('connect').textContent") == "Connected" and \
               "Connected to" in status(c, s):
                break
            time.sleep(0.2)
        log("status:", status(c, s))
        doc = c.send("DOM.getDocument", session=s)
        node = c.send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": "#otafile"}, session=s)
        c.send("DOM.setFileInputFiles", {"files": [os.path.abspath(img)], "nodeId": node["nodeId"]}, session=s)
        time.sleep(1)
        log("file:", ev(c, s, "document.getElementById('otainfo').textContent"))
        if ev(c, s, "document.getElementById('otago').disabled"):
            raise SystemExit("Update button is disabled")
        ev(c, s, "document.getElementById('otago').click(), 1", gesture=True)
        last, t0, done = "", time.time(), False
        while time.time() - t0 < 120 and not done:
            try:
                e = c.events.get(timeout=0.3)
                if e.get("method") == "Page.javascriptDialogOpening":
                    log("confirm box:", e["params"]["message"].replace("\n", " / "))
                    c.send("Page.handleJavaScriptDialog", {"accept": True}, session=s)
            except queue.Empty:
                pass
            st = status(c, s)
            if st != last:
                pct = st.split(": ")[1].split(" %")[0] if st.startswith("Sending firmware") else None
                if pct is None or int(pct) % 25 == 0:
                    log("status:", st)
                last = st
            if "and the tag accepted it" in st or ev(c, s, "document.getElementById('status').classList.contains('err')"):
                done = True
        time.sleep(3)
        log("final status:", status(c, s))
        log("error shown:", ev(c, s, "document.getElementById('status').classList.contains('err')"))
    finally:
        c.close()


if __name__ == "__main__":
    argv = sys.argv[1:]
    if "--url" in argv:
        i = argv.index("--url")
        URL = argv[i + 1]
        del argv[i:i + 2]
    if argv[:1] == ["check"]:
        check()
    elif argv[:1] == ["ota"] and len(argv) == 2:
        ota(argv[1])
    else:
        sys.exit(__doc__)
