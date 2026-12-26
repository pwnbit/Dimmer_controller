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
    def start(self, raw=128, interval=0.0, poll=60, **kwargs):
        for name, value in (('FADE_INTERVAL', interval), ('POLL_INTERVAL', poll)):
            patcher = mock.patch.object(dimmer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.device = FakeDevice(IP, 0x41, [raw, 0, 0, 0, 0], **kwargs)
        self.addCleanup(self.device.close)
        self.events = queue.Queue()
        self.session = dimmer.Session(IP, lambda s, kind, payload: self.events.put((kind, payload)))
        self.addCleanup(self.session.join, 5)
        self.addCleanup(self.session.close)
        self.session.start()
        kind, payload = self.events.get(timeout=5)
        self.assertEqual(kind, 'connected')
        return payload

    def finish(self):
        while True:
            kind, status = self.events.get(timeout=20)
            self.assertEqual(kind, 'status')
            if status['target'] is None:
                return status

    def levels(self):
        return [dimmer.byte_to_percent(write[1]) for write in self.device.writes]

    def test_fades_one_percent_at_a_time(self):
        self.start()
        self.session.set_brightness(60)
        self.assertEqual(self.finish()['brightness'], 60)
        self.assertEqual(self.levels(), list(range(51, 61)))
        self.session.set_brightness(55)
        self.finish()
        self.assertEqual(self.levels()[10:], [59, 58, 57, 56, 55])

    def test_fade_speed(self):
        self.start(interval=0.2)
        start = time.monotonic()
        self.session.set_brightness(56)
        self.finish()
        self.assertGreaterEqual(time.monotonic() - start, 1.0)

    def test_off_light_starts_from_zero(self):
        # 꺼진 장치에 80%가 저장되어 있어도 1%부터 켜져야 한다.
        connected = self.start(raw=204, version=2, on=False)
        self.assertEqual((connected['brightness'], connected['on']), (80, False))
        self.session.set_brightness(0)
        self.assertFalse(self.finish()['on'])
        self.assertEqual(self.device.writes, [], '꺼진 조명에 0%를 보내 켜면 안 된다')
        self.session.set_brightness(4)
        self.assertTrue(self.finish()['on'])
        self.assertEqual(self.levels(), [1, 2, 3, 4])

    def test_light_that_stays_off(self):
        self.start(raw=204, version=1, on=False)
        self.session.set_brightness(50)
        self.assertFalse(self.finish()['on'])
        self.assertEqual(self.levels(), [1])

    def test_new_target_continues_from_current(self):
        self.start(interval=0.05)
        self.session.set_brightness(100)
        while self.events.get(timeout=5)[1]['brightness'] < 55:
            pass
        self.session.set_brightness(45)
        while self.finish()['request'] != 2:
            pass
        levels = [50] + self.levels()
        self.assertEqual(levels[-1], 45)
        self.assertLess(max(levels), 60)
        self.assertEqual({abs(a - b) for a, b in zip(levels, levels[1:])}, {1})

    def test_close_stops_fade(self):
        self.start(interval=0.05)
        self.session.set_brightness(100)
        self.events.get(timeout=5)
        self.session.close()
        self.session.join(5)
        count = len(self.device.writes)
        time.sleep(0.2)
        self.assertEqual(len(self.device.writes), count)
        self.assertLess(self.levels()[-1], 60)

    def test_polls_external_changes(self):
        self.start(poll=0.1)
        self.device.raw[0] = 26
        self.device.on = False
        status = self.finish()
        self.assertEqual((status['brightness'], status['on']), (0, False))
        self.device.on = True
        while not (status := self.finish())['on']:
            pass
        self.assertEqual(status['brightness'], 10)
        # 외부에서 바뀐 밝기를 기준으로 시작한다.
        self.session.set_brightness(12)
        while self.finish()['request'] != 1:
            pass
        self.assertEqual(self.levels(), [11, 12])

    def test_lost_device_is_reported(self):
        self.start()
        self.device.close()
        with contextlib.redirect_stderr(io.StringIO()):
            self.session.set_brightness(10)
            self.assertEqual(self.events.get(timeout=20)[0], 'failed')
            self.session.join(5)

    def test_no_events_after_close(self):
        events = []
        device = FakeDevice(IP, 0x41, [128, 0, 0, 0, 0])
        self.addCleanup(device.close)
        session = dimmer.Session(IP, lambda *args: events.append(args))
        session.close()
        session.start()
        session.join(5)
        self.assertEqual(events, [])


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
