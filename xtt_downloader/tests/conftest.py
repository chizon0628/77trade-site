import http.server
import io
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def make_jpeg(w=640, h=480, seed=0) -> bytes:
    from PIL import Image
    import random
    rnd = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(0, h, 4):
        for x in range(0, w, 4):
            c = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
            for dy in range(4):
                for dx in range(4):
                    px[x + dx, y + dy] = c
    b = io.BytesIO()
    im.save(b, "JPEG", quality=95)
    return b.getvalue()


def make_mp4(tmp: Path, seconds=3, audio=True, bitrate="2M") -> bytes:
    out = tmp / f"v_{seconds}_{int(audio)}_{bitrate}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc2=duration={seconds}:size=640x480:rate=25"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest"]
    cmd += ["-pix_fmt", "yuv420p", "-b:v", bitrate, "-maxrate", bitrate, "-bufsize", bitrate, str(out)]
    subprocess.run(cmd, check=True)
    return out.read_bytes()


class FileServer:
    """Serves in-memory files with Range support and injectable faults.

    faults[path] = list of actions consumed one per request:
      "drop:N"  send N bytes then close the connection
      "500"     reply HTTP 500
      "404"     reply HTTP 404
      "corrupt" send the file with bytes flipped in the middle
      "slow"    send in small chunks with sleeps (for pause tests)
    """

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.faults: dict[str, list[str]] = {}
        self.requests: list[tuple[str, str | None]] = []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                import time
                path = self.path.split("?")[0]
                rng = self.headers.get("Range")
                srv.requests.append((path, rng))
                data = srv.files.get(path)
                act = (srv.faults.get(path) or [None]).pop(0) if srv.faults.get(path) else None
                if data is None or act == "404":
                    self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers(); return
                if act == "500":
                    self.send_response(500); self.send_header("Content-Length", "0"); self.end_headers(); return
                if act == "corrupt":
                    data = bytearray(data)
                    for i in range(len(data) // 2, len(data) // 2 + 2000):
                        data[i] ^= 0xFF
                    data = bytes(data)
                start = 0
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(data)}")
                        self.send_header("Content-Length", "0"); self.end_headers(); return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if act and act.startswith("drop:"):
                    n = int(act.split(":")[1])
                    self.wfile.write(body[:n]); self.wfile.flush()
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                if act == "slow":
                    for i in range(0, len(body), 4096):
                        try:
                            self.wfile.write(body[i:i + 4096]); self.wfile.flush()
                        except OSError:
                            return
                        time.sleep(0.02)
                    return
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def server(monkeypatch):
    for v in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    s = FileServer()
    yield s
    s.close()
