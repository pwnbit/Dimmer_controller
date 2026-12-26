import contextlib
import io
import queue
import socket
import threading
import time
import unittest
from unittest import mock

import dimmer
from tests.fake_device import FakeDevice, FakeDiscovery

IP = '127.0.0.21'


class ValueTest(unittest.TestCase):
    def test_percent_round_trip(self):
        for percent in range(101):
            self.assertEqual(dimmer.byte_to_percent(dimmer.percent_to_byte(percent)), percent)
        self.assertEqual(dimmer.percent_to_byte(500), 255)
        self.assertEqual(dimmer.percent_to_byte(-1), 0)

    def test_validation(self):
        self.assertTrue(dimmer.is_ip('192.168.0.1'))
        for bad in ('999.1.1.1', '1.1.1.1abc', '1.1.1', ''):
            self.assertFalse(dimmer.is_ip(bad), bad)
        self.assertTrue(dimmer.is_number('50'))
        for bad in ('½', '-1', '1.5', ''):
            self.assertFalse(dimmer.is_number(bad), bad)


class DeviceTest(unittest.TestCase):
    def device(self, *args, **kwargs):
        device = FakeDevice(IP, *args, **kwargs)
        self.addCleanup(device.close)
        return device

    def open(self):
        d = dimmer.Dimmer(IP)
        self.addCleanup(d.close)
        return d

    def test_dimmers_use_their_output_channel(self):
        for model in (0x21, 0x41):
            with self.subTest(model=hex(model)):
                device = FakeDevice(IP, model, [128, 0, 0, 0, 0])
                try:
                    d = dimmer.Dimmer(IP)
                    self.assertEqual(d.brightness(), 50)
                    for percent in (20, 0, 100):
                        self.assertEqual(d.set_brightness(percent), percent)
                        # 단색 디머는 빨강 바이트가 실제 출력이다.
                        self.assertEqual(device.raw[0], dimmer.percent_to_byte(percent))
                    d.close()
                finally:
                    device.close()

    def test_rgb_keeps_color(self):
        device = self.device(0x33, [0, 200, 100, 0, 0])
        d = self.open()
        self.assertEqual(d.set_brightness(100), 100)
        self.assertEqual(device.raw[:3], [0, 255, 128])
        d.set_brightness(1)
        d.set_brightness(0)
        self.assertEqual(device.raw[:3], [0, 0, 0])
        d.set_brightness(100)
        self.assertEqual(device.raw[:3], [0, 255, 128])

    def test_rgb_color_changed_elsewhere(self):
        device = self.device(0x33, [255, 0, 0, 0, 0])
        d = self.open()
        d.set_brightness(50)
        device.raw[:3] = 0, 0, 255
        d._led._transition_complete_time = 0  # 전환 대기 시간이 지난 상태
        d.set_brightness(50)
        self.assertEqual(device.raw[:3], [0, 0, 128])

    def test_rgbcw_white_keeps_temperature(self):
        device = self.device(0x25, [0, 0, 0, 200, 50], mode=0x05, nine_byte=True)
        d = self.open()
        before = d._led.getWhiteTemperature()[0]
        d.set_brightness(40)
        d.set_brightness(0)
        self.assertEqual(d.set_brightness(100), 100)
        self.assertEqual(device.raw[:3], [0, 0, 0])
        self.assertAlmostEqual(d._led.getWhiteTemperature()[0], before, delta=40)

    def test_rgbcw_color_survives_zero(self):
        device = self.device(0x25, [255, 0, 0, 0, 0], mode=0x05, nine_byte=True)
        d = self.open()
        d.set_brightness(0)
        d.set_brightness(100)
        self.assertEqual(device.raw, [255, 0, 0, 0, 0])

    def test_clock_and_timers(self):
        device = self.device(0x21, [128, 0, 0, 0, 0])
        d = self.open()
        self.assertEqual(d.clock(), '2021-03-21 10:20:30')
        self.assertEqual(d.timers(), ['Unset'] * 6)
        d.sync_clock()
        self.assertEqual(device.clock_set, 1)

    def test_silent_device_is_an_error(self):
        device = self.device(0x21, [128, 0, 0, 0, 0])
        d = self.open()
        device.silent = True
        with self.assertRaises(ConnectionError):
            d.set_brightness(10)


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.device = FakeDevice(IP, 0x21, [128, 0, 0, 0, 0])
        self.addCleanup(self.device.close)
        self.events = queue.Queue()
        self.session = dimmer.Session(IP, lambda s, kind, payload: self.events.put((kind, payload)))
        self.addCleanup(self.session.close)

    def test_burst_is_coalesced(self):
        for percent in range(1, 81):
            self.session.set_brightness(percent)
        self.session.start()
        self.assertEqual(self.events.get(timeout=5)[0], 'connected')
        self.assertEqual(self.events.get(timeout=5), ('brightness', (80, 80)))
        self.assertEqual(len(self.device.writes), 1)

    def test_lost_device_is_reported(self):
        self.session.start()
        self.events.get(timeout=5)
        self.device.close()
        with contextlib.redirect_stderr(io.StringIO()):
            self.session.set_brightness(10)
            self.assertEqual(self.events.get(timeout=20)[0], 'failed')
            self.session.join(5)

    def test_no_events_after_close(self):
        self.session.close()
        self.session.start()
        self.session.join(5)
        self.assertTrue(self.events.empty())


class ScanTest(unittest.TestCase):
    HOSTS = [f'127.0.0.{i}' for i in range(1, 255)]

    def test_finds_only_dimmers(self):
        for server in (FakeDiscovery('127.0.0.30'), FakeDiscovery('127.0.0.4'), FakeDiscovery('127.0.0.5', b'\xff?')):
            self.addCleanup(server.close)
        progress = []
        start = time.monotonic()
        found = dimmer.scan(self.HOSTS, threading.Event(), lambda *a: progress.append(a))
        self.assertEqual(found, ['127.0.0.4', '127.0.0.30'])
        self.assertEqual(progress[-1], (100, found))
        self.assertLess(time.monotonic() - start, 6)

    def test_stop(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        start = time.monotonic()
        dimmer.scan(self.HOSTS, stop, lambda *a: None)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_no_network(self):
        with self.assertRaises(dimmer.DimmerError):
            dimmer.scan([], threading.Event(), lambda *a: None)

    def test_local_hosts(self):
        with mock.patch.object(socket, 'gethostbyname_ex',
                               return_value=('', [], ['10.1.2.3', '127.0.0.1', '169.254.1.1'])), \
                mock.patch.object(socket, 'socket', side_effect=OSError):
            hosts = dimmer.local_hosts()
        self.assertEqual((len(hosts), hosts[0], hosts[-1]), (254, '10.1.2.1', '10.1.2.254'))


if __name__ == '__main__':
    unittest.main()
