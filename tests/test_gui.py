"""실제 PySimpleGUI 창과 모의 장치로 화면 동작을 확인한다."""
import contextlib
import importlib.util
import io
import os
import pathlib
import time
import unittest
from unittest import mock

from tests.fake_device import FakeDevice, FakeDiscovery

# 테스트를 여러 프로세스로 동시에 실행해도 겹치지 않게 한다.
IP = f'127.0.1.{os.getpid() // 4 % 250 + 1}'
ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('dimmer_controller', ROOT / 'dimmer controller.py')
main = importlib.util.module_from_spec(spec)
spec.loader.exec_module(main)


class GuiTest(unittest.TestCase):
    def setUp(self):
        self.alerts = []
        patcher = mock.patch.object(main, 'alert', self.alerts.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (('FADE_INTERVAL', 0.01), ('POLL_INTERVAL', 0.3)):
            patcher = mock.patch.object(main.dimmer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.device = FakeDevice(IP, 0x21, [128, 0, 0, 0, 0])
        self.addCleanup(self.device.close)
        self.app = main.App()
        self.addCleanup(self.app.close)
        self.window = self.app.window

    def pump(self, until, timeout=15):
        end = time.monotonic() + timeout
        while not until():
            self.assertLess(time.monotonic(), end, 'timed out')
            self.app.handle(*self.window.read(timeout=20))

    def settle(self, seconds=0.5):
        end = time.monotonic() + seconds
        self.pump(lambda: time.monotonic() > end)

    def click(self, key):
        self.window[key].widget.invoke()
        self.settle(0.05)

    def connect(self):
        self.window['_IP'].update(IP)
        self.click('_CONNECT')
        self.pump(lambda: self.app.connected)

    def state(self, key):
        return str(self.window[key].widget['state'])

    def slider(self):
        return self.window['_SLIDER'].widget.get()

    def test_controls(self):
        self.assertEqual(self.state('_SYNC'), 'disabled')
        self.connect()
        self.assertEqual(self.slider(), 50)
        self.assertEqual(self.window['_BRIGHTNESS'].get(), '50%')
        self.assertEqual(self.window['_CLOCK'].get(), '2021-03-21 10:20:30')
        self.settle()
        self.assertEqual(self.device.writes, [], '연결만으로 밝기를 바꾸면 안 된다')

        self.click('_20')
        self.pump(lambda: self.device.raw[0] == 51)
        self.settle()
        self.assertEqual(self.slider(), 20)
        self.assertEqual(len(self.device.writes), 30)

        self.window['_SLIDER'].widget.set(70)
        self.pump(lambda: self.device.raw[0] == 178)
        self.window['_MANUAL'].update('35')
        self.click('_APPLY')
        self.pump(lambda: self.device.raw[0] == 89)
        self.window['_MANUAL'].update('½')
        self.click('_APPLY')
        self.assertEqual(len(self.alerts), 1)
        self.click('_0')
        self.pump(lambda: self.device.raw[0] == 0)
        self.settle()
        self.assertEqual(self.slider(), 0)

        self.click('_SYNC')
        self.pump(lambda: self.device.clock_set == 1)
        # 연결 중 다른 장치를 골라도 IP 칸은 그대로다.
        self.app.handle('_DEVICE', {'_DEVICE': ['10.0.0.1']})
        self.assertEqual(self.window['_IP'].get(), IP)

        self.click('_60')
        self.click('_DISCONNECT')
        self.settle()
        self.assertEqual(self.slider(), 0)
        self.assertEqual(self.state('_SYNC'), 'disabled')
        self.assertEqual(self.state('_CONNECT'), 'normal')
        self.app.handle('_DEVICE', {'_DEVICE': ['10.0.0.1']})
        self.assertEqual(self.window['_IP'].get(), '10.0.0.1')

    def test_off_and_fading_display(self):
        self.device.on = False
        self.connect()
        self.assertEqual((self.window['_BRIGHTNESS'].get(), self.slider()), ('꺼짐', 0))
        self.device.on = True
        self.pump(lambda: self.window['_BRIGHTNESS'].get() == '50%')
        self.assertEqual(self.slider(), 50)
        self.settle()
        self.assertEqual(self.device.writes, [], '상태 표시만으로 밝기를 바꾸면 안 된다')
        self.click('_60')
        self.pump(lambda: self.window['_BRIGHTNESS'].get() == '55% → 60%')
        self.assertEqual(self.slider(), 60)
        self.pump(lambda: self.window['_BRIGHTNESS'].get() == '60%')

    def test_lost_device_does_not_block_window(self):
        self.connect()
        self.device.silent = True
        with contextlib.redirect_stderr(io.StringIO()):
            self.click('_80')
            longest = 0
            end = time.monotonic() + 20
            while self.app.connected:
                self.assertLess(time.monotonic(), end)
                start = time.monotonic()
                self.app.handle(*self.window.read(timeout=20))
                longest = max(longest, time.monotonic() - start)
        self.assertLess(longest, 0.5)
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.window['_IP'].get(), IP)
        self.device.silent = False
        self.click('_CONNECT')
        self.pump(lambda: self.app.connected)

    def test_connect_failures(self):
        self.window['_IP'].update('999.1.1.1abc')
        self.click('_CONNECT')
        self.assertEqual(len(self.alerts), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.window['_IP'].update('127.0.0.99')
            self.click('_CONNECT')
            self.pump(lambda: len(self.alerts) == 2, 20)
        self.assertEqual(self.state('_CONNECT'), 'normal')

    def test_scan(self):
        server = FakeDiscovery('127.0.2.31')
        self.addCleanup(server.close)
        hosts = [f'127.0.2.{i}' for i in range(1, 255)]
        with mock.patch.object(main.dimmer, 'local_hosts', return_value=hosts):
            for _ in range(2):  # 한 번 더 눌러 바로 다시 검색할 수 있어야 한다.
                self.click('_SCAN')
                self.assertEqual(self.window['_SCAN'].get_text(), 'Cancel')
                self.pump(lambda: self.app.scan_stop is None)
                self.assertEqual(self.window['_SCAN'].get_text(), 'Scan')
                self.assertEqual(self.window['_DEVICE'].get_list_values(), ['127.0.2.31'])
                self.assertEqual(self.window['_PG'].get(), '100%')
            self.click('_SCAN')
            self.click('_SCAN')
            self.assertIsNone(self.app.scan_stop)
        with mock.patch.object(main.dimmer, 'local_hosts', return_value=[]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.click('_SCAN')
            self.pump(lambda: len(self.alerts) == 1)
        self.assertEqual(self.window['_SCAN'].get_text(), 'Scan')


if __name__ == '__main__':
    unittest.main()
