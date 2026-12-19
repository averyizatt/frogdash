"""Gateway firmware over CAN: the dash's sender against the module's real receiver code.

The receiver is the shared header compiled for this computer (tests/firmware_receiver_harness.cpp),
so both ends of the protocol are exercised together, including lost frames and answers,
a module that goes back to its old firmware, and one that never comes back. The stand-in
module answers as firmware from before protocol version 2 unless a test says otherwise, as
every board in the car did until its first update to version 2; while it runs it sends its
own regular messages, which the dash checks for before confirming a new build.
"""
import asyncio
import errno
import hashlib
import json
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from hardware.frogdash import fwupdate
from hardware.frogdash.adapters import send_frame
from hardware.frogdash.fwupdate import Firmware, crc16, data_frames, data_frames_2, load_image
from hardware.frogdash.state import State

ROOT = Path(__file__).resolve().parents[1]
COMPILER = shutil.which('g++') or shutil.which('clang++')
OLD, NEW, NEWER = '0a0b0c0d', '1a2b3c4d', '2b3c4d5e'
_harness = {}


def harness():
    if 'exe' not in _harness:
        folder = Path(tempfile.mkdtemp())
        exe = folder / 'receiver.exe'
        done = subprocess.run([COMPILER, '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'hardware/can_contract/include'),
                               str(ROOT / 'tests/firmware_receiver_harness.cpp'), '-lz', '-o', str(exe)], capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(done.stderr)
        _harness['exe'] = exe
    return _harness['exe']


class Module:
    """The gateway on the bus: the real receiver in a child process, restarted as it would restart."""
    def __init__(self, test, build=OLD, out=None, v1=True, **options):
        self.test, self.out, self.options = test, out, options
        self.v1 = v1                   # Answers as firmware from before protocol version 2
        self.v1_after_restart = v1     # ...and after it restarts into the new build
        self.healthy = True            # Sends its own regular messages while it runs
        self.healthy_after_restart = True
        self.healthy_from = None       # Only from this (test) time on
        self.messages_late_s = 0.0     # After a restart, its messages start this much later
        self.process = None
        self.sent = []                 # Every frame the dash put on the bus
        self.lose_frames = set()       # Indexes into `sent` that never arrive
        self.lose_replies = set()      # Reply counts that never reach the dash
        self.replies = 0
        self.after_restart = NEW       # Build that answers after a restart; None = silent; OLD = went back
        self.restarts = 0
        self.silent = False
        self.boot(build, trial=False)

    def boot(self, build, trial):
        self.stop()
        args = [str(harness()), '--build', build]
        if trial:
            args.append('--trial')
        if self.v1:
            args.append('--v1')
        if self.out:
            args += ['--out', str(self.out)]
        for name, value in self.options.items():
            args += [f'--{name.replace("_", "-")}'] + ([] if value is True else [str(value)])
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def stop(self):
        if self.process:
            self.process.stdin.close()
            self.process.wait(5)
            self.process.stdout.close()
            self.process = None

    def line(self, text):
        self.process.stdin.write(text + '\n')
        self.process.stdin.flush()
        return self.process.stdout.readline().strip()

    async def sender(self, identifier, data):
        self.test.assertEqual((identifier, len(data)), (fwupdate.ID_COMMAND, 8))
        index = len(self.sent)
        self.sent.append(bytes(data))
        if self.silent or index in self.lose_frames:
            return
        answer = self.line('F ' + bytes(data).hex())
        if not answer.startswith('R '):
            return
        _, payload, action = answer.split()
        self.replies += 1
        if self.replies not in self.lose_replies:
            self.test.state.ingest(fwupdate.ID_REPLY, bytes.fromhex(payload))   # As it arrives from the bus.
        if action == 'RESTART':
            self.restarts += 1
            if self.after_restart is None:
                self.silent = True
            else:
                self.v1, self.healthy = self.v1_after_restart, self.healthy_after_restart
                self.healthy_from = self.test.now + self.messages_late_s
                self.boot(self.after_restart, trial=self.after_restart in (NEW, NEWER))

    def tick(self):
        """Its own regular messages on the bus, as a running module sends them all the time."""
        if not self.process or self.silent or not self.healthy or (self.healthy_from or 0) > self.test.now:
            return
        for can_id, _ in fwupdate.HEALTH.get(int(self.options.get('target', 1)), ()):
            self.test.state.ingest(can_id, bytes(8))


PCB_MARK = b'WMPCB-REVD-FROGDASH-IMAGE-1'


@unittest.skipUnless(COMPILER, 'C++ compiler required to run the real receiver')
class FirmwareUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.image = random.Random(7).randbytes(448 * 9 + 201)         # Nine full blocks and a part block
        self.publish(self.image, NEW)
        self.now = 0.0
        self.state = State('socketcan', clock=lambda: self.now)
        self.state.connected = True
        self.manager = Firmware(self.state, self.folder, sleep=self.sleep)
        self.manager.choose('watermeth', 'prototype')  # Existing combined-board fixtures.
        self.state.firmware = self.manager
        self.firmware = self.manager.modules['gateway']
        self.module = Module(self, out=self.folder / 'received.bin')
        self.state.controls.attach(self.module.sender)
        self.addCleanup(lambda: self.module.stop())   # Whichever module the test ended with.
        self.addCleanup(self.temp.cleanup)

    async def sleep(self, seconds):
        self.now += seconds
        self.module.tick()
        await asyncio.sleep(0)

    def publish(self, image, build, name='gateway'):
        (self.folder / f'{name}.bin').write_bytes(image)
        (self.folder / f'{name}.json').write_text(json.dumps(
            {'build': build, 'size': len(image), 'sha256': hashlib.sha256(image).hexdigest(), 'commit': build + '0' * 32}))

    async def install(self, timeout=30, name='gateway'):
        error = self.manager.start(name)
        self.assertIsNone(error)
        module = self.manager.modules[name]
        await asyncio.wait_for(module.task, timeout)
        return module.job

    def use(self, module):
        self.module.stop()
        self.module = module
        self.state.controls.attach(module.sender)

    async def test_the_whole_image_arrives_is_checked_restarted_into_and_confirmed(self):
        await self.firmware.query()
        shown = self.firmware.snapshot()
        self.assertEqual((shown['installed'], shown['available'], shown['new'], shown['can_install']), (OLD, NEW, True, True))
        job = await self.install()
        self.assertEqual((job['state'], job['message'].split(' (sent in')[0], job['progress']), ('done', f'Gateway updated to build {NEW}', 1.0))
        self.assertEqual((self.folder / 'received.bin').read_bytes(), self.image)   # Byte for byte what was published.
        self.assertEqual(self.module.restarts, 1)
        shown = self.firmware.snapshot()
        self.assertEqual((shown['installed'], shown['new'], shown['on_trial'], shown['note']), (NEW, False, False, 'Up to date'))
        self.assertEqual(self.module.line('F ' + fwupdate.command(fwupdate.QUERY, 1).hex()).split()[1][12:14], '00')   # No longer on trial.
        # Data frames carry seven bytes each, two at a time with a pause between.
        self.assertEqual(len(data_frames(self.image[:448])), 64)
        self.assertEqual(crc16(b'123456789'), 0x29B1)

    # ---- Protocol version 2 (November 2026) ----
    def compressible(self, size=30000):
        """Like firmware: compresses to about half."""
        rng = random.Random(9)
        return b''.join(rng.randbytes(40) + bytes([n % 7]) * 40 for n in range(size // 80))[:size]

    def data_sent(self):
        return [frame for frame in self.module.sent if frame[0] < 0x80]   # Data frames; commands have bit 7 set

    def begin_mode(self):
        return next(frame[7] for frame in self.module.sent if frame[:2] == bytes([fwupdate.BEGIN, 1]))

    async def test_version_2_sends_compressed_8_kb_blocks_and_confirms_once_its_messages_are_back(self):
        image = self.compressible()
        self.publish(image, NEW)
        self.use(Module(self, out=self.folder / 'received.bin', v1=False))
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), image)
        self.assertEqual(self.begin_mode(), fwupdate.MODE_LARGE | fwupdate.MODE_COMPRESSED)
        chunks = [image[i:i + fwupdate.CHUNK_BYTES] for i in range(0, len(image), fwupdate.CHUNK_BYTES)]
        wire = [__import__('zlib').compress(chunk, 9) for chunk in chunks]
        self.assertEqual(len(self.data_sent()), sum(len(data_frames_2(w)) for w in wire))   # Every frame once, no more
        self.assertLess(len(self.data_sent()), -(-len(image) // 7) * .7)                     # Far fewer than version 1 would send
        self.assertEqual(sum(frame[:2] == bytes([fwupdate.BLOCK_END, 1]) for frame in self.module.sent), len(chunks))
        self.assertIn('KB on the bus', job['message'])
        self.assertIn('working: its speed and RPM back', job['message'])
        self.assertIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_version_2_sends_only_the_frames_that_went_missing(self):
        image = self.compressible()
        self.publish(image, NEW)
        self.use(Module(self, out=self.folder / 'received.bin', v1=False))
        self.module.lose_frames = {2 + 30, 2 + 31, 2 + 90}   # After QUERY and BEGIN: frames 30, 31 and 90 of block 0
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), image)
        chunks = [image[i:i + fwupdate.CHUNK_BYTES] for i in range(0, len(image), fwupdate.CHUNK_BYTES)]
        once = sum(len(data_frames_2(__import__('zlib').compress(chunk, 9))) for chunk in chunks)
        self.assertEqual(len(self.data_sent()), once + 61)    # Frames 30 to 90 again, not the whole block
        self.assertEqual(self.firmware.missed['had frames sent again'], 1)

    async def test_version_2_without_compression_sends_the_image_as_it_is(self):
        self.use(Module(self, out=self.folder / 'received.bin', v1=False, no_compression=True))
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), self.image)
        self.assertEqual(self.begin_mode(), fwupdate.MODE_LARGE)
        self.assertEqual(len(self.data_sent()), -(-len(self.image) // 6))
        self.assertNotIn('KB on the bus', job['message'])

    async def test_the_first_update_to_version_2_firmware_goes_the_old_way_and_the_next_the_new(self):
        self.module.v1_after_restart = False           # The build it is updated to takes version 2
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual(self.begin_mode(), 0)          # Today's firmware: version 1
        self.assertEqual({len(frame) for frame in self.data_sent()}, {8})
        self.assertIn('its next updates take the faster protocol', job['message'])
        self.assertEqual(self.firmware.version, 2)
        # The next update: version 2, compressed.
        image = self.compressible()
        self.publish(image, NEWER)
        self.module.after_restart = NEWER
        self.module.sent.clear()
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), image)
        self.assertEqual(self.begin_mode(), fwupdate.MODE_LARGE | fwupdate.MODE_COMPRESSED)
        self.assertNotIn('next updates take', job['message'])

    async def test_a_new_build_whose_messages_do_not_come_back_is_not_confirmed(self):
        self.module.healthy_after_restart = False      # It answers as the new build but does nothing else
        job = await self.install()
        self.assertEqual(job['state'], 'failed', job)
        self.assertIn(f'runs build {NEW}, but its speed and RPM did not come back steadily', job['message'])
        self.assertIn('returns to its previous firmware by itself', job['message'])
        self.assertNotIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_messages_that_take_a_few_seconds_to_come_back_are_waited_for(self):
        self.module.messages_late_s = 6.0
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_water_meth_health_does_not_depend_on_the_separate_knock_module(self):
        image = self.compressible()
        self.publish(image, NEW, 'watermeth')
        self.use(Module(self, out=self.folder / 'received.bin', v1=False, target=3))
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'done', job)
        self.assertIn('working: its water/meth state and tuning status back', job['message'])

    async def test_lost_final_ack_still_checks_and_confirms_the_new_build(self):
        async def sender(identifier, data):
            if data[0] == fwupdate.END:
                self.module.lose_replies.add(self.module.replies + 1)
            await self.module.sender(identifier, data)
        self.state.controls.attach(sender)
        original = self.firmware.expect
        async def quick(match, timeout):
            return await original(match, min(timeout, .02))
        self.firmware.expect = quick
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual(self.module.restarts, 1)
        self.assertIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    def short_waits(self):
        """Waits for answers that never come, cut short: the dash's clock here is the test's."""
        original = self.firmware.expect
        async def quick(match, timeout):
            return await original(match, min(timeout, .05))
        self.firmware.expect = quick

    async def test_a_lost_end_command_is_sent_again_while_the_transfer_is_open(self):
        """The gateway never got END: it still reports a transfer open, so END goes again."""
        ends = []
        async def sender(identifier, data):
            if data[0] == fwupdate.END:
                ends.append(data)
                if len(ends) == 1:
                    self.module.lose_frames.add(len(self.module.sent))
            await self.module.sender(identifier, data)
        self.state.controls.attach(sender)
        self.short_waits()
        job = await self.install()
        self.assertEqual((job['state'], len(ends), self.module.restarts), ('done', 2, 1), job)

    async def test_the_gateway_is_the_only_other_node_and_takes_the_bus_down_with_its_restart(self):
        """After the image (90%) the gateway restarts. With nobody else there to acknowledge,
        the bus takes no frames for a while: the dash waits instead of failing."""
        down = []
        async def sender(identifier, data):
            if self.module.restarts and len(down) < 6:
                down.append(data[0])
                raise TimeoutError
            await self.module.sender(identifier, data)
        self.state.controls.attach(sender)
        job = await self.install()
        self.assertEqual((job['state'], len(down)), ('done', 6), job)
        self.assertIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_can0_brought_up_again_while_the_gateway_restarts_or_is_confirmed(self):
        for when in (fwupdate.QUERY, fwupdate.CONFIRM):
            with self.subTest(when=when):
                self.use(Module(self, out=self.folder / 'received.bin'))
                cut = []
                async def sender(identifier, data):
                    if self.module.restarts and data[0] == when and len(cut) < 2:
                        cut.append(1)
                        raise OSError(errno.ENETDOWN, 'Network is down')
                    await self.module.sender(identifier, data)
                self.state.controls.attach(sender)
                job = await self.install()
                self.assertEqual((job['state'], len(cut)), ('done', 2), job)

    async def test_a_gateway_that_never_comes_back_names_the_last_bus_trouble(self):
        async def sender(identifier, data):
            if self.module.restarts:
                raise TimeoutError
            await self.module.sender(identifier, data)
        self.state.controls.attach(sender)
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('did not come back', job['message'])
        self.assertIn('the bus took no frames', job['message'])

    async def test_an_end_that_was_refused_and_never_answered_is_not_called_installed(self):
        """The image was refused and that answer was lost: the old build keeps answering."""
        self.use(Module(self, out=self.folder / 'received.bin', fail_finish=True))
        async def sender(identifier, data):
            if data[0] == fwupdate.END:
                self.module.lose_replies.add(self.module.replies + 1)
            await self.module.sender(identifier, data)
        self.state.controls.attach(sender)
        self.short_waits()
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn(f'still runs build {OLD}: the new one was not started', job['message'])
        self.assertNotIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_fourth_target_installs_sensor_image_and_checks_its_own_messages(self):
        image = self.compressible() + b'ENGINE-SENSORS-DEVKITC1-IMAGE-1'
        self.publish(image, NEW, 'engine_sensors')
        self.use(Module(self, out=self.folder / 'sensors.bin', v1=False, target=4))
        job = await self.install(name='engine_sensors')
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'sensors.bin').read_bytes(), image)
        self.assertIn('oil and fuel pressure status and knock status back', job['message'])
        self.assertEqual(self.manager.modules['watermeth'].job['state'], 'idle')

    async def test_sensor_image_cannot_be_installed_as_combined_water_meth(self):
        self.publish(self.image + b'ENGINE-SENSORS-DEVKITC1-IMAGE-1', NEW, 'watermeth')
        self.assertIn('board mark is wrong', self.manager.start('watermeth'))
        self.publish(self.image, NEW, 'engine_sensors')
        self.assertIn('board mark is wrong', self.manager.start('engine_sensors'))
        self.assertEqual(self.module.sent, [])

    async def test_default_pcb_requires_detection_or_explicit_choice(self):
        self.publish(self.image + PCB_MARK, NEW, 'watermeth-pcb')
        manager = Firmware(self.state, self.folder, sleep=self.sleep)
        self.assertEqual(manager.modules['watermeth'].board, 'pcb')
        self.assertIn('Board not identified', manager.start('watermeth'))
        self.assertEqual(self.module.sent, [])

    async def test_lost_frames_and_lost_answers_only_cost_a_repeat(self):
        self.module.lose_frames = {7, 150, 151, 400}          # Data frames that never arrive
        self.module.lose_replies = {4, 9}                     # Answers that never reach the dash
        original = fwupdate.ModuleFirmware.expect
        async def quick(firmware, match, timeout):            # Do not sit out real 1.5 s waits for the lost answers.
            return await original(firmware, match, min(timeout, .05))
        fwupdate.ModuleFirmware.expect = quick
        try:
            job = await self.install()
        finally:
            fwupdate.ModuleFirmware.expect = original
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), self.image)
        self.assertEqual((self.firmware.burst, self.firmware.gap > .001), (1, True))   # It slowed down after the misses.

    async def test_a_lost_answer_is_asked_for_again_not_paid_for_with_the_whole_block(self):
        self.module.lose_replies = {4, 9}                     # Two block answers never reach the dash
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), self.image)
        blocks = -(-len(self.image) // 448)
        data = [frame for frame in self.module.sent if frame[0] < 0x80]   # Data frames start with their index
        self.assertEqual(len(data), len(data_frames(self.image[:448])) * (blocks - 1) + len(data_frames(self.image[(blocks - 1) * 448:])))
        self.assertEqual(self.firmware.missed, {'resent': 0, 'asked again': 2, 'silent': 0})

    async def test_a_full_send_queue_is_waited_for_and_the_update_finishes(self):
        # The Pi's CAN queue fills while frames are sent faster than the controller puts
        # them on the bus: Linux says ENOBUFS. That must cost a wait, not the update.
        real, calls = self.module.sender, [0]
        async def bus(identifier, data):
            async def once(packet):
                calls[0] += 1
                if calls[0] % 5 == 0:
                    raise OSError(errno.ENOBUFS, 'No buffer space available')
                await real(identifier, data)
            await send_frame(once, bytes(data), self.state)
        self.state.controls.attach(bus)
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), self.image)
        self.assertGreater(self.state.tx_full, 10)

    async def test_send_frame_waits_only_for_a_full_queue(self):
        waits = []
        async def sleep(seconds):
            waits.append(seconds)
        answers = iter([OSError(errno.ENOBUFS, 'full'), OSError(errno.ENOBUFS, 'full'), None])
        async def send(packet):
            answer = next(answers)
            if answer:
                raise answer
        await send_frame(send, b'', self.state, sleep=sleep)
        self.assertEqual(waits, [.001, .002])
        async def down(packet):
            raise OSError(errno.ENETDOWN, 'Network is down')
        with self.assertRaises(OSError):          # Anything else is still an error
            await send_frame(down, b'', self.state, sleep=sleep)

    async def test_the_pace_climbs_back_after_a_miss_and_the_speed_is_reported(self):
        image = random.Random(8).randbytes(448 * 120)
        self.publish(image, NEW)
        self.module.lose_frames = {3}                         # One frame lost in the first block
        paces = []
        original = self.firmware.block
        async def watched(number, chunk):
            await original(number, chunk)
            paces.append(self.firmware.pace)
        self.firmware.block = watched
        job = await self.install()
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'received.bin').read_bytes(), image)
        self.assertEqual(paces[0], fwupdate.START_PACE + 1)   # A step slower after the miss...
        self.assertEqual(paces[-1], 0)                        # ...then back up, and on to the fastest
        self.assertRegex(job['message'], r'updated to build 1a2b3c4d \(sent in .+, [\d.]+ KB/s\)')
        self.assertEqual(fwupdate.pace_text(100 * 1024, 300 * 1024, 10), ' · 10.0 KB/s · about 20 s left')
        self.assertEqual(fwupdate.pace_text(1024, 300 * 1024, 1), '')

    async def test_a_module_that_goes_back_to_its_old_firmware_is_reported(self):
        self.module.after_restart = OLD                       # The new image did not start: the bootloader went back.
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn(f'went back to its previous firmware (build {OLD})', job['message'])
        self.assertNotIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])   # Never confirmed.
        self.assertTrue(self.firmware.snapshot()['can_install'])   # And it can be tried again.

    async def test_a_module_that_never_comes_back_is_not_confirmed(self):
        self.module.after_restart = None
        original = fwupdate.ModuleFirmware.expect
        async def quick(firmware, match, timeout):
            return await original(firmware, match, min(timeout, .01))
        fwupdate.ModuleFirmware.expect = quick
        try:
            job = await self.install()
        finally:
            fwupdate.ModuleFirmware.expect = original
        self.assertEqual(job['state'], 'failed')
        self.assertIn('returns to its previous firmware by itself', job['message'])
        self.assertNotIn(bytes([fwupdate.CONFIRM, 1]), [frame[:2] for frame in self.module.sent])

    async def test_refusals_leave_the_running_firmware_alone(self):
        # Too big for the module's slot.
        self.use(Module(self, capacity=1000))
        job = await self.install()
        self.assertEqual((job['state'], job['message']), ('failed', 'The gateway has no room for it'))
        self.assertEqual(self.module.restarts, 0)
        # The image fails the module's own check at the end.
        self.use(Module(self, fail_finish=True))
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('found the image damaged: its old firmware is still running', job['message'])
        self.assertEqual(self.module.restarts, 0)

    async def test_nothing_is_sent_when_it_should_not_be(self):
        self.state.connected = False
        self.assertEqual(self.manager.start('gateway'), 'CAN is disconnected')
        self.state.connected = True
        (self.folder / 'gateway.bin').write_bytes(self.image + b'x')              # Damaged download.
        self.assertIn('damaged', self.manager.start('gateway'))
        self.assertIsNone(load_image(self.folder, 'gateway')[0])
        self.publish(self.image, NEW)
        # Moving: refused, and nothing reaches the bus.
        self.state.samples['vehicle.speed_kph', 0x203] = dict(value=40, quality='live', seen=self.now, source_id=0x203, timestamp_ms=0)
        self.assertIn('Stop the car first', self.manager.start('gateway'))
        self.assertEqual(self.module.sent, [])
        # An old firmware without the receiver never answers: said plainly, nothing started.
        del self.state.samples['vehicle.speed_kph', 0x203]
        self.module.silent = True
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('flash it once by USB', job['message'])
        self.assertEqual({frame[0] for frame in self.module.sent}, {fwupdate.QUERY, fwupdate.ABORT})
        self.assertIn('not answering', self.firmware.snapshot()['note'])

    async def test_driving_off_mid_transfer_stops_it_and_the_module_carries_on(self):
        original = self.firmware.block
        async def block(number, chunk):
            await original(number, chunk)
            if number == 2:                                   # The car starts rolling after the third block.
                self.state.samples['vehicle.speed_kph', 0x203] = dict(value=30, quality='live', seen=self.now, source_id=0x203, timestamp_ms=0)
        self.firmware.block = block
        job = await self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('started moving', job['message'])
        self.assertEqual(self.module.sent[-1][:2], bytes([fwupdate.ABORT, 1]))
        self.assertEqual(self.module.restarts, 0)
        self.assertEqual(self.module.line('F ' + fwupdate.command(fwupdate.QUERY, 1).hex()).split()[1][12:14], '00')   # Not updating any more.

    async def test_the_taillight_controller_takes_the_same_road_under_its_own_number(self):
        lamps = random.Random(9).randbytes(448 * 3 + 5)
        self.publish(lamps, NEW, 'taillights')
        self.use(Module(self, out=self.folder / 'lamps.bin', target=2))
        await self.manager.modules['taillights'].query()
        await self.firmware.query()                                # The gateway is not on this bench: no answer.
        shown = self.manager.snapshot()
        self.assertEqual((shown['taillights']['installed'], shown['taillights']['new'], shown['gateway']['installed']), (OLD, True, None))
        job = await self.install(name='taillights')
        self.assertEqual((job['state'], job['message'].split(' (sent in')[0]), ('done', f'Taillight controller updated to build {NEW}'))
        self.assertEqual((self.folder / 'lamps.bin').read_bytes(), lamps)
        self.assertEqual({frame[1] for frame in self.module.sent if frame[0] & 0x80}, {1, 2})   # Each command names its module...
        self.assertEqual(self.firmware.job['state'], 'idle')                                  # ...and the gateway's state is untouched.

    async def test_the_esp32_water_meth_controller_is_the_third_module(self):
        image = random.Random(11).randbytes(448 * 2 + 77)
        self.publish(image, NEW, 'watermeth')
        # Nothing answers (the ESP32 board off the bus): nothing to install, and
        # nothing is sent to it but questions.
        await self.manager.modules['watermeth'].query()
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['installed'], shown['new'], shown['can_install']), (None, False, False))
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'failed')
        self.assertIn("The water/meth controller: not answering. Check the ESP32 board's power and CAN wiring", job['message'])
        # It was only asked who is there (and told to forget any transfer): no image was offered.
        self.assertEqual({frame[0] for frame in self.module.sent if frame[1] == 3}, {fwupdate.QUERY, fwupdate.ABORT})
        # The ESP32 board answers under number 3 and takes the image like the others.
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        await self.manager.modules['watermeth'].query()
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['installed'], shown['new'], shown['can_install']), (OLD, True, True))
        job = await self.install(name='watermeth')
        self.assertEqual((job['state'], job['message'].split(' (sent in')[0]), ('done', f'Water/meth controller updated to build {NEW}'))
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), image)
        # Boost is near: it will not start, and the dash passes on what to do.
        self.use(Module(self, target=3, busy_begin=True))
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('Engine off', job['message'])
        self.assertEqual(self.module.restarts, 0)

    async def test_a_module_whose_real_work_is_needed_refuses_or_stops_and_keeps_its_firmware(self):
        self.publish(self.image, NEW, 'taillights')
        # A light is on: it will not start.
        self.use(Module(self, target=2, busy_begin=True))
        job = await self.install(name='taillights')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('is in use and did not start the update. Lights off and foot off the brake', job['message'])
        self.assertEqual(self.module.restarts, 0)
        # A light comes on after three blocks: it drops the transfer itself, and the dash says why.
        self.use(Module(self, target=2, busy_after=3))
        job = await self.install(name='taillights')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('stopped the update because it was needed; its old firmware is still running', job['message'])
        self.assertEqual(self.module.restarts, 0)
        self.assertEqual(self.module.line('F ' + fwupdate.command(fwupdate.QUERY, 2).hex()).split()[1][12:14], '00')   # Not updating.

    async def test_a_module_being_updated_is_quiet_on_purpose(self):
        self.assertEqual(self.manager.quiet(), set())
        self.manager.modules['taillights'].job = {'state': 'running', 'message': '', 'progress': 0.0}
        self.assertEqual(self.manager.quiet(), {'taillights'})
        self.assertEqual(self.state.snapshot()['updating'], ['taillights'])
        # Its frames stopping and coming back is not written as a silence.
        self.state.connected = True
        self.state.ingest(0x100, bytes([1, 1, 0, 0, 100, 40, 0]))
        self.now += 20
        self.state.ingest(0x100, bytes([1, 1, 0, 0, 100, 40, 0]))
        self.assertEqual(list(self.state.gaps), [])
        self.manager.modules['taillights'].job = {'state': 'done', 'message': '', 'progress': 1.0}
        self.now += 20
        self.state.ingest(0x100, bytes([1, 1, 0, 0, 100, 40, 0]))
        self.assertEqual([g['module'] for g in self.state.gaps], ['taillights'])

    async def test_only_one_module_is_updated_at_a_time(self):
        self.publish(self.image, NEW, 'taillights')
        self.assertIsNone(self.manager.start('gateway'))
        self.assertEqual(self.manager.start('taillights'), 'An update is already running')
        self.assertFalse(self.manager.snapshot()['taillights']['can_install'])
        self.assertEqual(self.manager.start('pump'), 'Unknown module')
        self.assertEqual(self.manager.start(None), 'Unknown module')
        await asyncio.wait_for(self.firmware.task, 30)
        self.assertEqual(self.firmware.job['state'], 'done')

    async def restart(self, name='gateway', timeout=30):
        self.assertIsNone(self.manager.restart(name))
        module = self.manager.modules[name]
        await asyncio.wait_for(module.task, timeout)
        return module.job

    async def test_a_module_restarts_when_asked_and_answers_again(self):
        self.state.ingest(fwupdate.ID_REPLY, bytes.fromhex('0101' + OLD + '0000'))
        self.assertTrue(self.manager.snapshot()['gateway']['can_restart'])
        self.module.after_restart = OLD
        job = await self.restart()
        self.assertEqual((job['state'], job['kind']), ('done', 'restart'))
        self.assertIn('restarted and answering again', job['message'])
        self.assertEqual(self.module.restarts, 1)
        self.assertEqual(self.firmware.installed, OLD)
        # Never while another module is being worked on.
        self.firmware.job = {'state': 'running', 'message': '', 'progress': 0.0}
        self.assertEqual(self.manager.restart('taillights'), 'A module is being updated or restarted')
        self.firmware.job = {'state': 'idle', 'message': '', 'progress': 0.0}
        self.assertEqual(self.manager.restart('pump'), 'Unknown module')

    async def test_a_restart_is_refused_while_the_module_is_in_use_or_too_old(self):
        self.use(Module(self, target=2, busy_begin=True))
        job = await self.restart('taillights')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('is in use and did not restart', job['message'])
        self.assertEqual(self.module.restarts, 0)
        # Firmware from before restarts over CAN does not answer the request.
        silent = self.manager.modules['taillights']
        async def nothing(identifier, data):
            pass
        self.state.controls.attach(nothing)
        job = await self.restart('taillights')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('Install the current one first', job['message'])
        self.assertIs(silent, self.manager.modules['taillights'])

    async def test_a_board_on_the_bus_that_does_not_answer_firmware_commands_is_shown_as_such(self):
        """The ESP32 board is heard (0x300) but its firmware has no CAN updater: a USB flash, not a missing board."""
        sent = []
        async def bus(identifier, data):
            sent.append((identifier, bytes(data)))
        self.state.controls.attach(bus)
        self.state.controls.ready_at = 0
        self.publish(self.image, NEW, name='watermeth')
        shown = self.manager.snapshot_shown()['watermeth']
        self.assertEqual(shown['short'], 'not answering')                   # Not heard at all yet
        self.state.ingest(0x300, bytes([0, 0, 80, 0, 0, 40, 40, 0]))       # Its state frame: on the bus
        shown = self.manager.snapshot_shown()['watermeth']
        self.assertEqual((shown['can_restart'], shown['can_install']), (False, False))
        self.assertEqual(shown['short'], 'ESP32 board not answering firmware commands')
        self.assertIn('Flash WaterMethPrototypeV2 to it once by USB', shown['note'])
        # A restart is asked of its firmware updater, never 0x301's.
        self.assertIsNone(self.manager.restart('watermeth'))
        meth = self.manager.modules['watermeth']
        await asyncio.wait_for(meth.task, 5)
        self.assertEqual(meth.job['state'], 'failed', meth.job)
        self.assertEqual({identifier for identifier, _ in sent}, {fwupdate.ID_COMMAND})
        self.assertEqual(sent[0][1][:2], bytes([fwupdate.RESTART, 3]))
        meth.job = {'state': 'idle', 'message': '', 'progress': 0.0}
        # It answers (flashed once by USB): its build, and the published one ready to install over CAN.
        self.state.ingest(fwupdate.ID_REPLY, bytes([fwupdate.INFO, 3]) + bytes.fromhex(OLD) + bytes([0, 1]))
        shown = self.manager.snapshot_shown()['watermeth']
        self.assertEqual((shown['installed'], shown['new'], shown['can_install'], shown['can_restart']), (OLD, True, True, True))
        self.assertEqual(shown['short'], f'build {OLD}, {NEW} ready to install')

    async def test_the_dash_asks_which_build_is_running_and_routes_serve_it(self):
        from aiohttp.test_utils import TestClient, TestServer
        from hardware.frogdash.server import create_app
        self.state.ingest(fwupdate.ID_REPLY, bytes.fromhex('01 01 0a0b0c0d 01 01'.replace(' ', '')))
        self.assertEqual(self.state.snapshot()['firmware']['gateway']['installed'], OLD)
        self.assertTrue(self.state.snapshot()['firmware']['gateway']['on_trial'])
        self.state.ingest(fwupdate.ID_REPLY, bytes.fromhex('0102' + '00' * 6))              # The taillights' answer: not the gateway's.
        self.assertEqual((self.firmware.installed, self.manager.modules['taillights'].installed), (OLD, '00000000'))
        async with TestClient(TestServer(create_app(self.state))) as client:
            shown = await (await client.get('/firmware')).json()
            self.assertEqual((shown['gateway']['installed'], shown['gateway']['available']), (OLD, NEW))
            self.assertEqual(set(shown), {'gateway', 'taillights', 'watermeth', 'engine_sensors'})
            # No water/meth controller heard at all: not answering.
            meth = shown['watermeth']
            self.assertEqual((meth['installed'], meth['new'], meth['can_install']), (None, False, False))
            self.assertEqual(meth['short'], 'not answering')
            self.assertIn("Check the ESP32 board's power and CAN wiring", meth['note'])
            self.assertEqual(shown['taillights']['short'] == 'not answering', False)   # It answered above.
            self.assertEqual((await client.post('/firmware', json={'module': 'pump', 'action': 'install'})).status, 400)
            self.assertEqual((await client.post('/firmware', json={'module': 'gateway', 'action': 'erase'})).status, 400)
            self.assertEqual((await client.post('/firmware', json={'module': 'pump', 'action': 'restart'})).status, 400)
            response = await client.post('/firmware', json={'module': 'gateway', 'action': 'install'})
            self.assertEqual(response.status, 200)
            await asyncio.wait_for(self.firmware.task, 30)
            shown = await (await client.get('/firmware')).json()
            self.assertEqual(shown['gateway']['job']['state'], 'done')


    # ---- The water/meth controller's two boards: the DevKitC-1 prototype and the rev D PCB ----
    # The PCB's Frogdash image carries its board mark; the dash refuses a PCB file without it.
    async def test_the_water_meth_board_setting_picks_the_image_and_is_kept(self):
        prototype, pcb = random.Random(21).randbytes(448 * 2 + 9), random.Random(22).randbytes(448 * 3 + 1) + PCB_MARK
        self.publish(prototype, NEW, 'watermeth')
        self.publish(pcb, NEWER, 'watermeth-pcb')
        meth = self.manager.modules['watermeth']
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['board'], shown['available'], [b['key'] for b in shown['boards']]), ('prototype', NEW, ['pcb', 'prototype']))
        self.assertNotIn('board', self.manager.snapshot()['gateway'])                  # One board only: no setting.
        self.assertEqual(self.manager.choose('gateway', 'pcb'), 'Unknown module')
        self.assertEqual(self.manager.choose('watermeth', 'other'), 'Unknown board')
        self.assertIsNone(self.manager.choose('watermeth', 'pcb'))
        self.assertEqual((meth.board, self.manager.snapshot()['watermeth']['available']), ('pcb', NEWER))
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        self.module.after_restart = NEWER
        await meth.query()
        job = await self.install(name='watermeth')
        self.assertEqual((job['state'], job['message'].split(' (sent in')[0]), ('done', f'Water/meth controller updated to build {NEWER}'))
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), pcb)                   # The PCB's image, not the prototype's.
        # Kept across a restart of the dash when it has a file for it; the default otherwise.
        kept = self.folder / 'firmware-boards.json'
        first = Firmware(self.state, self.folder, sleep=self.sleep, boards=kept)
        self.assertIsNone(first.choose('watermeth', 'pcb'))
        self.assertEqual(json.loads(kept.read_text()), {'watermeth': 'pcb'})
        self.assertEqual(Firmware(self.state, self.folder, sleep=self.sleep, boards=kept).modules['watermeth'].board, 'pcb')
        kept.write_text('not json')
        self.assertEqual(Firmware(self.state, self.folder, sleep=self.sleep, boards=kept).modules['watermeth'].board, 'pcb')

    async def test_a_refused_prototype_image_offers_the_pcb_image(self):
        prototype, pcb = random.Random(23).randbytes(448 * 2 + 9), random.Random(24).randbytes(448 * 2 + 50) + PCB_MARK
        self.publish(prototype, NEW, 'watermeth')
        self.publish(pcb, NEW, 'watermeth-pcb')        # Both from the same commit: the same build.
        meth = self.manager.modules['watermeth']
        # The PCB: every block arrives, then the whole image is refused (no board mark in it).
        self.use(Module(self, out=self.folder / 'meth.bin', target=3, fail_finish=True))
        await meth.query()
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'failed')
        self.assertIn('refused the combined prototype (devkitc-1) image', job['message'])
        self.assertIn('probably the PCB (rev D): switch to its image', job['message'])
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['board'], shown['suggest_board'], shown['suggest_label']), ('prototype', 'pcb', 'PCB (rev D)'))
        self.assertNotIn(bytes([fwupdate.CONFIRM, 3]), [frame[:2] for frame in self.module.sent])
        # Taking the offer: the board is set, the failure cleared, and Install sends the PCB's image.
        self.assertIsNone(self.manager.choose('watermeth', 'pcb'))
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['board'], shown['suggest_board'], shown['job']['state']), ('pcb', None, 'idle'))
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        await meth.query()
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'done')
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), pcb)

    async def test_a_refused_pcb_image_offers_nothing_and_other_modules_never_do(self):
        self.publish(random.Random(25).randbytes(900) + PCB_MARK, NEW, 'watermeth-pcb')
        self.manager.choose('watermeth', 'pcb')
        self.use(Module(self, out=self.folder / 'meth.bin', target=3, fail_finish=True))
        await self.manager.modules['watermeth'].query()
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'failed')
        self.assertIsNone(self.manager.snapshot()['watermeth']['suggest_board'])
        self.assertIn('found the image damaged', job['message'])

    async def test_the_board_heard_on_the_bus_picks_the_image(self):
        prototype, pcb = random.Random(26).randbytes(900), random.Random(27).randbytes(900) + PCB_MARK
        self.publish(prototype, NEW, 'watermeth')
        self.publish(pcb, NEW, 'watermeth-pcb')
        meth = self.manager.modules['watermeth']
        # The prototype's knock frame (0x30B): set to the prototype, even after PCB was chosen.
        self.manager.choose('watermeth', 'pcb')
        self.state.ingest(0x30B, bytes(8))
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['board'], shown['board_detected']), ('prototype', 'prototype'))
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        await meth.query()
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'done')
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), prototype)       # Never the PCB's image
        # The PCB's status (0x311, extension 11) and no knock frame: set to the PCB.
        self.state.samples = {key: value for key, value in self.state.samples.items() if key[1] != 0x30B}
        self.state.ingest(0x311, bytes([0, 200, 0, 138, 0, 0xFF, 0, 0]))
        shown = self.manager.snapshot()['watermeth']
        self.assertEqual((shown['board'], shown['board_detected'], shown['available']), ('pcb', 'pcb', NEW))
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        await meth.query()
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'done')
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), pcb)

    async def test_an_image_with_the_wrong_board_mark_is_never_sent(self):
        # The PCB's stand-alone image under the Frogdash name, or a prototype file with a PCB mark.
        self.publish(random.Random(28).randbytes(900) + b'WMPCB-REVD-STANDALONE-IMAGE-1', NEW, 'watermeth-pcb')
        self.publish(random.Random(29).randbytes(900) + PCB_MARK, NEW, 'watermeth')
        self.use(Module(self, out=self.folder / 'meth.bin', target=3))
        await self.manager.modules['watermeth'].query()
        for board in ('pcb', 'prototype'):
            self.assertIsNone(self.manager.choose('watermeth', board))
            self.assertIn('board mark is wrong', self.manager.start('watermeth'))
        self.assertFalse((self.folder / 'meth.bin').exists())
        self.assertIsNone(self.manager.snapshot()['watermeth']['available'])


    # ---- The PCB beside the engine sensor module, and beside a prototype that was not reflashed ----
    def hear_pcb(self):
        self.state.ingest(0x300, bytes([0, 0, 100, 0, 0, 40, 40, 2]))
        self.state.ingest(0x307, bytes(8))                              # Its "no knock here" report
        self.state.ingest(0x311, bytes.fromhex('09BE008200FF4000'))     # As captured in the car, 2026-12-18

    def hear_sensors(self, knock):
        self.state.ingest(0x313, bytes.fromhex('01C2025803070000'))
        self.state.ingest(0x314, bytes([0x13 if knock else 0, 20, 9, 30, 0, 0, 0, 0]))
        if knock:                                                       # What a build with knock adds
            for can_id, data in ((0x318, bytes(8)), (0x319, bytes(8)), (0x31A, bytes(8)), (0x31B, bytes([1] + [0] * 7))):
                self.state.ingest(can_id, data)

    async def test_the_engine_sensor_module_never_makes_the_dash_pick_the_prototype_image(self):
        self.publish(random.Random(31).randbytes(900), NEW, 'watermeth')
        pcb = random.Random(32).randbytes(900) + PCB_MARK
        self.publish(pcb, NEW, 'watermeth-pcb')
        meth = self.manager.modules['watermeth']
        for knock in (False, True):
            for pcb_heard in (False, True):                            # Also while the PCB is off or still starting
                with self.subTest(knock=knock, pcb_heard=pcb_heard):
                    self.state.samples.clear(); self.state.frames.clear()
                    meth.board, meth.board_explicit = 'pcb', False
                    for _ in range(40):
                        self.now += .1
                        self.hear_sensors(knock)
                        if pcb_heard:
                            self.hear_pcb()
                        shown = self.manager.snapshot()['watermeth']
                        self.assertEqual((shown['board'], shown['two_boards']), ('pcb', False))
                        self.assertEqual((shown['board_detected'], shown['board_known']), ('pcb', True) if pcb_heard else (None, False))
        self.use(Module(self, out=self.folder / 'meth.bin', target=3, v1=False))
        job = await self.install(name='watermeth')
        self.assertEqual(job['state'], 'done', job)
        self.assertEqual((self.folder / 'meth.bin').read_bytes(), pcb)
        self.assertIn('water/meth state and tuning status back', job['message'])   # Confirmed without any knock frame

    async def test_two_boards_on_the_water_meth_target_are_noticed_and_nothing_is_sent(self):
        self.publish(random.Random(33).randbytes(900) + PCB_MARK, NEW, 'watermeth-pcb')
        meth = self.manager.modules['watermeth']
        async def sender(identifier, data):
            pass
        self.state.controls.attach(sender)
        def two_answers():
            for build in ('392680fb', '73a10615'):
                self.state.ingest(0x681, bytes([fwupdate.INFO, 3]) + bytes.fromhex(build) + bytes([4, 2]))
        async def asked():
            await meth.query()
            two_answers()
        async def both_boards_frames():
            self.hear_pcb(); self.state.ingest(0x30B, bytes(8))
        async def twice_the_state_frames():                            # A prototype without knock sends nothing of its own
            for _ in range(200):
                self.now += .03
                self.hear_pcb()
                self.manager.snapshot()
        for sign in (asked, both_boards_frames, twice_the_state_frames):
            with self.subTest(sign=sign.__name__):
                self.state.samples.clear(); self.state.frames.clear()
                self.now += 100
                self.hear_pcb()
                self.assertFalse(self.manager.snapshot()['watermeth']['two_boards'])
                await sign()
                shown = self.manager.snapshot()['watermeth']
                self.assertEqual((shown['two_boards'], shown['can_install'], shown['note']), (True, False, fwupdate.TWO_BOARDS))
                self.assertEqual(self.manager.start('watermeth'), fwupdate.TWO_BOARDS)
                self.assertFalse(self.manager.snapshot()['gateway'].get('two_boards', False))
        # One board again (the other reflashed or unplugged): free after a while.
        self.state.frames.clear(); self.state.samples.clear()
        for _ in range(60 * 20):
            self.now += .05
            self.hear_pcb()
            self.manager.snapshot()
        self.assertFalse(self.manager.snapshot()['watermeth']['two_boards'])

    async def test_a_board_only_heard_is_not_taken_for_chosen_after_a_restart_of_the_dash(self):
        self.publish(random.Random(34).randbytes(900) + PCB_MARK, NEW, 'watermeth-pcb')
        kept = self.folder / 'firmware-boards.json'
        manager = Firmware(self.state, self.folder, sleep=self.sleep, boards=kept)
        manager.modules['watermeth'].board = 'prototype'
        self.hear_pcb()
        self.assertEqual(manager.snapshot()['watermeth']['board'], 'pcb')
        self.now += 60                                                 # Another board now, and silent about itself
        again = Firmware(self.state, self.folder, sleep=self.sleep, boards=kept)
        self.assertEqual(again.snapshot()['watermeth']['board_known'], False)
        self.assertIn('Board not identified', again.start('watermeth'))
        self.assertIsNone(again.choose('watermeth', 'pcb'))
        self.assertTrue(Firmware(self.state, self.folder, sleep=self.sleep, boards=kept).snapshot()['watermeth']['board_known'])

    async def test_four_modules_on_one_bus_and_each_takes_only_its_own_image(self):
        marks = {'gateway': b'[gateway] firmware update', 'taillights': b'', 'watermeth-pcb': PCB_MARK, 'engine_sensors': fwupdate.SENSORS_MARK + b'-1'}
        files = {'gateway': 'gateway', 'taillights': 'taillights', 'watermeth': 'watermeth-pcb', 'engine_sensors': 'engine_sensors'}
        images = {file: random.Random(40 + n).randbytes(9000 + n) + mark for n, (file, mark) in enumerate(marks.items())}
        for file, image in images.items():
            self.publish(image, NEW, file)
        bus = {name: Module(self, out=self.folder / f'{name}.out', target=target, v1=False)
               for name, target in (('gateway', 1), ('taillights', 2), ('watermeth', 3), ('engine_sensors', 4))}
        self.addCleanup(lambda: [module.stop() for module in bus.values()])
        async def sender(identifier, data):
            for module in bus.values():          # Every frame reaches every module
                await module.sender(identifier, data)
        self.module.stop()
        self.module = type('Bus', (), {'tick': lambda _: [module.tick() for module in bus.values()], 'stop': lambda _: None})()
        self.state.controls.attach(sender)
        self.manager.choose('watermeth', 'pcb')
        for number, (name, file) in enumerate(files.items(), 1):
            job = await self.install(name=name)
            self.assertEqual(job['state'], 'done', job)
            self.assertEqual((self.folder / f'{name}.out').read_bytes(), images[file])
            self.assertEqual([module.restarts for module in bus.values()], [1] * number + [0] * (4 - number))
        # And another module's file under the wrong name is never sent.
        for name, file in files.items():
            for other, image in images.items():
                if other == file or not marks[other]:
                    continue
                self.publish(image, NEWER, file)
                self.assertIn('board mark is wrong', self.manager.start(name), (name, other))
        prototype = random.Random(50).randbytes(900) + b'BOOT: ESP32-S3 ' + fwupdate.PROTOTYPE_TEXT   # It has no mark of its own
        for name in ('gateway', 'taillights', 'engine_sensors'):
            self.publish(prototype, NEWER, name)
            self.assertIn('board mark is wrong', self.manager.start(name), name)
        self.publish(images['gateway'], NEWER, 'gateway')
        manifest = json.loads((self.folder / 'gateway.json').read_text())
        (self.folder / 'gateway.json').write_text(json.dumps({**manifest, 'target': 4}))
        self.assertIn('board mark is wrong', self.manager.start('gateway'))


if __name__ == '__main__':
    unittest.main()
