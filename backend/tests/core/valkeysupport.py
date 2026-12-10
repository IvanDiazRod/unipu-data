"""A tiny fake Valkey (RESP) server for tests: it can also misbehave on purpose (modes: close, garbage, long, hang, error, wrong_pong)."""
import socketserver
import threading
import time


class FakeValkey:
    """A tiny RESP server. `mode` makes it misbehave: close, garbage, hang, long, error."""

    def __init__(self, password=None, username=None, mode="ok"):
        self.commands, self.password, self.username, self.mode = [], password, username, mode
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                outer.serve(self.request)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, userinfo="", path=""):
        return f"redis://{userinfo}127.0.0.1:{self.port}{path}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def read_command(self, connection):
        def line():
            data = b""
            while not data.endswith(b"\r\n"):
                chunk = connection.recv(1)
                if not chunk:
                    return None
                data += chunk
            return data[:-2]

        header = line()
        if header is None or not header.startswith(b"*"):
            return None
        words = []
        for _ in range(int(header[1:])):
            size = line()
            payload = b""
            while len(payload) < int(size[1:]) + 2:
                payload += connection.recv(int(size[1:]) + 2 - len(payload))
            words.append(payload[:-2].decode())
        return words

    def serve(self, connection):
        if self.mode == "close":
            return
        if self.mode == "garbage":
            connection.sendall(b"HTTP/1.1 400 Bad Request\r\n")
            return
        if self.mode == "long":
            connection.sendall(b"+" + b"x" * 10_000)          # no line ending, and the connection stays open
            time.sleep(3)
            return
        if self.mode == "hang":
            time.sleep(3)
            return
        while True:
            words = self.read_command(connection)
            if not words:
                return
            self.commands.append(words)
            name = words[0].upper()
            if self.mode == "error":
                connection.sendall(b"-LOADING the dataset is loading\r\n")
            elif name == "AUTH":
                given_user, given_password = (words[1], words[2]) if len(words) == 3 else (None, words[1])
                ok = given_password == self.password and given_user == self.username
                connection.sendall(b"+OK\r\n" if ok else b"-WRONGPASS invalid username-password pair\r\n")
            elif name == "SELECT":
                connection.sendall(b"+OK\r\n")
            elif name == "PING":
                connection.sendall(b"+NOPE\r\n" if self.mode == "wrong_pong" else b"+PONG\r\n")
            else:
                connection.sendall(b"-ERR unknown command\r\n")
