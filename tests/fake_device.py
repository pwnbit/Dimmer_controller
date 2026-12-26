"""Magic Home 장치를 흉내 내는 TCP/UDP 서버."""
import socket
import socketserver
import threading


def checksum(data):
    return bytes(data) + bytes([sum(data) & 0xFF])


class FakeDevice:
    """raw: 장치가 가진 원본 채널 값 [r, g, b, w, cw]."""

    def __init__(self, ip, model, raw, mode=0, version=1, nine_byte=False, on=True):
        self.ip = ip
        self.model = model
        self.raw = list(raw)
        self.mode = mode or model
        self.version = version
        self.nine_byte = nine_byte
        self.on = on
        self.silent = False
        self.writes = []
        self.clock_set = 0
        self.connections = set()
        device = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                device.connections.add(self.request)
                try:
                    while data := self.request.recv(1024):
                        reply = device.reply(data)
                        if reply and not device.silent:
                            self.request.sendall(reply)
                except OSError:
                    pass
                finally:
                    device.connections.discard(self.request)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            block_on_close = False

        self.server = Server((ip, 5577), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def reply(self, data):
        if data[:3] == b'\x81\x8a\x8b':
            r, g, b, w, cw = self.raw
            return checksum([0x81, self.model, 0x23 if self.on else 0x24, 0x61, self.mode, 0x10, r, g, b, w, self.version, cw, 0xF0])
        if data[0] == 0x31:
            self.writes.append(bytes(data))
            if self.version >= 2:  # 단색 디머는 v2부터 밝기를 바꾸면 켜진다.
                self.on = True
            if self.nine_byte:
                r, g, b, w, cw, write_mode = data[1:7]
            else:
                r, g, b, w, write_mode = data[1:6]
                cw = 0
            if write_mode != 0x0F:
                self.raw[:3] = r, g, b
            if write_mode != 0xF0:
                self.raw[3:] = w, cw
        elif data[:3] == b'\x11\x1a\x1b':
            return checksum([0x0F, 0x11, 0x14, 21, 3, 21, 10, 20, 30, 7, 0])
        elif data[:2] == b'\x10\x14':
            self.clock_set += 1
        elif data[:3] == b'\x22\x2a\x2b':
            size = 94 if self.nine_byte else 88
            return checksum([0x0F, 0x22] + [0] * (size - 3))
        return None

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        for connection in list(self.connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class FakeDiscovery:
    """검색 질의에 응답하는 UDP 서버."""

    def __init__(self, ip, reply=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((ip, 48899))
        self.reply = reply if reply is not None else f"{ip},ACCF23000001,AK001-ZJ200".encode()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                _, address = self.sock.recvfrom(100)
                self.sock.sendto(self.reply, address)
            except OSError:
                return

    def close(self):
        self.sock.close()
