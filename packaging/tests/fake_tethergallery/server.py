"""A stand-in TetherGallery device for tests, built from its page (index.html,
the real one): GET cgi-bin/get_images.py[?id=N], images/<name>,
cgi-bin/do_commands.py?command=camera|like_add|reject_add|clear|reload.
Shots: drop a JPEG into <dir>/images, or GET /test/shoot?name=...&from=... (test hook).
The real device's exact snippet markup and toggle answers aren't known: the
snippets here use the attributes its page reads (indexNumber, fname, like,
img_path, alt, prevIndex)."""
import html
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(sys.argv[1])
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
IMAGES = ROOT / "images"
IMAGES.mkdir(parents=True, exist_ok=True)
HERE = Path(__file__).resolve().parent
lock = threading.Lock()
state = {"items": [], "seen": set(), "marks": {}}   # items: [(index, name)]
STATE_FILE = ROOT / "state.json"


def load():
    if STATE_FILE.exists():
        d = json.loads(STATE_FILE.read_text())
        state["items"] = [tuple(x) for x in d["items"]]
        state["marks"] = d["marks"]
        state["seen"] = {n for _, n in state["items"]}


def save():
    STATE_FILE.write_text(json.dumps({"items": state["items"], "marks": state["marks"]}))


def scan():
    with lock:
        for p in sorted(IMAGES.iterdir(), key=lambda p: p.stat().st_mtime):
            if p.suffix.lower() in (".jpg", ".jpeg") and p.name not in state["seen"]:
                state["seen"].add(p.name)
                idx = (state["items"][-1][0] + 1) if state["items"] else 1
                state["items"].append((idx, p.name))
                save()


def snippet(idx, name):
    like = state["marks"].get(name, "neutral")
    cls = "thumbnailbox" + ("" if like == "neutral" else " " + like)
    n = html.escape(name, quote=True)
    return (f'<div class="{cls}" indexNumber="{idx}" like="{like}" fname="{n}">'
            f'<a class="thumbnailclick" indexNumber="{idx}" prevIndex="{idx - 1}" img_path="images/{n}" alt="{n}">'
            f'<img class="thumbnailimages" src="images/{n}"></a></div>\n')


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body: bytes, ctype="text/html"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == "/test/shoot":          # test hook: "take" a shot (copy <dir>/samples/<from> in)
            import shutil
            name = os.path.basename(q.get("name", "DSC_9999.JPG"))
            shutil.copyfile(ROOT / "samples" / os.path.basename(q.get("from", "sample.jpg")), IMAGES / (name + ".part"))
            os.replace(IMAGES / (name + ".part"), IMAGES / name)
            scan()
            return self.send(b"ok\n", "text/plain")
        scan()
        if u.path in ("/", "/index.html"):
            return self.send((HERE / "index.html").read_bytes())
        if u.path == "/cgi-bin/get_images.py":
            with lock:
                if "id" in q:
                    nxt = [(i, n) for i, n in state["items"] if i > int(q["id"] or 0)]
                    out = snippet(*nxt[0]) if nxt else ""          # one at a time
                else:
                    out = "".join(snippet(i, n) for i, n in reversed(state["items"]))   # newest first
            return self.send(out.encode())
        if u.path == "/cgi-bin/do_commands.py":
            cmd, f = q.get("command"), q.get("file", "")
            with lock:
                if cmd == "camera":
                    return self.send(b"Nikon D810\n", "text/plain")
                if cmd == "battery" and os.environ.get("FAKE_TG_BATTERY"):   # test hook: a device that reports it
                    return self.send((os.environ["FAKE_TG_BATTERY"] + "\n").encode(), "text/plain")
                if cmd in ("like_add", "reject_add"):
                    want = "like" if cmd == "like_add" else "reject"
                    if state["marks"].get(f) == want:
                        state["marks"][f] = "neutral"
                        save()
                        return self.send(b"toggle_off\n", "text/plain")
                    state["marks"][f] = want
                    save()
                    return self.send(b"ok\n", "text/plain")
                if cmd == "clear":
                    for p in IMAGES.iterdir():
                        p.unlink()
                    state["items"], state["seen"], state["marks"] = [], set(), {}
                    save()
                    return self.send(b"cleared\n", "text/plain")
                return self.send(b"ok\n", "text/plain")
        if u.path.startswith("/images/"):
            p = IMAGES / urllib.parse.unquote(u.path[len("/images/"):])
            if p.is_file():
                return self.send(p.read_bytes(), "image/jpeg")
        self.send_error(404)


load()
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
