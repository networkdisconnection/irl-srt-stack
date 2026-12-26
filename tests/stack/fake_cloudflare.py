"""The two Cloudflare API calls srt-failover needs, for one A record. GET / shows the record and its history to the test."""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

zone, name, token, address = sys.argv[1:5]
record = {"id": "r1", "type": "A", "name": name, "content": address, "ttl": 60, "proxied": False}
history = [address]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, code, result=None, error=""):
        body = {"success": code == 200, "errors": [{"code": code, "message": error}] if error else [], "result": result}
        data = json.dumps(body if self.path != "/" else {"record": record, "history": history}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        base = "/client/v4/zones/%s/dns_records" % zone
        if self.path == "/":
            return self.answer(200)
        if self.headers.get("Authorization") != "Bearer " + token:
            return self.answer(403, error="Authentication error")
        if self.command == "GET" and self.path == "%s?type=A&name=%s" % (base, name):
            return self.answer(200, [record])
        if re.fullmatch(re.escape(base) + "/r1", self.path):
            if self.command == "PATCH":
                record.update(body)
                history.append(record["content"])
            return self.answer(200, record)
        return self.answer(404, error="not found")

    do_GET = do_PATCH = handle_api


ThreadingHTTPServer(("0.0.0.0", 18080), H).serve_forever()
