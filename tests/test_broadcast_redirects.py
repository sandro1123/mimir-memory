"""A broadcast credential must never follow an HTTP redirect."""
import http.server
import threading

import pytest

from mimir_v8.feishu_broadcast import DeliveryError, _post


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_broadcast_refuses_redirect_without_second_request(status):
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.respond()

        def do_GET(self):
            self.respond()

        def respond(self):
            seen.append(self.path)
            if self.path == "/start":
                self.send_response(status)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/leak")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"code": 0}')

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(DeliveryError) as error:
            _post(f"http://127.0.0.1:{server.server_port}/start", {},
                  code="send_failed", token="test-broadcast-" + "redirect")
        assert str(error.value) == "send_failed"
        assert seen == ["/start"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
