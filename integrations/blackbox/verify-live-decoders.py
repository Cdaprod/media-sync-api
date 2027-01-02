"""Bounded live playback and artwork checks. No PhotoKit requests or media writes."""
import concurrent.futures
import http.server
import json
import os
import secrets
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request



def main():
    db = sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro', uri=True)
    rows = db.execute("SELECT id,revision FROM media_assets WHERE source='desktop_filesystem' ORDER BY id").fetchall()
    token = os.environ['BRIDGE_TOKEN']

    def request(path, headers=None):
        return urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8795'+path,
            headers={'Authorization':'Bearer '+token, **(headers or {})}), timeout=30)

    # A short-lived loopback relay keeps the gateway credential out of process arguments.
    capability = secrets.token_urlsafe(32)
    allowed = {f'{capability}/{i}': (asset, revision) for i, (asset, revision) in enumerate(rows)}
    class Relay(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            item = allowed.get(self.path.lstrip('/'))
            if not item:
                self.send_error(404)
                return
            asset, revision = item
            path = '/api/assets/'+asset+'/stream?revision='+urllib.parse.quote(revision)
            headers = {k:self.headers[k] for k in ('Range','If-Range') if k in self.headers}
            try:
                with request(path, headers) as response:
                    self.send_response(response.status)
                    for key in ('Content-Type','Content-Length','Content-Range','Accept-Ranges','ETag'):
                        if response.headers.get(key):
                            self.send_header(key, response.headers[key])
                    self.end_headers()
                    while block := response.read(65536):
                        self.wfile.write(block)
            except (OSError, urllib.error.URLError):
                pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1',0), Relay)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def decode(index):
        start = time.monotonic()
        url = f'http://127.0.0.1:{server.server_port}/{capability}/{index}'
        try:
            result = subprocess.run(['ffmpeg','-nostdin','-v','error','-threads','1',
                '-probesize','2000000','-analyzeduration','2000000','-i',url,
                '-frames:v','1','-an','-c:v','mjpeg','-f','image2pipe','pipe:1'],
                capture_output=True, timeout=60)
            return result.returncode==0 and result.stdout.startswith(b'\xff\xd8'), time.monotonic()-start
        except subprocess.TimeoutExpired:
            return False, time.monotonic()-start

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            decoded = list(pool.map(decode, range(len(rows))))
    finally:
        server.shutdown()
        server.server_close()
        db.close()
    times = sorted(t for ok,t in decoded if ok)
    def percentile(p):
        return round(times[max(0, int((len(times)*p+99)//100)-1)]*1000) if times else None
    print(json.dumps(dict(assets=len(rows), decoded_first_frames=sum(ok for ok,_ in decoded),
        decode_ms=dict(p50=percentile(50),p95=percentile(95),p99=percentile(99),samples=len(times)),
        presented_frames_measured=False, photo_acquisition_requested=False)))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps(dict(error=type(exc).__name__)))
        raise SystemExit(1)
