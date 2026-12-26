"""Wifi Dimmer 통신 모듈. GUI에 의존하지 않는다."""
import ipaddress
import queue
import select
import socket
import threading
import time
import traceback

import flux_led

DISCOVERY_PORT = 48899
DISCOVERY_MESSAGE = b'HF-A11ASSISTHREAD'


class DimmerError(Exception):
    """사용자에게 그대로 보여줄 수 있는 오류."""


def percent_to_byte(percent):
    percent = min(100, max(0, int(percent)))
    return int(round(percent * 255 / 100, 0))


def byte_to_percent(byte):
    byte = min(255, max(0, int(byte)))
    return int(round(byte * 100 / 255, 0))


def is_ip(val):
    try:
        ipaddress.IPv4Address(val)
        return True
    except ValueError:
        return False


def is_number(val):
    return val.isascii() and val.isdigit()


class Dimmer:
    """연결된 장치 하나. 모든 메서드는 네트워크 응답을 기다린다."""

    def __init__(self, ip, timeout=1):
        self._led = flux_led.WifiLedBulb(ipaddr=ip, timeout=timeout)
        self._base = None  # 밝기 조절의 기준이 되는 (모드, 색상)
        self._written = None  # 마지막 밝기 변경 직후의 채널 값
        try:
            self._check_available()
            if self._led.color_mode is None:
                raise DimmerError("밝기 조절을 지원하지 않는 장치입니다.")
        except Exception:
            self.close()
            raise

    def close(self):
        self._led.close()

    def _check_available(self):
        # flux_led는 응답이 없어도 예외 없이 available만 바꾼다.
        if not self._led.available:
            raise ConnectionError("no response from device")

    def _refresh(self):
        self._led.update_state()
        self._check_available()

    def brightness(self):
        led = self._led
        if led.color_mode == 'DIM':
            level = led.raw_state.warm_white
        elif led.color_mode == 'CCT':
            level = led.getWhiteTemperature()[1]
        else:
            level = max(led.rgbww)
        return byte_to_percent(level)

    def _current_color(self):
        mode = self._led.color_mode
        if mode == 'CCT':
            return mode, self._led.getWhiteTemperature()[0]
        return mode, tuple(self._led.rgbww)

    def _color_to_keep(self):
        """꺼지거나 어두워져 색상 정보가 사라져도 원래 색상을 유지한다."""
        if self._base and tuple(self._led.rgbww) == self._written:
            return self._base
        mode, color = self._current_color()
        if mode in ('RGB', 'RGBW', 'RGBWW'):
            channels = 3 if mode == 'RGB' else 5
            if not any(color[:channels]):
                color = (255, 255, 255, 0, 0) if mode == 'RGB' else (0, 0, 0, 255, 255)
        return mode, color

    def set_brightness(self, percent):
        """색상과 색온도는 그대로 두고 밝기만 바꾼다."""
        self._refresh()
        level = percent_to_byte(percent)
        self._base = mode, color = self._color_to_keep()
        led = self._led
        if mode == 'DIM':
            led.set_levels(w=level)
        elif mode == 'CCT':
            led.setWhiteTemperature(color, level)
        else:
            used = color[:3] if mode == 'RGB' else color
            r, g, b, *white = (round(c * level / max(used)) for c in used)
            if mode == 'RGB':
                led.set_levels(r, g, b)
            elif mode == 'RGBW':
                led.set_levels(r, g, b, white[0])
            else:
                led.set_levels(r, g, b, *white)
        self._refresh()
        self._written = tuple(led.rgbww)
        return self.brightness()

    def clock(self):
        clock = self._led.getClock()
        return str(clock) if clock else ""

    def sync_clock(self):
        self._led.setClock()
        self._refresh()
        return self.clock()

    def timers(self):
        try:
            return [str(timer) for timer in self._led.getTimers()]
        except ValueError:
            return ["타이머를 읽을 수 없습니다."]


class Session:
    """연결부터 해제까지 장치 통신을 전담하는 스레드.

    결과는 emit(session, kind, payload)로 알린다.
      connected: {'brightness', 'clock', 'timers'}
      brightness: (요청 번호, 실제 밝기)
      clock: 시간
      failed: 예외 (이후 세션은 종료된다)
    """

    def __init__(self, ip, emit):
        self.ip = ip
        self.latest_request = 0
        self._emit_callback = emit
        self._commands = queue.Queue()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def set_brightness(self, percent):
        self.latest_request += 1
        self._commands.put(('brightness', (self.latest_request, percent)))

    def sync_clock(self):
        self._commands.put(('clock', None))

    def close(self):
        self._closed.set()
        self._commands.put(('close', None))

    def join(self, timeout=None):
        self._thread.join(timeout)

    def _emit(self, kind, payload):
        if not self._closed.is_set():
            self._emit_callback(self, kind, payload)

    def _next_commands(self):
        """쌓인 요청을 종류별로 마지막 것만 남긴다. 슬라이더 요청이 밀리지 않게 한다."""
        commands = dict([self._commands.get()])
        while True:
            try:
                kind, payload = self._commands.get_nowait()
            except queue.Empty:
                return commands
            commands[kind] = payload

    def _run(self):
        dimmer = None
        try:
            dimmer = Dimmer(self.ip)
            self._emit('connected', {
                'brightness': dimmer.brightness(),
                'clock': dimmer.clock(),
                'timers': dimmer.timers(),
            })
            while not self._closed.is_set():
                commands = self._next_commands()
                if self._closed.is_set():
                    break
                if 'brightness' in commands:
                    request, percent = commands['brightness']
                    self._emit('brightness', (request, dimmer.set_brightness(percent)))
                if 'clock' in commands:
                    self._emit('clock', dimmer.sync_clock())
        except Exception as e:
            traceback.print_exc()
            self._emit('failed', e)
        finally:
            if dimmer:
                dimmer.close()


def local_hosts():
    """이 PC가 속한 사설 네트워크(/24)의 모든 주소. 외부 서버에 접속하지 않는다."""
    addresses = set()
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        # UDP connect는 패킷을 보내지 않고 사용할 로컬 주소만 정한다.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 9))
            addresses.add(sock.getsockname()[0])
    except OSError:
        pass
    hosts = []
    networks = set()
    for address in map(ipaddress.IPv4Address, addresses):
        if address.is_private and not (address.is_loopback or address.is_link_local or address.is_unspecified):
            networks.add(ipaddress.IPv4Network(f"{address}/24", strict=False))
    for network in sorted(networks):
        hosts.extend(str(host) for host in network.hosts())
    return hosts


def scan(hosts, stop, progress, rounds=2, wait=1.5):
    """모든 주소에 한꺼번에 질의하고 응답한 디머의 IP 목록을 돌려준다.

    progress(percent, devices)를 진행 중에 호출하고, stop 이벤트가 설정되면 멈춘다.
    """
    if not hosts:
        raise DimmerError("연결된 로컬 네트워크를 찾을 수 없습니다.")
    found = set()

    def devices():
        return sorted(found, key=ipaddress.IPv4Address)

    def receive(sock, timeout):
        if not select.select([sock], [], [], timeout)[0]:
            return
        try:
            data, address = sock.recvfrom(128)
        except OSError:
            # Windows는 닫힌 포트의 ICMP 응답을 ConnectionResetError로 알린다.
            return
        # 정상 응답: "IP,MAC,모델"
        if data != DISCOVERY_MESSAGE and data.count(b',') >= 2:
            found.add(address[0])

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        for turn in range(rounds):
            for i, host in enumerate(hosts):
                if stop.is_set():
                    return devices()
                try:
                    sock.sendto(DISCOVERY_MESSAGE, (host, DISCOVERY_PORT))
                except OSError:
                    pass
                if i % 32 == 31:
                    receive(sock, 0.005)
            start = time.monotonic()
            while (elapsed := time.monotonic() - start) < wait:
                if stop.is_set():
                    return devices()
                progress(int((turn + elapsed / wait) / rounds * 100), devices())
                step_end = time.monotonic() + 0.1
                while (left := step_end - time.monotonic()) > 0:
                    receive(sock, left)
    progress(100, devices())
    return devices()
