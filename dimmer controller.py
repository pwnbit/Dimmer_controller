import os
import sys
import threading
import traceback
import webbrowser

import PySimpleGUI as gui

import dimmer

# PySimpleGUI : https://pypi.org/project/PySimpleGUI/
# PySimpleGUI cookbook : https://pysimplegui.readthedocs.io/en/latest/cookbook/

VER = "v1.5.0"
TITLE = "Dimmer Controller"
BLOG_URL = "https://blog.naver.com/ic21107"
GITHUB_URL = "https://github.com/pwnbit/Dimmer_controller"
# exe로 실행하면 포함된 파일이 sys._MEIPASS에 풀린다.
ICON = os.path.join(getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__))), 'icon.ico')

EMPTY_TIMERS = ('Unset',) * 6
PRESETS = ('_0', '_20', '_40', '_60', '_80', '_100')
CONTROLS = ('_SYNC', '_SLIDER', '_MANUAL', '_APPLY') + PRESETS


def alert(message):
    gui.popup(message, title=TITLE, icon=ICON)


def make_window():
    gui.set_options(font=('맑은 고딕', 9))
    gui.theme('Dark Grey 2')

    # section1 : 연결 및 상태
    section1 = [
        [gui.Text("Dimmer IP", size=(12, 1)), gui.Input("", key='_IP', size=(14, 1)),
         gui.Button("Connect", key='_CONNECT', size=(9, 1), bind_return_key=True),
         gui.Button("Disconnect", key='_DISCONNECT', size=(9, 1), disabled=True, visible=False)],
        [gui.Text("Dimmer 시간", size=(12, 1)), gui.InputText("", key="_CLOCK", size=(19, 1), readonly=True),
         gui.Button("Sync", key='_SYNC', pad=(6, 1), disabled=True)],
        [gui.Text("Dimmer 밝기", size=(12, 1)),
         gui.Slider((0, 100), key='_SLIDER', default_value=0, orientation='h', size=(17, 20), enable_events=True,
                    disable_number_display=True, disabled=True),
         gui.Text("0%", key="_BRIGHTNESS", size=(12, 1), pad=(6, 0))]
    ]

    # section2 : 밝기 프리셋 및 타이머
    section2 = [
        [gui.HSeparator()],
        [gui.Frame("Presets", [
            [gui.Button(f"{key[1:]}%", key=key, disabled=True) for key in PRESETS] +
            [gui.Text("│", pad=(0, 0)),
             gui.InputText("", key='_MANUAL', size=(3, 1), disabled=True), gui.Text("%", pad=(0, 0)),
             gui.Button("Apply", key='_APPLY', disabled=True)]
        ])],
        [gui.Frame("Timer Settings", [[
            gui.Listbox(values=EMPTY_TIMERS, key='_TIMER', size=(70, 6), no_scrollbar=True)]])]
    ]

    layout = [
        [
            gui.Column([[gui.Button("Scan", key="_SCAN", size=(8, 1)),
                         gui.Text("0%", size=(4, 1), key='_PG')],
                        [gui.Listbox(values=(), key='_DEVICE', size=(14, 18), no_scrollbar=True, enable_events=True)]
                        ]),
            gui.Column([[gui.Text(f"{TITLE} - {VER}", font=('맑은 고딕', 18), text_color='#3399ff')],
                        [gui.pin(gui.Column(section1, key='_SECTION1'))],
                        [gui.pin(gui.Column(section2, key='_SECTION2'))],
                        [gui.Text(f'Blog: {BLOG_URL}', key='_BLOG', pad=(2, 1), enable_events=True)],
                        [gui.Text(f'Github: {GITHUB_URL}', key='_GITHUB', pad=(2, 1), enable_events=True)]
                        ])
        ]
    ]
    return gui.Window(f"{TITLE} - {VER}", layout, finalize=True, icon=ICON)


class App:
    """화면을 담당한다. 장치 통신과 검색은 다른 스레드에서 하고 결과만 이벤트로 받는다."""

    def __init__(self):
        self.window = make_window()
        self.session = None
        self.connected = False
        self.scan_stop = None  # 검색 중일 때만 값이 있다.
        self.slider_value = 0

    def run(self):
        while self.handle(*self.window.read()):
            pass

    def close(self):
        if self.session:
            self.session.close()
        if self.scan_stop:
            self.scan_stop.set()
        self.window.close()

    def handle(self, event, values):
        """이벤트 하나를 처리한다. 창이 닫혔으면 False를 돌려준다."""
        if event == gui.WINDOW_CLOSED:
            self.close()
            return False
        if event == '_CONNECT':
            self.connect(values['_IP'].strip())
        elif event == '_DISCONNECT':
            self.disconnect()
            self.window['_IP'].update("")
        elif event == '_SESSION':
            self.on_session(*values['_SESSION'])
        elif event in CONTROLS:
            if self.connected:
                self.control(event, values)
        elif event == '_SCAN':
            if self.scan_stop:
                self.stop_scan()
            else:
                self.start_scan()
        elif event == '_SCANPROGRESS':
            stop, percent, devices = values['_SCANPROGRESS']
            if stop is self.scan_stop:
                self.window['_PG'].update(f"{percent}%")
                self.window['_DEVICE'].update(devices)
        elif event == '_SCANDONE':
            stop, error = values['_SCANDONE']
            # 취소된 이전 검색의 알림은 무시한다.
            if stop is self.scan_stop:
                self.stop_scan()
                if error:
                    alert("장치를 검색할 수 없습니다. 네트워크 연결을 확인 해주세요.")
        elif event == '_DEVICE':
            # 연결 중에는 IP 칸이 실제 제어 중인 장치를 가리켜야 한다.
            if values['_DEVICE'] and not self.session:
                self.window['_IP'].update(values['_DEVICE'][0])
        elif event == '_BLOG':
            webbrowser.open(BLOG_URL)
        elif event == '_GITHUB':
            webbrowser.open(GITHUB_URL)
        return True

    # 연결
    def connect(self, ip):
        if self.session:
            return
        if not dimmer.is_ip(ip):
            alert("입력한 IP를 확인 해주세요.")
            return
        self.session = dimmer.Session(ip, self.emit_session)
        self.window['_IP'].update(ip, disabled=True)
        self.window['_CONNECT'].update(disabled=True, visible=False)
        self.window['_DISCONNECT'].update(disabled=False, visible=True)
        self.window['_CLOCK'].update("연결 중...")
        self.session.start()

    def disconnect(self):
        if self.session:
            self.session.close()
        self.session = None
        self.connected = False
        self.show_brightness(0, True)
        for key in CONTROLS:
            self.window[key].update(disabled=True)
        self.window['_CLOCK'].update("")
        self.window['_TIMER'].update(EMPTY_TIMERS)
        self.window['_IP'].update(disabled=False)
        self.window['_DISCONNECT'].update(disabled=True, visible=False)
        self.window['_CONNECT'].update(disabled=False, visible=True)

    def emit_session(self, *message):
        self.window.write_event_value('_SESSION', message)

    def on_session(self, session, kind, payload):
        if session is not self.session:
            return
        if kind == 'connected':
            self.connected = True
            # 비활성 상태의 슬라이더는 값이 바뀌지 않으므로 먼저 활성화한다.
            for key in CONTROLS:
                self.window[key].update(disabled=False)
            self.show_brightness(payload['brightness'], payload['on'])
            self.window['_CLOCK'].update(payload['clock'])
            self.window['_TIMER'].update(payload['timers'] or EMPTY_TIMERS)
        elif kind == 'status':
            # 더 새로운 요청이 있으면 조작 중인 슬라이더를 되돌리지 않는다.
            if payload['request'] == session.latest_request:
                self.show_brightness(payload['brightness'], payload['on'], payload['target'])
        elif kind == 'clock':
            self.window['_CLOCK'].update(payload)
        elif kind == 'failed':
            was_connected = self.connected
            self.disconnect()
            if isinstance(payload, dimmer.DimmerError):
                alert(str(payload))
            elif was_connected:
                alert("장치와 통신할 수 없어 연결을 해제했습니다. 장치의 연결 상태를 확인 해주세요.")
            elif isinstance(payload, TimeoutError):
                alert("연결 시간이 초과 되었습니다. 장치의 연결 상태를 확인 해주세요.")
            else:
                alert("장치에 연결할 수 없습니다. IP와 장치의 연결 상태를 확인 해주세요.")

    # 제어
    def show_brightness(self, percent, on, target=None):
        """글자는 현재 밝기를, 슬라이더는 목표 밝기를 나타낸다."""
        if not on:
            self.window['_BRIGHTNESS'].update("꺼짐")
            self.move_slider(0)
        elif target is None:
            self.window['_BRIGHTNESS'].update(f"{percent}%")
            self.move_slider(percent)
        else:
            self.window['_BRIGHTNESS'].update(f"{percent}% → {target}%")
            self.move_slider(target)

    def move_slider(self, percent):
        self.slider_value = percent
        self.window['_SLIDER'].update(percent)

    def control(self, event, values):
        if event == '_SYNC':
            self.session.sync_clock()
            return
        if event == '_MANUAL':
            return
        if event == '_SLIDER':
            percent = int(values['_SLIDER'])
            # 코드에서 슬라이더를 옮겨도 이벤트가 발생하므로 이미 반영한 값은 무시한다.
            if percent == self.slider_value:
                return
        elif event == '_APPLY':
            if not dimmer.is_number(values['_MANUAL']):
                alert("숫자만 입력 해주세요.")
                return
            percent = min(100, int(values['_MANUAL']))
        else:
            percent = int(event[1:])
        self.move_slider(percent)
        self.session.set_brightness(percent)

    # 검색
    def start_scan(self):
        stop = self.scan_stop = threading.Event()
        self.window['_SCAN'].update("Cancel")
        self.window['_PG'].update("0%")
        self.window['_DEVICE'].update([])
        threading.Thread(target=self.scan_worker, args=(stop,), daemon=True).start()

    def stop_scan(self):
        self.scan_stop.set()
        self.scan_stop = None
        self.window['_SCAN'].update("Scan")

    def scan_worker(self, stop):
        def emit(key, *message):
            if not stop.is_set():
                self.window.write_event_value(key, (stop, *message))

        error = None
        try:
            dimmer.scan(dimmer.local_hosts(), stop, lambda *args: emit('_SCANPROGRESS', *args))
        except Exception as e:
            traceback.print_exc()
            error = e
        emit('_SCANDONE', error)


if __name__ == '__main__':
    App().run()
