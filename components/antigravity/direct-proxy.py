"""Send Antigravity's model API HTTPS connections over the ISP uplink."""

import select
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


MODEL_API_HOSTS = {"cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com"}


def connect(host, port, interface):
    if port != 443 or host.lower().rstrip(".") not in MODEL_API_HOSTS:
        return socket.create_connection((host, port), timeout=10)

    last_error = OSError("no address for model API")
    for family, kind, protocol, _, address in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        upstream = socket.socket(family, kind, protocol)
        try:
            upstream.settimeout(10)
            upstream.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface)
            upstream.connect(address)
            return upstream
        except OSError as error:
            last_error = error
            upstream.close()
    raise last_error


def relay(client, upstream):
    peers = {client: upstream, upstream: client}
    for connection in peers:
        connection.settimeout(60)
    while peers:
        readable, _, _ = select.select(list(peers), [], [], 600)
        if not readable:
            return
        for connection in readable:
            peer = peers[connection]
            data = connection.recv(65536)
            if data:
                peer.sendall(data)
            else:
                peer.shutdown(socket.SHUT_WR)
                del peers[connection]


class ProxyHandler(BaseHTTPRequestHandler):
    rbufsize = 0
    timeout = 10

    def log_request(self, code="-", size="-"):
        pass

    def do_CONNECT(self):
        host, separator, port = self.path.rpartition(":")
        try:
            port_number = int(port)
            if not separator or not host or not 1 <= port_number <= 65535:
                raise ValueError
        except ValueError:
            self.send_error(400, "Invalid CONNECT authority")
            return

        try:
            upstream = connect(
                host.removeprefix("[").removesuffix("]"), port_number, self.server.uplink
            )
        except OSError:
            self.send_error(502, "Upstream connection failed")
            return

        with upstream:
            self.send_response_only(200, "Connection established")
            self.end_headers()
            try:
                relay(self.connection, upstream)
            except OSError:
                pass


if __name__ == "__main__":
    port, interface = sys.argv[1:]
    with ThreadingHTTPServer(("127.0.0.1", int(port)), ProxyHandler) as server:
        server.uplink = interface.encode() + b"\0"
        server.serve_forever()
