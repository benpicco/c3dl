"""Small local HTTP(S) and FTP servers for the tests."""
import http.server
import os
import re
import socket
import socketserver
import ssl
import threading
import time
from urllib.parse import unquote, urlsplit


class HTTPServer(http.server.ThreadingHTTPServer):
    """Serves `root`. The attributes below can be changed while running."""

    def __init__(self, root, cert=None):
        super().__init__(("127.0.0.1", 0), HTTPHandler)
        self.root = str(root)
        self.delay = 0         # seconds per 100000 bytes
        self.cut_at = None     # drop connections at this position in the file
        self.ranges = True     # support resuming
        self.requests = []     # (path, start offset)
        self.active = self.peak = 0
        self.lock = threading.Lock()
        scheme = "http"
        if cert:
            scheme = "https"
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert)
            self.socket = context.wrap_socket(self.socket, server_side=True)
        self.url = f"{scheme}://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    def handle_error(self, request, client_address):
        pass  # clients being killed is part of the tests

    def close(self):
        self.shutdown()
        self.server_close()


class HTTPHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, request, address, server):
        super().__init__(request, address, server, directory=server.root)

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return super().do_GET()  # listing, redirect or 404
        with open(path, "rb") as f:
            data = f.read()
        s = self.server
        match = re.match(r"bytes=(\d+)-", self.headers.get("Range", ""))
        pos = int(match[1]) if match and s.ranges else 0
        with s.lock:
            s.requests.append((unquote(urlsplit(self.path).path), pos))
            s.active += 1
            s.peak = max(s.peak, s.active)
        try:
            if pos and pos >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206 if pos else 200)
            if pos:
                self.send_header("Content-Range", f"bytes {pos}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(data) - pos))
            self.end_headers()
            end = len(data) if s.cut_at is None else s.cut_at
            while pos < end:
                self.wfile.write(data[pos:min(pos + 100000, end)])
                pos += 100000
                time.sleep(s.delay)
        finally:
            with s.lock:
                s.active -= 1


class FTPServer(socketserver.ThreadingTCPServer):
    address_family = socket.AF_INET6
    daemon_threads = True

    def __init__(self, root):
        super().__init__(("::1", 0), FTPHandler)
        self.root = str(root)
        self.url = f"ftp://[::1]:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    def handle_error(self, request, client_address):
        pass

    def close(self):
        self.shutdown()
        self.server_close()


class FTPHandler(socketserver.StreamRequestHandler):
    def finish(self):
        self.finish_listener()
        super().finish()

    def reply(self, line):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        cwd, rest, listener = "/", 0, None
        self.reply("220 ready")
        # A failed RETR leaves its data port unused.
        self.finish_listener = lambda: listener and listener.close()
        for raw in self.rfile:
            command, _, arg = raw.decode().rstrip("\r\n").partition(" ")
            command = command.upper()
            virtual = arg if arg.startswith("/") else f"{cwd.rstrip('/')}/{arg}"
            path = self.server.root + virtual
            if command == "USER":
                self.reply("331 password please")
            elif command == "PASS":
                self.reply("230 welcome")
            elif command == "SYST":
                self.reply("215 UNIX Type: L8")
            elif command == "PWD":
                self.reply(f'257 "{cwd}"')
            elif command == "TYPE":
                self.reply("200 ok")
            elif command == "CWD" and os.path.isdir(path):
                cwd = virtual
                self.reply("250 ok")
            elif command == "SIZE" and os.path.isfile(path):
                self.reply(f"213 {os.path.getsize(path)}")
            elif command == "EPSV":
                listener = socket.create_server(("::1", 0), family=socket.AF_INET6)
                self.reply(f"229 ok (|||{listener.getsockname()[1]}|)")
            elif command == "REST":
                rest = int(arg)
                self.reply("350 ok")
            elif command == "LIST" or command == "RETR" and os.path.isfile(path):
                if command == "LIST":
                    data = self.listing(self.server.root + cwd)
                else:
                    with open(path, "rb") as f:
                        data = f.read()[rest:]
                connection, _ = listener.accept()
                self.reply("150 here it comes")
                with connection:
                    connection.sendall(data)
                listener.close()
                rest = 0
                self.reply("226 done")
            elif command in ("CWD", "SIZE", "RETR"):
                self.reply("550 no such file or directory")
            elif command == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("502 not implemented")

    @staticmethod
    def listing(directory):
        lines = ["drwxr-xr-x 1 user group 0 Jan 01 2025 .",
                 "drwxr-xr-x 1 user group 0 Jan 01 2025 .."]
        for entry in os.scandir(directory):
            kind = "l" if entry.is_symlink() else "d" if entry.is_dir() else "-"
            target = f" -> {os.readlink(entry.path)}" if entry.is_symlink() else ""
            size = entry.stat(follow_symlinks=False).st_size
            lines.append(f"{kind}rwxr-xr-x 1 user group {size} Jan 01 2025 {entry.name}{target}")
        return "".join(line + "\r\n" for line in lines).encode()
