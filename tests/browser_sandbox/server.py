"""Static server for the attack page. It only listens on this computer and logs every request it gets.

python tests/browser_sandbox/server.py [port] [--meta-only]
--meta-only leaves out the policy header, to prove that the policy inside sandbox.html is enough by itself.
"""
import json
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend-react"
WEB = FRONTEND / "dist" if (FRONTEND / "dist" / "sandbox.html").is_file() else FRONTEND / "public"
PORT = int(next((arg for arg in sys.argv[1:] if arg.isdigit()), 5192))
hits = []


def sandbox_headers() -> dict:
    """The headers sandbox.html needs: its own policy again, plus what only a header can say."""
    page = (WEB / "sandbox.html").read_text(encoding="utf-8")
    policy = page.split('http-equiv="Content-Security-Policy" content="', 1)[1].split('"', 1)[0]
    return {
        "Content-Security-Policy": f"{policy}; frame-ancestors 'self'; sandbox allow-scripts",
        "X-Frame-Options": "SAMEORIGIN",
    }


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
                      ".wasm": "application/wasm", ".zip": "application/zip", "": "application/octet-stream"}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/hits":
            return self.reply(json.dumps(hits).encode())
        if path.startswith("/probe"):  # stands for the app's API; everything that arrives here is a leak
            hits.append(self.path)
            return self.reply(b"self.leaked = true;", "text/javascript")
        return super().do_GET()

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Access-Control-Allow-Origin", "*")  # so that only the sandbox policy can stop a request
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def translate_path(self, path):
        path = path.split("?")[0]
        if path in ("/", "/attack.html"):
            return str(ROOT / "tests" / "browser_sandbox" / "attack.html")
        if path.startswith("/src/sandbox/"):
            return str(FRONTEND / "src" / "sandbox" / Path(path).name)
        return super().translate_path(path)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.path.split("?")[0] == "/sandbox.html":
            if "--meta-only" not in sys.argv:
                for name, value in sandbox_headers().items():
                    self.send_header(name, value)
        else:
            self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT}/ serving {WEB}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), partial(Handler, directory=str(WEB))).serve_forever()
