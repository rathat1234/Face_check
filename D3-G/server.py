"""D3-G prototype server. Run with Python 3; no extra packages."""
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import json
import os
from datetime import datetime, timezone
ROOT = Path(__file__).resolve().parent
class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,directory=str(ROOT),**kwargs)
    def do_GET(self):
        if self.path.split('?')[0] == '/api/status':
            try:
                p=ROOT/'status.json'
                if datetime.now().timestamp()-p.stat().st_mtime > 15:
                    raise ValueError('stale')
                data=json.loads(p.read_text(encoding='utf-8'))
                if not isinstance(data,dict): raise ValueError('invalid')
            except (OSError,ValueError):
                data={'state':'offline','message':'watch.py 데이터 없음 또는 15초 이상 미갱신'}
            body=json.dumps(data,ensure_ascii=False).encode()
            self.send_response(200);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        elif self.path.split('?')[0] in ('/','/index.html') or self.path.startswith('/captures/'):
            super().do_GET()
        else:
            self.send_error(404)
    def list_directory(self,path):
        self.send_error(403);return None
if __name__=='__main__':
    ThreadingHTTPServer((os.environ.get('HOST','127.0.0.1'),8080),Handler).serve_forever()
