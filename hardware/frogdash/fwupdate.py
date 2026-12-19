"""New firmware for the car's modules, sent over the CAN bus (can_contract/firmware_update.h).

A module that reports protocol version 2 gets the image in blocks of 8 KB, each compressed
on its own when the module can unpack, and only the frames it missed are sent again. One
that reports version 1 (firmware from before November 2026) gets blocks of 64 frames, as
before, so the first update to new firmware goes the old way. The dash waits for the
module to accept each block. The module checks the whole image before restarting into it.
The dash then waits until the module answers as the new build and its own messages are
back on the bus and stay fresh, and only then confirms it: otherwise the module goes back
to the firmware it had, by itself.

The image and its manifest are downloaded by the Pi setup during Update now
(tools/frogdash_setup.sh) into <data>/firmware/. Nothing is sent while the car is moving.

Adding a module: give it the next target number in firmware_update.h and use the
header's Receiver in its firmware; add a row to MODULES below and a line to the Pi
setup's download list. The screens, the phone page and System check follow the table.
"""
import asyncio
import hashlib
import json
import zlib

from .parking import rolling

ID_COMMAND, ID_REPLY = 0x680, 0x681
QUERY, BEGIN, BLOCK_END, END, ABORT, CONFIRM, RESTART = 0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86
INFO, ACK = 1, 2
OK, RESEND, BUSY, MISSING = 0, 1, 7, 8
STATUS = {0: 'accepted', 1: 'asked for the block again', 2: 'was not expecting it', 3: 'has no room for it',
          4: 'could not write its flash', 5: 'found the image damaged', 6: 'is running a different build',
          7: 'is in use and will not update now', 8: 'missed frames'}
ON_TRIAL, UPDATING, COMPRESSION = 1, 2, 4
BLOCK_BYTES, FRAMES_PER_BLOCK = 448, 64
# Version 2: 8 KB of the image a block, six bytes a frame (two name the frame), each block
# its own zlib stream when the module can unpack (MODE_COMPRESSED).
MODE_LARGE, MODE_COMPRESSED = 1, 2
CHUNK_BYTES, PER_FRAME_2 = 8192, 6
# After an update: the module's own messages that must come back from the new build, and
# stay no older than HEALTH_FRESH_S for HEALTH_STEADY_S, before it is confirmed. Not
# within HEALTH_WAIT_S: not confirmed, and the module goes back to its previous firmware.
HEALTH = {1: ((0x500, 'speed and RPM'),),
          2: ((0x100, 'light state'),),
          3: ((0x300, 'water/meth state'), (0x30F, 'tuning status')),
          4: ((0x313, 'oil and fuel pressure status'), (0x314, 'knock status'))}
HEALTH_STEADY_S, HEALTH_WAIT_S, HEALTH_FRESH_S = 3.0, 20.0, 1.5
TARGET_GATEWAY = 1
# name (file and API name), label (in sentences), title (on buttons), target, what to tell the driver first,
# and optionally what silence means for this module when that is not simply "old firmware".
MODULES = (
    ('gateway', 'Gateway', 'Gateway firmware', 1,
     'Speed, fuel, wheel buttons and interior lights pause for about a minute.'),
    ('taillights', 'Taillight controller', 'Taillight firmware', 2,
     'Lights off and foot off the brake: the taillights stay dark for a few minutes, and any light switched on stops the update.'),
    ('watermeth', 'Water/meth controller', 'Water/meth firmware', 3,
     'Engine off: injection is off for about a minute, and the controller stops the update if boost comes up.',
     ('not answering', "Not answering. Check the ESP32 board's power and CAN wiring")),
    ('engine_sensors', 'Engine sensor module', 'Engine sensors firmware', 4,
     'Engine off: oil pressure, fuel pressure and knock readings pause during the update.',
     ('not answering', 'Check the engine sensor board power and CAN wiring. The prototype needs EngineSensorsPrototype flashed once by USB')),
)
# The water/meth board heard on the bus (its state frames arrive) but not answering firmware
# commands: firmware without the CAN updater, which only a USB flash can replace.
METH_ON_BUS_SILENT = ('ESP32 board not answering firmware commands',
                      'The ESP32 board is on the bus but does not answer firmware commands, so it cannot be updated from here. '
                      'Flash WaterMethPrototypeV2 to it once by USB')
# Modules that come as more than one board, each with its own image: (key, label, file on
# the Pi). The PCB is the default; the original combined prototype is still selectable.
# The water/meth controller is the DevKitC-1 prototype
# (watermeth-latest) or the rev D PCB (WaterMethPCBFrogDash.bin in watermeth-pcb-latest,
# kept on the Pi as watermeth-pcb). The PCB refuses the prototype's image (its END answers
# CHECK_FAILED: the board mark is missing); the prototype would take the PCB's image and
# drive the wrong pins, so the dash will not send it to a board that sends the prototype's
# knock frame (0x30B: no knock input on the PCB).
BOARDS = {'watermeth': (('pcb', 'PCB (rev D)', 'watermeth-pcb'),
                        ('prototype', 'Combined prototype (DevKitC-1)', 'watermeth'))}
CHECK_FAILED = 5
# What each image must and must not carry, checked before a byte is sent: (required, refused ones).
# The PCB's Frogdash build carries its board mark (DIYWaterMethInjection include/pcb_board.h)
# and never the stand-alone build's; the prototype's image carries no PCB mark at all. The
# boards check too, but a wrong file is better caught here than after a transfer.
PCB_MARK, SENSORS_MARK, GATEWAY_TEXT = b'WMPCB-REVD', b'ENGINE-SENSORS-DEVKITC1-IMAGE', b'[gateway] firmware'
PROTOTYPE_TEXT = b'water/meth and knock firmware'   # Its boot line: that image has no mark
TAILLIGHT_TEXT = b'[update] firmware transfer started'   # Nor has the taillights'
IMAGE_MARKS = {'gateway': (None, (PCB_MARK, SENSORS_MARK, PROTOTYPE_TEXT, TAILLIGHT_TEXT)),
               'taillights': (None, (PCB_MARK, SENSORS_MARK, GATEWAY_TEXT, PROTOTYPE_TEXT)),
               'watermeth-pcb': (b'WMPCB-REVD-FROGDASH-IMAGE', (b'WMPCB-REVD-STANDALONE-IMAGE', SENSORS_MARK, GATEWAY_TEXT, TAILLIGHT_TEXT)),
               'watermeth': (None, (PCB_MARK, SENSORS_MARK, GATEWAY_TEXT, TAILLIGHT_TEXT)),
               'engine_sensors': (SENSORS_MARK, (PCB_MARK, GATEWAY_TEXT, TAILLIGHT_TEXT))}
# The target each file is for. A manifest that names one (the engine sensors' does) must agree.
IMAGE_TARGETS = {'gateway': 1, 'taillights': 2, 'watermeth': 3, 'watermeth-pcb': 3, 'engine_sensors': 4}
PCB_ON_PROTOTYPE = ('This controller sends the knock frame only the prototype board sends: '
                    'the PCB image would drive the wrong pins on it. Set the board to Prototype')
# The PCB and the combined prototype both answer as target 3. An update would go into both, and
# the prototype would take the PCB's image. Seen in the car on 2026-12-18: two different 0x300
# and 0x303 in turn. Told from two answers to one question, both boards' own frames, or the
# state frame (0x300, every 50 ms or slower from one board) arriving faster than one sends it.
TWO_BOARDS = ('Two boards answer as the water/meth controller (the PCB and the old prototype), and both would take the '
              'same image. Flash EngineSensorsPrototype to the prototype once by USB, or unplug one of them')
TWO_ANSWERS_S, STATE_WINDOW_S, STATE_MOST_HZ, TWO_BOARDS_KEPT_S = .5, 2.0, 26, 50.0
MAX_IMAGE = 0x330000
QUERY_EVERY_S = 20
BLOCK_TRIES = 8
# How fast a block goes out: (frames back to back, pause after them). Each module reads the
# bus through an MCP2515 with two receive buffers, so too many in a row can be lost. The
# pace drops a step when the module misses frames and climbs back after clean blocks; a
# pace that failed is tried again only after twice as many clean blocks. (It used to drop
# for good: one missed frame left the rest of the update, and every later one until the
# dash restarted, at one frame per 8 ms, about ten times slower.)
PACES = ((4, .001), (2, .001), (1, .001), (1, .002), (1, .004), (1, .008))
START_PACE, CLEAN_TO_SPEED_UP = 1, 16
# At most this many clean blocks before trying a faster pace again. It was 256: after a few
# misses the taillight update (2,300 blocks) sat at the slowest pace, 0.6 KB/s and 30 minutes
# for 1 MB (November 2026). A pace that is too fast costs one block now and then; one that is
# too slow costs every block.
MOST_CLEAN_TO_SPEED_UP = 32
# A block end with no answer: asked again (one frame) after this long, before all 64 frames
# go out again. The module answers a block it already has with OK, so a lost answer costs a
# frame, not a block; a module still writing its flash gets the longer second wait.
FIRST_ANSWER_S, SECOND_ANSWER_S = .4, 1.5
# The end of the image: the module checks all of it before it answers, then restarts 0.3 s
# later, so its one answer can be lost for good (the gateway's CAN controller sends a frame
# once and never repeats it). No answer after END_ANSWER_S: ask what it is doing instead.
# Below the module's 5 s limit for a quiet transfer, so a lost END can still be sent again.
END_ANSWER_S, END_TRIES = 3.0, 6


def crc16(data, crc=0xFFFF):
    """CRC-16/CCITT-FALSE, as the module computes it over each block."""
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def command(op, target, payload=b''):
    return (bytes([op, target]) + payload).ljust(8, b'\x00')


def data_frames(chunk):
    return [bytes([index]) + chunk[offset:offset + 7].ljust(7, b'\xff')
            for index, offset in enumerate(range(0, len(chunk), 7))]


def data_frames_2(wire):
    """Version 2: each frame names its place in the block in two bytes, then six of the block."""
    return [bytes([(index >> 8) & 0x7F, index & 0xFF]) + wire[offset:offset + PER_FRAME_2].ljust(PER_FRAME_2, b'\xff')
            for index, offset in enumerate(range(0, len(wire), PER_FRAME_2))]


def words(names):
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def load_image(folder, name):
    """(manifest, bytes) for a downloaded image that matches its manifest, else (None, reason)."""
    try:
        manifest = json.loads((folder / f'{name}.json').read_text(encoding='utf-8'))
        data = (folder / f'{name}.bin').read_bytes()
        build = int(manifest['build'], 16)
    except (OSError, ValueError, KeyError, TypeError):
        return None, 'No firmware file yet: press Update now with Wi-Fi connected'
    if not 0 < len(data) <= MAX_IMAGE or len(data) != manifest.get('size') or hashlib.sha256(data).hexdigest() != manifest.get('sha256'):
        return None, 'The firmware file is damaged: press Update now to download it again'
    if not 0 < build <= 0xFFFFFFFF:
        return None, 'The firmware file has no build number'
    required, refused = IMAGE_MARKS.get(name, (None, None))
    if ((required and required not in data) or any(mark in data for mark in refused or ())
            or manifest.get('target', IMAGE_TARGETS.get(name)) != IMAGE_TARGETS.get(name)):
        return None, ("The firmware file is not this board's image (its board mark is wrong): "
                      'press Update now to download it again')
    return {**manifest, 'build': f'{build:08x}'}, data


def duration(seconds):
    seconds = round(seconds)
    return f'{seconds // 60} min {seconds % 60} s' if seconds >= 60 else f'{seconds} s'


def pace_text(sent, total, elapsed):
    """' · 9.5 KB/s · about 2 min left', once there is enough to tell."""
    if elapsed < 3 or sent <= 0:
        return ''
    rate = sent / elapsed
    return f' · {rate / 1024:.1f} KB/s · about {duration((total - sent) / rate)} left'


class Failure(Exception):
    pass


class ModuleFirmware:
    """One module's firmware: what it runs, what is available, and installing it."""

    def __init__(self, state, folder, name='gateway', label='Gateway', target=TARGET_GATEWAY, sleep=asyncio.sleep,
                 title=None, warning='', silent=None):
        self.state, self.folder, self.name, self.label, self.target, self.sleep = state, folder, name, label, target, sleep
        self.title, self.warning = title or f'{label} firmware', warning
        # (short, note) shown while the module does not answer.
        self.silent = silent or ('not answering', f'The {label.lower()} is not answering. '
                                 'Firmware from before this feature must be replaced once by USB')
        # What an install attempt says when it gets no answer.
        self.no_answer = (f'The {label.lower()}: {silent[1][0].lower()}{silent[1][1:]}' if silent else
                          f'The {label.lower()} did not answer. Its firmware may be from before this feature: flash it once by USB')
        self.blocked = lambda: False   # Set by Firmware: another module is being updated.
        self.installed = None        # Build the module reports, as 8 hex digits
        self.flags = 0
        self.version = None          # Update protocol version it reports
        self.heard = None            # When it last answered
        self.replies = asyncio.Queue()
        self.job = {'state': 'idle', 'message': '', 'progress': 0.0}
        self.task = None
        self.took = None             # Seconds the last transfer took
        self.pace, self.clean, self.need = START_PACE, 0, CLEAN_TO_SPEED_UP
        self._image = (None, None, 'Firmware updates are not available here')   # (files' fingerprint, manifest, data or reason)
        self._looked = None
        self.boards = BOARDS.get(name, ())   # Its boards, when it comes as more than one
        self.board = self.boards[0][0] if self.boards else None
        self.board_explicit = False  # Chosen with the Board button, not only heard or the default
        self.asked, self.answers = None, 0   # Our last question, and how many boards answered it
        self.state_seen, self.fast = None, 0   # 0x300's count when last looked; windows too fast for one board
        self.two_at = None           # When two boards were last told apart on this target
        self.suggest = None          # A board whose image to offer after this one's was refused
        self.saved = lambda: None    # Set by Firmware: keeps the board choice

    @property
    def file(self):
        """The image's name on the Pi: the module's own, or its board's."""
        return next((file for key, _, file in self.boards if key == self.board), self.name)

    def board_label(self, key=None):
        return next((label for k, label, _ in self.boards if k == (key or self.board)), '')

    def choose(self, board):
        """Which board this module is, so which image it gets. An error text, or None."""
        if board not in (key for key, _, _ in self.boards):
            return 'Unknown board'
        if self.busy() or self.blocked():
            return 'A module is being updated or restarted'
        self.board_explicit = True
        if board != self.board:
            self.board, self._looked = board, None
            self.saved()
            self.log('info', f'{self.label}: board set to {self.board_label()}')
        if self.suggest == board or self.job['state'] == 'failed':
            self.job = {'state': 'idle', 'message': '', 'progress': 0.0}
        self.suggest = None
        self.saved()
        return None

    def detected(self):
        """Which water/meth board is on the bus, from what it sends: the PCB's status (0x311,
        contract extension 11) or the prototype's knock frame (0x30B). None: neither heard."""
        if self.name != 'watermeth':
            return None
        if self.state.controls.live('meth.supply_v', 0x311, 3) is not None:
            return 'pcb'
        return 'prototype' if self.prototype_heard() else None

    def follow_board(self):
        """Set the board to the one heard, so the right image goes to it. The Board button is
        for when neither is heard (older PCB firmware sends no 0x311)."""
        self.watch_for_two()
        seen = self.detected()
        if self.two_boards():
            return                   # Neither is the board: nothing to follow
        if seen and seen != self.board and not self.busy() and seen in (key for key, _, _ in self.boards):
            self.board, self._looked, self.suggest, self.board_explicit = seen, None, None, False
            self.saved()
            self.log('info', f'{self.label}: board set to {self.board_label()} (heard on the bus)')

    def prototype_heard(self):
        """The water/meth controller sends the knock frame (0x30B), which only the prototype's
        firmware does: the PCB has no knock input."""
        sample = self.state.samples.get(('knock.hook.flags', 0x30B))
        return (self.name == 'watermeth' and sample is not None and sample['quality'] == 'live'
                and self.state.clock() - sample['seen'] <= 3)

    def watch_for_two(self):
        """Notice a second board on the water/meth target (TWO_BOARDS). Two windows in a row:
        frames read late, in a bunch, can make one window look too fast."""
        if self.name != 'watermeth':
            return
        now = self.state.clock()
        if self.state.controls.live('meth.supply_v', 0x311, 3) is not None and self.prototype_heard():
            self.two_at = now
        count = (self.state.frames.get(0x300) or {}).get('count', 0)
        if self.state_seen is None or now - self.state_seen[0] > 5 * STATE_WINDOW_S:
            self.state_seen, self.fast = (now, count), 0
        elif now - self.state_seen[0] >= STATE_WINDOW_S:
            rate = (count - self.state_seen[1]) / (now - self.state_seen[0])
            self.state_seen, self.fast = (now, count), self.fast + 1 if rate > STATE_MOST_HZ else 0
            if self.fast >= 2:
                self.two_at = now

    def two_boards(self):
        return self.two_at is not None and self.state.clock() - self.two_at < TWO_BOARDS_KEPT_S

    # ---- what the dash knows ----
    def observe(self, data):
        if len(data) != 8 or data[1] != self.target or data[0] not in (INFO, ACK):
            return
        if data[0] == INFO and self.boards and not self.busy() and self.asked is not None:
            self.answers += 1
            if self.answers > 1 and self.state.clock() - self.asked <= TWO_ANSWERS_S:
                self.two_at = self.state.clock()
        if data[0] == INFO:
            self.installed, self.flags, self.version, self.heard = data[2:6].hex(), data[6], data[7], self.state.clock()
        if self.busy():
            self.replies.put_nowait(bytes(data))

    def busy(self):
        return self.job['state'] == 'running'

    @property
    def burst(self):
        return PACES[self.pace][0]

    @property
    def gap(self):
        return PACES[self.pace][1]

    def slower(self):
        self.pace, self.clean = min(self.pace + 1, len(PACES) - 1), 0
        self.need = min(self.need * 2, MOST_CLEAN_TO_SPEED_UP)

    def trouble(self):
        """For the event log: what slowed a transfer down, so a report shows where the time went."""
        missed = {k: v for k, v in getattr(self, 'missed', {}).items() if v}
        if not missed:
            return ''
        return ' · ' + ', '.join(f'{v} block{"s" if v != 1 else ""} {k}' for k, v in missed.items()) +             f' · ended at {PACES[self.pace][0]} frame(s) per {PACES[self.pace][1] * 1000:g} ms'

    def log(self, level, text):
        if self.state.eventlog:
            self.state.eventlog.write(level, 'firmware', text)

    def available(self, fresh=False):
        """(manifest, image bytes), or (None, why not). The files are hashed only when they change."""
        if not self.folder:
            return None, 'Firmware updates are not available here'
        now = self.state.clock()
        if fresh or self._looked is None or now - self._looked >= 5:
            self._looked = now
            file = self.file
            try:
                seen = (file, *((stat.st_mtime_ns, stat.st_size) for stat in
                                ((self.folder / f'{file}.{kind}').stat() for kind in ('json', 'bin'))))
            except OSError:
                seen = (file,)
            if seen != self._image[0]:
                self._image = (seen, *load_image(self.folder, file))
        return self._image[1], self._image[2]

    def snapshot(self):
        self.follow_board()
        manifest, reason = self.available()
        two = self.two_boards()
        answered = self.heard is not None and self.state.clock() - self.heard < 3 * QUERY_EVERY_S
        new = bool(manifest) and answered and manifest['build'] != self.installed
        # The system version (VERSION) the Pi's file was built at, when the workflow named it.
        version = (manifest.get('version') or None) if manifest else None
        named = f'{version} (build {manifest["build"]})' if version else (manifest['build'] if manifest else None)
        if not answered:
            short, note = self.silent
        elif not manifest:
            note, short = reason, f'build {self.installed}, no newer file on the Pi'
        elif new:
            note, short = f'Build {named} is ready to install', f'build {self.installed}, {named} ready to install'
        elif version:
            note, short = 'Up to date', f'version {version}, build {self.installed}, up to date'
        else:
            note, short = 'Up to date', f'build {self.installed}, up to date'
        if two:
            note, short = TWO_BOARDS, 'two boards answer: see Software and power'
        return {'name': self.name, 'label': self.label, 'title': self.title, 'warning': self.warning,
                'installed': self.installed if answered else None,
                'can_restart': answered and not self.busy() and not self.blocked(),
                'on_trial': bool(answered and self.flags & ON_TRIAL), 'available': manifest['build'] if manifest else None,
                'available_version': version, 'installed_version': version if answered and manifest and not new else None,
                'can_install': bool(manifest) and answered and not two and not self.busy() and not self.blocked(),
                'new': new, 'note': note, 'short': short, 'job': dict(self.job),
                # A module that comes as more than one board: which it is set to, and which
                # image to offer after this one's was refused.
                **({'board': self.board, 'boards': [{'key': key, 'label': label} for key, label, _ in self.boards],
                    'board_label': self.board_label(), 'board_detected': None if two else self.detected(), 'two_boards': two,
                    # False: nothing heard says which board it is, and nobody has said.
                    'board_known': self.board != 'pcb' or self.board_explicit or self.detected() == 'pcb', 'suggest_board': self.suggest,
                    'suggest_label': self.board_label(self.suggest) if self.suggest else None} if self.boards else {})}

    # ---- talking to the module ----
    async def send(self, payload):
        sender = self.state.controls.sender
        if not sender or not self.state.connected:
            raise Failure('CAN is disconnected')
        try:
            await sender(ID_COMMAND, payload)
        except TimeoutError:
            raise Failure('CAN send failed: the bus took no frames for half a second (is another module connected and on?)') from None
        except OSError as exc:
            raise Failure(f'CAN send failed: {exc}') from None

    async def expect(self, match, timeout):
        """The first reply that `match` accepts within the time, else None."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                reply = await asyncio.wait_for(self.replies.get(), remaining)
            except TimeoutError:
                return None
            if match(reply):
                return reply

    async def ask(self, payload, match, timeout, tries=3):
        for _ in range(tries):
            await self.send(payload)
            reply = await self.expect(match, timeout)
            if reply:
                return reply
        return None

    async def ask_patiently(self, payload, match, timeout):
        """One question while the module may be restarting: a bus that takes no frames for a
        moment (nobody to acknowledge them while it is down) or a can0 that is being brought
        up again counts as no answer, after a pause. The last such trouble is kept to report."""
        try:
            return await self.ask(payload, match, timeout, tries=1)
        except Failure as failure:
            self.bus_trouble = str(failure)
            await self.sleep(1.0)
            return None

    async def end(self, data, info, ack):
        """Ask the module to check the whole image and start it. Its answer, or None when the
        answer was lost but the module is past the transfer: what it runs next tells the rest."""
        payload = command(END, self.target, zlib.crc32(data).to_bytes(4, 'big'))
        answered = lambda reply: ack(END)(reply) or (reply[0] == ACK and reply[3] == BUSY)
        send = True
        for _ in range(END_TRIES):
            if send:
                reply = await self.ask_patiently(payload, answered, END_ANSWER_S)
                if reply:
                    return reply
            reply = await self.ask_patiently(command(QUERY, self.target), lambda r: info(r) or answered(r), 1.0)
            if reply and reply[0] == ACK:
                return reply                  # Late: checking the image took a while
            if reply and not reply[6] & UPDATING:
                break                         # It took END: restarted, or about to
            send = bool(reply)                # Still receiving: END itself was lost. Silent: busy checking, or restarting
        self.log('warning', f'{self.label}: no answer to the end of the transfer; checking which build it runs')
        return None

    def progress(self, message, fraction=None):
        self.job = {'state': 'running', 'message': message, 'progress': self.job['progress'] if fraction is None else round(fraction, 3)}

    async def query(self):
        """Ask which build is running. Quiet when nothing can be sent."""
        if self.busy() or not self.state.controls.sender or not self.state.connected:
            return
        self.asked, self.answers = self.state.clock(), 0
        try:
            await self.state.controls.sender(ID_COMMAND, command(QUERY, self.target))
        except OSError:
            pass

    async def run(self):
        await self.sleep(5)
        while True:
            await self.query()
            await self.sleep(QUERY_EVERY_S)

    # ---- installing ----
    def start(self):
        """Begin installing the downloaded image. Returns an error text, or None when started."""
        if self.busy() or self.blocked():
            return 'An update is already running'
        if self.state.mode != 'socketcan' or not self.state.connected or not self.state.controls.sender:
            return 'CAN is disconnected'
        if rolling(self.state):
            return 'Stop the car first: the module does nothing else while it is being updated'
        self.follow_board()
        if self.two_boards():
            return TWO_BOARDS
        if self.board == 'pcb' and self.prototype_heard():
            return PCB_ON_PROTOTYPE
        if self.board == 'pcb' and not self.detected() and not self.board_explicit:
            return 'Board not identified: choose the installed water/meth board before installing firmware'
        manifest, data = self.available(fresh=True)
        if not manifest:
            return data
        while not self.replies.empty():
            self.replies.get_nowait()
        self.suggest = None
        self.job = {'state': 'running', 'message': 'Starting', 'progress': 0.0}
        self.task = asyncio.create_task(self.install(manifest, data))
        return None

    # ---- restarting (CAN extension 7) ----
    def start_restart(self):
        """Ask the module to restart. Returns an error text, or None when asked."""
        if self.busy() or self.blocked():
            return 'A module is being updated or restarted'
        if self.state.mode != 'socketcan' or not self.state.connected or not self.state.controls.sender:
            return 'CAN is disconnected'
        if rolling(self.state):
            return 'Stop the car first: a module is out of action for a moment while it restarts'
        while not self.replies.empty():
            self.replies.get_nowait()
        self.job = {'state': 'running', 'kind': 'restart', 'message': f'Asking the {self.label.lower()} to restart', 'progress': 0.0}
        self.task = asyncio.create_task(self.restart())
        return None

    async def restart(self):
        label = self.label.lower()
        try:
            reply = await self.ask(command(RESTART, self.target), lambda r: r[0] == ACK and r[2] == RESTART, 1.0, tries=2)
            if not reply:
                raise Failure(f'The {label} did not answer: its firmware is from before restarting over CAN. Install the current one first')
            if reply[3] == BUSY:
                raise Failure(f'The {label} is in use and did not restart (a light is on, or it is injecting). Try again parked, lights off')
            if reply[3] != OK:
                raise Failure(f'The {label} {STATUS.get(reply[3], "refused")}')
            self.job = {**self.job, 'message': f'The {label} is restarting', 'progress': .5}
            await self.sleep(1.0)
            for _ in range(20):
                reply = await self.ask(command(QUERY, self.target), lambda r: r[0] == INFO, 1.0, tries=1)
                if reply:
                    self.installed, self.flags, self.heard = reply[2:6].hex(), reply[6], self.state.clock()
                    self.job = {'state': 'done', 'kind': 'restart', 'message': f'{self.label} restarted and answering again', 'progress': 1.0}
                    return
                await self.sleep(.5)
            raise Failure(f'The {label} restarted but has not answered since. If it stays silent, turn the key off and on')
        except Failure as failure:
            self.job = {'state': 'failed', 'kind': 'restart', 'message': str(failure), 'progress': 0.0}
        except asyncio.CancelledError:
            self.job = {'state': 'failed', 'kind': 'restart', 'message': 'Stopped: the dash is shutting down', 'progress': 0.0}
            raise

    async def install(self, manifest, data):
        target, build = self.target, manifest['build']
        info = lambda reply: reply[0] == INFO
        ack = lambda op: (lambda reply: reply[0] == ACK and reply[2] == op)
        try:
            reply = await self.ask(command(QUERY, target), info, 1.0)
            if not reply:
                raise Failure(self.no_answer)
            # The protocol the module's own firmware takes: version 2 from November 2026.
            large = reply[7] >= 2
            compressed = large and bool(reply[6] & COMPRESSION)
            mode = (MODE_LARGE | (MODE_COMPRESSED if compressed else 0)) if large else 0
            reply = await self.ask(command(BEGIN, target, len(data).to_bytes(3, 'big') + b'FW' + bytes([mode])), ack(BEGIN), 6.0, tries=2)
            if not reply:
                raise Failure(f'The {self.label.lower()} did not accept the update')
            if reply[3] == BUSY:
                raise Failure(f'The {self.label.lower()} is in use and did not start the update. {self.warning}')
            if reply[3] != OK:
                raise Failure(f'The {self.label.lower()} {STATUS.get(reply[3], "refused")}')
            size = CHUNK_BYTES if large else BLOCK_BYTES
            blocks = -(-len(data) // size)
            self.pace, self.clean, self.need = START_PACE, 0, CLEAN_TO_SPEED_UP
            self.missed = {'resent': 0, 'asked again': 0, 'silent': 0, **({'had frames sent again': 0} if large else {})}
            self.wire = 0                    # Bytes of image put on the bus, compressed or not
            began = self.state.clock()
            for number in range(blocks):
                if rolling(self.state):
                    raise Failure('The car started moving: update stopped, the old firmware is still running')
                chunk = data[number * size:(number + 1) * size]
                if large:
                    wire = zlib.compress(chunk, 9) if compressed else chunk
                    await self.block2(number, wire)
                    self.wire += len(wire)
                else:
                    await self.block(number, chunk)
                    self.wire += len(chunk)
                sent = min(len(data), (number + 1) * size)
                self.progress(f'Sending: {sent // 1024} of {len(data) // 1024} KB{pace_text(sent, len(data), self.state.clock() - began)}',
                              (number + 1) / blocks * .9)
            self.took = self.state.clock() - began
            self.progress('Checking the firmware', .92)
            self.bus_trouble = ''
            reply = ended = await self.end(data, info, ack)
            if reply and reply[3] == BUSY:
                raise Failure(f'The {self.label.lower()} stopped the update because it was needed; its old firmware is still running. {self.warning}')
            if reply and reply[3] == CHECK_FAILED and self.name == 'watermeth' and self.board == 'prototype':
                # Every block arrived intact, so the image itself was refused: most likely the
                # other board, which takes only its own image (the PCB checks for its mark).
                self.suggest = 'pcb'
                raise Failure(f'The {self.label.lower()} refused the {self.board_label().lower()} image (its check failed) and keeps its old firmware. '
                              f'It is probably the {self.board_label(self.suggest)}: switch to its image and install again')
            if reply and reply[3] != OK:
                raise Failure(f'The {self.label.lower()} {STATUS.get(reply[3], "refused the image")}: its old firmware is still running')
            # It restarts into the new image, on trial. Confirm it only once it answers as that
            # build and its own messages are back (frames from here on are the new firmware's).
            self.progress(f'The {self.label.lower()} is restarting', .95)
            await self.sleep(1.5)
            restarted = self.state.clock()
            running, other = None, 0
            for _ in range(40):
                reply = await self.ask_patiently(command(QUERY, target), info, 1.0)
                if reply:
                    running, self.version = reply[2:6].hex(), reply[7]
                    if running == build:
                        break
                    other += 1
                    if other >= 5 and not ended:   # The end of the transfer never got through, or the image was refused
                        raise Failure(f'The {self.label.lower()} still runs build {running}: the new one was not started. Install it again')
                    if other >= 5:   # Keeps answering as another build: the new one did not start.
                        raise Failure(f'The {self.label.lower()} went back to its previous firmware (build {running}): the new one did not start')
                    await self.sleep(1.0)
            if running != build:
                raise Failure(f'The {self.label.lower()} did not come back. If it stays silent it returns to its previous firmware by itself within two minutes'
                              + (f'. Last trouble: {self.bus_trouble}' if self.bus_trouble else ''))
            self.progress(f'Checking the {self.label.lower()} works on build {build}', .97)
            working, names = await self.working(restarted)
            if not working:
                raise Failure(f'The {self.label.lower()} runs build {build}, but its {words(names)} did not come back steadily: '
                              'not confirmed, so it returns to its previous firmware by itself within two minutes')
            for _ in range(5):
                reply = await self.ask_patiently(command(CONFIRM, target, bytes.fromhex(build)), ack(CONFIRM), 1.0)
                if reply:
                    break
            if not reply or reply[3] != OK:
                raise Failure(f'The {self.label.lower()} is running build {build} but did not take the confirmation; it will return to its previous firmware')
            self.flags &= ~ON_TRIAL   # Confirmed: it keeps this firmware.
            packed = f', {self.wire // 1024} KB on the bus' if compressed else ''
            speed = f' (sent in {duration(self.took)}, {len(data) / 1024 / max(self.took, .001):.1f} KB/s{packed})' if self.took else ''
            checked = f'; working: its {words(names)} back' if names else ''
            if not large and (self.version or 0) >= 2:   # Sent the old way to firmware that takes the new one
                checked += '; its next updates take the faster protocol'
            self.job = {'state': 'done', 'message': f'{self.label} updated to build {build}{speed}{checked}', 'progress': 1.0}
            self.log('info', self.job['message'] + self.trouble())
        except Failure as failure:
            phase = self.job['message']
            self.job = {'state': 'failed', 'message': str(failure), 'progress': self.job['progress']}
            self.log('error', f'{self.label} update failed during {phase}: {failure}' + self.trouble())
            try:   # Tell the module to drop a transfer that is still open. Harmless otherwise.
                await self.state.controls.sender(ID_COMMAND, command(ABORT, target))
            except (OSError, TypeError):
                pass
        except asyncio.CancelledError:
            self.job = {'state': 'failed', 'message': 'Update stopped: the dash is shutting down', 'progress': self.job['progress']}
            raise

    async def working(self, since):
        """(True, what came back) once every message of HEALTH for this module has been heard
        since the restart and stayed fresh for HEALTH_STEADY_S; (False, what did not) after
        HEALTH_WAIT_S. A module with nothing listed passes at once."""
        watched = HEALTH.get(self.target, ())
        began, steady, lacking = self.state.clock(), None, [name for _, name in watched]
        while watched:
            now = self.state.clock()
            lacking = [name for can_id, name in watched
                       if not ((entry := self.state.frames.get(can_id)) and entry.get('seen', -1) >= since
                               and now - entry['seen'] <= HEALTH_FRESH_S)]
            if lacking:
                steady = None
            else:
                steady = now if steady is None else steady
                if now - steady >= HEALTH_STEADY_S:
                    return True, [name for _, name in watched]
            if now - began >= HEALTH_WAIT_S:
                return False, lacking
            await self.sleep(.5)
        return True, []

    async def block(self, number, chunk):
        frames = data_frames(chunk)
        end = command(BLOCK_END, self.target, number.to_bytes(2, 'big') + crc16(chunk).to_bytes(2, 'big') + bytes([len(frames)]))
        # An answer to this block, or the module calling the whole transfer off because it is needed.
        answered = lambda reply: reply[0] == ACK and (reply[3] == BUSY or (
            reply[2] == BLOCK_END and (reply[3] != OK or reply[4:6] == number.to_bytes(2, 'big'))))
        for _ in range(BLOCK_TRIES):
            while not self.replies.empty():   # A late answer to an earlier block must not be read as this one's.
                self.replies.get_nowait()
            burst, gap = self.burst, self.gap
            full = self.state.tx_full
            for index, frame in enumerate(frames, 1):
                await self.send(frame)
                if index % burst == 0:
                    await self.sleep(gap)
            await self.send(end)
            reply = await self.expect(answered, FIRST_ANSWER_S)
            if reply is None:
                self.missed['asked again'] += 1
                await self.send(end)          # Its answer, or our block end, may be all that was lost.
                reply = await self.expect(answered, SECOND_ANSWER_S)
            if reply is None:
                self.missed['silent'] += 1
                self.slower()                 # Our frames or its answers were lost: sent again, a step slower.
                continue
            if reply[3] == BUSY:
                raise Failure(f'The {self.label.lower()} stopped the update because it was needed; its old firmware is still running. {self.warning}')
            if reply[3] == OK:
                # A block that had to wait for room in the send queue is not a reason to go
                # faster: the Pi's CAN controller is already the limit.
                self.clean = self.clean + 1 if self.state.tx_full == full else 0
                if self.clean >= self.need and self.pace > 0:
                    self.pace, self.clean = self.pace - 1, 0
                return
            if reply[3] == RESEND:            # It missed frames: a step slower.
                self.missed['resent'] += 1
                self.slower()
                continue
            raise Failure(f'The {self.label.lower()} {STATUS.get(reply[3], "refused a block")} (block {number})')
        raise Failure(f'Block {number} could not be delivered: check the CAN wiring')


    async def block2(self, number, wire):
        """Version 2: one block of up to 8 KB of image as sent (compressed or not). The module
        keeps the frames that arrived and names the range it missed: only that is sent again."""
        frames = data_frames_2(wire)
        end = command(BLOCK_END, self.target, number.to_bytes(2, 'big') + crc16(wire).to_bytes(2, 'big') + len(wire).to_bytes(2, 'big'))
        answered = lambda reply: reply[0] == ACK and (reply[3] == BUSY or (
            reply[2] == BLOCK_END and (reply[3] != OK or reply[4:6] == number.to_bytes(2, 'big'))))
        # For the pace, a block counts as the 64-frame blocks it is worth.
        units = max(1, -(-len(frames) // FRAMES_PER_BLOCK))
        todo = range(len(frames))
        for _ in range(BLOCK_TRIES):
            while not self.replies.empty():   # A late answer to an earlier block must not be read as this one's.
                self.replies.get_nowait()
            burst, gap = self.burst, self.gap
            full = self.state.tx_full
            for count, index in enumerate(todo, 1):
                await self.send(frames[index])
                if count % burst == 0:
                    await self.sleep(gap)
            await self.send(end)
            reply = await self.expect(answered, FIRST_ANSWER_S)
            if reply is None:
                self.missed['asked again'] += 1
                await self.send(end)          # Its answer, or our block end, may be all that was lost.
                reply = await self.expect(answered, SECOND_ANSWER_S)
            if reply is None:
                self.missed['silent'] += 1
                self.slower()
                todo = range(len(frames))
                continue
            if reply[3] == BUSY:
                raise Failure(f'The {self.label.lower()} stopped the update because it was needed; its old firmware is still running. {self.warning}')
            if reply[3] == OK:
                self.clean = self.clean + units if self.state.tx_full == full else 0
                if self.clean >= self.need and self.pace > 0:
                    self.pace, self.clean = self.pace - 1, 0
                return
            if reply[3] == MISSING:           # It kept the rest: only the gap again, a step slower.
                first, last = int.from_bytes(reply[4:6], 'big'), int.from_bytes(reply[6:8], 'big')
                self.missed['had frames sent again'] += 1
                self.slower()
                todo = range(first, last + 1) if first <= last < len(frames) else range(len(frames))
                continue
            if reply[3] == RESEND:            # Damaged on the way: the whole block again.
                self.missed['resent'] += 1
                self.slower()
                todo = range(len(frames))
                continue
            raise Failure(f'The {self.label.lower()} {STATUS.get(reply[3], "refused a block")} (block {number})')
        raise Failure(f'Block {number} could not be delivered: check the CAN wiring')


# The dash's module names (snapshot['modules'], state.GAP_WATCH) each firmware target
# speaks for: while it is updated or restarted they are quiet on purpose.
QUIET = {'gateway': ('comfort', 'sensor gateway'), 'taillights': ('taillights',),
         'watermeth': ('watermeth', 'water/meth'), 'engine_sensors': ('engine_sensors', 'engine sensors', 'knock')}


class Firmware:
    """Every module that takes firmware over CAN. One update at a time."""

    def __init__(self, state, folder, sleep=asyncio.sleep, modules=MODULES, boards=None):
        self.sleep = sleep
        self.boards_file = boards   # {module: board} kept across restarts (firmware-boards.json)
        from . import protocol
        self.modules = {name: ModuleFirmware(state, folder, name, label, target, sleep, title, warning, *silent)
                        for name, label, title, target, warning, *silent in modules if protocol.has_module(name)}
        chosen = self.load_boards()
        for module in self.modules.values():
            module.blocked = lambda module=module: any(other.busy() for other in self.modules.values() if other is not module)
            module.saved = self.save_boards
            if chosen.get(module.name) in (key for key, _, _ in module.boards):
                module.board = chosen[module.name]
                heard = chosen.get('heard')
                module.board_explicit = not (isinstance(heard, list) and module.name in heard)

    def load_boards(self):
        try:
            chosen = json.loads(self.boards_file.read_text(encoding='utf-8')) if self.boards_file else {}
        except (OSError, ValueError):
            return {}
        return chosen if isinstance(chosen, dict) else {}

    def save_boards(self):
        if not self.boards_file:
            return
        chosen = {name: module.board for name, module in self.modules.items() if module.boards}
        # Only heard, not chosen: a different board fitted later must be heard, or chosen, again.
        heard = [name for name, module in self.modules.items() if module.boards and not module.board_explicit]
        if heard:
            chosen['heard'] = heard
        try:
            temporary = self.boards_file.with_name(self.boards_file.name + '.tmp')
            temporary.write_text(json.dumps(chosen) + '\n', encoding='utf-8')
            temporary.replace(self.boards_file)
        except OSError:
            pass   # Kept until the dash restarts.

    def choose(self, name, board):
        """Set which board a module is (which image it gets). An error text, or None."""
        module = self.modules.get(name) if isinstance(name, str) else None
        if not module or not module.boards:
            return 'Unknown module'
        return module.choose(board)

    def observe(self, data):
        for module in self.modules.values():   # Each takes only the answers that name it.
            module.observe(data)

    def busy(self):
        return any(module.busy() for module in self.modules.values())

    def quiet(self):
        """The dash's names for the modules being updated or restarted now."""
        quiet = {name for target, module in self.modules.items() if module.busy() for name in QUIET.get(target, ())}
        meth = self.modules.get('watermeth')
        if meth and meth.busy() and meth.board == 'prototype':
            quiet.add('knock')
        return quiet

    def snapshot(self):
        return {name: module.snapshot() for name, module in self.modules.items()}

    def start(self, name):
        module = self.modules.get(name) if isinstance(name, str) else None
        return module.start() if module else 'Unknown module'

    @staticmethod
    def meth_on_bus(module):
        """The water/meth board is heard on the bus: its state frames (0x300) are arriving."""
        return module.name == 'watermeth' and module.state.controls.live('meth.state', 0x300, 3) is not None

    def restart(self, name):
        """Restart a module (two presses on the dash, car stopped). An error text, or None."""
        module = self.modules.get(name) if isinstance(name, str) else None
        if not module:
            return 'Unknown module'
        return module.start_restart()

    def snapshot_shown(self):
        """The snapshot, with a water/meth board that is on the bus but silent to firmware
        commands explained as such rather than as missing."""
        result = self.snapshot()
        module = self.modules.get('watermeth')
        if module and result['watermeth']['installed'] is None and self.meth_on_bus(module):
            short, note = METH_ON_BUS_SILENT
            if module.board == 'pcb':   # The PCB's own first flash is its Frogdash build.
                note = note.replace('WaterMethPrototypeV2', 'WaterMethPCBFrogDash')
            result['watermeth']['short'], result['watermeth']['note'] = short, note
        return result

    async def run(self):
        await self.sleep(5)
        while True:
            for module in self.modules.values():
                if not self.busy():
                    await module.query()
                    await self.sleep(.3)
            await self.sleep(QUERY_EVERY_S)
