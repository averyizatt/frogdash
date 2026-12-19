"""Typed CAN controls. No arbitrary frame injection or automatic command retries."""
import asyncio
import json
from .driving import atomic_write
from .parking import moving, parked, rolling
from .protocol import ECU_TIMEOUT
from .taillight import COLORS, PROFILE_COUNT, SETTINGS
from . import methtune


# CustomTaillights (dd4d971): 33 show animations, override states 0..6, custom one-shots 1..3.
SHOW_COUNT = 33
CUSTOM_BRAKE_CHECK, CUSTOM_FLASH_AMBER, CUSTOM_SCROLL_TWO = 1, 2, 3

# action: (CAN ID, command byte, minimum, maximum, requires ACK)
COMMANDS = {
    "meth.arm": (0x301, 0x01, 0, 1, True),
    "meth.test": (0x301, 0x02, 1, 100, True),
    "meth.stop": (0x301, 0x03, None, None, True),
    "meth.boost": (0x301, 0x04, 0, 250, True),
    "meth.clear_faults": (0x301, 0x06, None, None, True),
    # The water/meth controller restarts on this (can_protocol.h extension 7); busy (status 4) while pumping.
    "meth.restart": (0x301, 0x07, None, None, True),
    # Water/meth PCB only (can_protocol.h extension 11). Bench test: value = pump % << 8 | flags
    # (1 valve open, 2 prime the line); 0 switches it off. It stops by itself after 30 s.
    "meth.bench": (0x301, 0x08, 0, (100 << 8) | 3, True),
    "meth.relearn": (0x301, 0x09, None, None, True),
    # Pulse tuning (can_protocol.h extension 4), acknowledged on 0x30F. setting = key << 16 | value;
    # tune_action = 0 save, 1 revert, 2 defaults, 3 report.
    "meth.setting": (0x301, 0x10, 1 << 16, (19 << 16) | 0xFFFF, True),
    "meth.tune_action": (0x301, 0x11, 0, 3, True),
    "knock.enable": (0x301, 0x40, 0, 1, True),
    "knock.threshold": (0x301, 0x41, 0, 200, True),
    "knock.multiplier": (0x301, 0x42, 12, 38, True),
    "knock.min_rpm": (0x301, 0x43, 0, 80, True),          # x 100 RPM
    "knock.min_map": (0x301, 0x44, 0, 250, True),         # kPa absolute
    "knock.hold": (0x301, 0x45, 10, 250, True),           # x 10 ms
    "knock.level_gain": (0x301, 0x46, 1, 200, True),      # x 0.1
    "knock.center": (0x301, 0x47, 30, 90, True),          # x 100 Hz; also switches to "set by hand"
    "knock.bandwidth": (0x301, 0x48, 3, 200, True),       # x 100 Hz
    "knock.auto_frequency": (0x301, 0x49, 0, 1, True),    # 1: found from the engine; 0: from the bore
    "knock.clear_events": (0x301, 0x4A, None, None, True),
    # ESP32 controller only (can_protocol.h extension 6).
    "knock.amp_gain": (0x301, 0x4B, 0, 100, True),        # 0 automatic; n holds potentiometer position n - 1
    "knock.bore": (0x301, 0x4C, 40, 200, True),           # mm
    "knock.relearn": (0x301, 0x4D, None, None, True),
    "knock.refresh": (0x305, 0x40, None, None, False),
    "lighting.brightness": (0x101, 0x01, 0, 255, False),
    "lighting.mode": (0x101, 0x05, 0, 1, False),
    # Show/demo/override/custom replace the turn signals, so they are parked-only and
    # cleared automatically when the car moves. The firmware never suppresses brake/reverse.
    "lighting.show": (0x101, 0x05, 0, SHOW_COUNT - 1, False),
    "lighting.demo": (0x101, 0x05, None, None, False),
    "lighting.override": (0x101, 0x02, 0, 0x66, False),
    "lighting.clear": (0x101, 0x03, None, None, False),
    "lighting.custom": (0x101, 0x04, 1, 0x037E7E, False),
    # Settings extension (can_protocol.h extension 3). Values pack several fields:
    # setting = key << 16 | value; color = which << 24 | RGB; action = action << 8 | argument.
    "lighting.setting": (0x101, 0x06, 1 << 16, (21 << 16) | 0xFFFF, False),
    "lighting.color": (0x101, 0x07, 0, (3 << 24) | 0xFFFFFF, False),
    "lighting.text": (0x101, 0x08, None, None, False),
    "lighting.action": (0x101, 0x09, 0, (6 << 8) | 0xFF, False),
    # Sensor-gateway interior LEDs (gateway_protocol.h 0x502): channel << 32 | RGB << 8 | brightness.
    "interior.light": (0x502, None, 0, (2 << 32) | 0xFFFFFFFF, False),
}
INTERIOR_REFRESH = .5  # The gateway turns a channel off 5 s after its last command.
SHOW_MODE_KEY = 21
METH_TUNE = ('meth.setting', 'meth.tune_action')
# Knock calibration is not changed while driving; these three need the ESP32 controller.
KNOCK_CALIBRATION = ('knock.threshold', 'knock.multiplier', 'knock.min_rpm', 'knock.min_map', 'knock.hold', 'knock.level_gain',
                     'knock.center', 'knock.bandwidth', 'knock.auto_frequency', 'knock.amp_gain', 'knock.bore', 'knock.relearn')
KNOCK_DETAIL = ('knock.amp_gain', 'knock.bore', 'knock.relearn')
KNOCK_BUILT_OUT = "Knock listening is off in the water/meth controller's firmware for now: nothing to change here"
# Water/meth status bits that are information, not faults: overboost assist active (4)
# and "no command master seen for 3 s" (32), which clears with the next frame from the dash.
METH_INFO_FLAGS = 4 | 32
METH_REARM_SETTLE_S = 3    # The controller is heard this long before it is armed again
METH_REARM_RETRY_S = 10
PARKED_LIGHTING = ('lighting.show', 'lighting.demo', 'lighting.override', 'lighting.custom')
LABELS = {
    'meth.arm': 'water/meth mode', 'meth.restart': 'restart', 'meth.test': 'pump test', 'meth.stop': 'pump test stop',
    'meth.boost': 'boost start', 'meth.clear_faults': 'fault clear request',
    'meth.bench': 'bench test', 'meth.relearn': 'pump current relearn',
    'meth.setting': 'water/meth setting', 'meth.tune_action': 'water/meth settings action',
    'knock.enable': 'knock monitor mode', 'knock.threshold': 'knock threshold offset',
    'knock.multiplier': 'knock multiplier', 'knock.clear_events': 'knock event reset',
    'knock.min_rpm': 'knock minimum RPM', 'knock.min_map': 'knock minimum manifold pressure', 'knock.hold': 'knock warning hold time',
    'knock.level_gain': 'knock level gain', 'knock.center': 'knock frequency', 'knock.bandwidth': 'knock band width',
    'knock.auto_frequency': 'knock frequency mode', 'knock.amp_gain': 'knock amplifier gain', 'knock.bore': 'cylinder bore',
    'knock.relearn': 'knock frequency relearn',
}


# Water/meth controller fault bits (methFaultFlagsFor in its firmware), most actionable first.
METH_FAULTS = [
    # ESP32 board only (DIYWaterMethInjection reset_guard.h): three crashes in one ignition cycle.
    (64, 'the controller crashed and restarted three times since the ignition came on, so it rests: '
         'injection is off for 30 s (longer if it keeps crashing), then tried again. Clear faults to allow it now'),
    (1, 'the tank level sensor reads LOW. Fill the tank, or check the float switch wiring and polarity'),
    (2, "the controller has no manifold pressure: it takes boost from the MicroSquirt's CAN broadcast "
        "(0x5E8 or 0x5F2), which is not reaching it. Check the ECU's CAN broadcast is switched on"),
    (8, 'an overboost emergency is latched. Check boost control, then Clear faults'),
    (16, 'the blend or boost setting is invalid. Re-apply the boost start value'),
]


def meth_fault_reason(flags):
    for bit, text in METH_FAULTS:
        if flags and flags & bit:
            return f'Injection disabled: {text}'
    return 'Injection disabled: the water/meth controller reports a fault (see Sensors > CAN check)'


class Controls:
    def __init__(self, state):
        self.state = state
        self.sender = None
        self.ready_at = float('inf')
        self.pending = None
        self.test_owner = None
        self.test_deadline = 0
        self.last_stop = float('-inf')
        self.last_send = float('-inf')
        self.quiet_until = {}
        self.last = None
        self.watchdog = None
        self.closing = False
        self.lighting_active = False  # A show/demo/override/custom this dashboard started.
        self.lighting_reset_at = float('-inf')
        self.lighting_guard = None
        self.lighting_moving_since = None
        self.interior = {1: [0, 0, 0, 0], 2: [0, 0, 0, 0]}  # channel: R, G, B, brightness
        self.interior_path = None
        self.interior_sent = float('-inf')
        # Water/meth stays armed across power-offs: see keep_meth_armed().
        self.meth_wanted = False
        self.meth_path = None
        self.meth_heard_since = None
        self.meth_rearm_at = float('-inf')
        self.meth_rearm_note = None

    def load_interior(self, path):
        """Restore the last interior colors so they come back after a restart."""
        self.interior_path = path
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            for channel in (1, 2):
                values = saved[str(channel)]
                if len(values) == 4 and all(type(v) is int and 0 <= v <= 255 for v in values):
                    self.interior[channel] = values
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def load_meth(self, path):
        """The driver's last Arm or Disarm, kept so the controller is armed again after a start."""
        self.meth_path = path
        try:
            self.meth_wanted = json.loads(path.read_text(encoding='utf-8')).get('armed') is True
        except (OSError, ValueError, AttributeError):
            self.meth_wanted = False

    async def remember_meth(self, armed):
        self.meth_wanted = armed
        if self.meth_path:
            try:
                await asyncio.to_thread(atomic_write, self.meth_path, {'armed': armed})
            except OSError:
                pass

    def attach(self, sender):
        self.sender = sender
        self.ready_at = self.state.clock() + 3

    def detach(self):
        self.sender = None
        self.ready_at = float('inf')
        if self.pending and not self.pending['future'].done():
            self.pending['future'].set_result(('unknown', 'CAN disconnected; command outcome unknown'))

    def live(self, name, source, timeout=.5):
        if name.startswith('knock.') and 0x314 in self.state.frames:
            from .protocol import SENSOR_KNOCK_IDS
            source = next((new for new, old in SENSOR_KNOCK_IDS.items() if old == source), source)
        sample = self.state.samples.get((name, source))
        if not sample or sample['quality'] != 'live' or self.state.clock() - sample['seen'] > timeout:
            return None
        return sample['value']

    def conflict(self):
        return self.live('meth.config.version', 0x304, 3) is not None

    def knock_built_out(self):
        """The water/meth controller's firmware is built without knock listening (ESP32_KNOCK 0,
        since November 2026). Its knock state (0x307) says not
        enabled, and the live knock frame (0x30B), which a build with knock sends whether
        listening is on or off, never comes. Knock commands would only be refused."""
        return self.live('knock.enabled', 0x307) is False and self.live('knock.hook.flags', 0x30B, 2) is None

    def reason(self, action, value=None):
        if self.state.mode != 'socketcan': return 'Controls are disabled during replay'
        if not self.state.connected or self.sender is None: return 'CAN is disconnected'
        stop = action == 'meth.stop' or (action in ('meth.arm', 'meth.bench') and value == 0)
        if stop: return None  # Always allow an explicit stop/disarm on an open bus.
        if self.state.operations.restoring: return 'Configuration restore recovery pending'
        if action.startswith('knock.') and self.knock_built_out(): return KNOCK_BUILT_OUT
        if (action == 'meth.boost' or action in KNOCK_CALIBRATION) and rolling(self.state):
            return 'Stop the car first to change controller calibration'
        if self.closing: return 'Dashboard is shutting down'
        if self.state.clock() < self.ready_at: return 'Checking CAN control ownership'
        if self.pending: return 'Waiting for controller acknowledgement'
        if action.startswith('meth.'):
            if self.conflict(): return 'CCM is broadcasting meth settings; transfer meth control to Frogdash first'
            mode = self.live('meth.state', 0x300)
            if mode is None: return 'Water/meth telemetry is stale or unavailable'
            if action == 'meth.arm' and (mode == 'TEST' or self.test_owner is not None):
                return 'Stop the pump test before arming'
            if action in ('meth.arm', 'meth.test'):
                flags = (self.live('meth.fault_flags', 0x300) or 0) & ~METH_INFO_FLAGS
                if flags or mode == 'FAULT':
                    return meth_fault_reason(flags)
                tank = self.live('meth.tank_pct', 0x300)
                if tank is None or tank <= 10:
                    return 'Injection disabled: the tank level sensor reads LOW. Fill the tank or check the float switch'
            if action in METH_TUNE and not self.state.meth_tune.supported:
                return 'Water/meth firmware without pulse tuning: flash the current firmware'
            if action == 'meth.restart' and rolling(self.state):
                return 'Stop the car first'
            if action in ('meth.bench', 'meth.relearn') and self.live('meth.supply_v', 0x311) is None:
                return 'Needs the water/meth PCB with current firmware'
            if action == 'meth.bench':
                if mode != 'OFF': return 'Disarm water/meth first'
                if rolling(self.state): return 'Stop the car first: the bench test is for a parked car'
            if action in ('meth.test', 'meth.boost') and mode != 'OFF':
                return 'Disarm water/meth first'
            if action == 'meth.test':
                # Refused only when a speed reading says the car is moving: a missing GPS fix
                # must not block a test in the garage with the engine running.
                if rolling(self.state): return 'Stop the car first: the pump test is for a stationary car'
                if self.test_owner is not None: return 'A pump test is already active'
                if self.state.clock() - self.last_stop < 3: return 'Pump test cooldown (3 seconds)'
        elif action.startswith('knock.'):
            if self.live('knock.status_flags', 0x307) is None: return 'Knock controller is offline'
            if action in KNOCK_DETAIL and not self.state.knock_detail.supported:
                return 'Waiting for knock detail from the ESP32 water/meth controller'
        elif action == 'interior.light':
            if self.live('interior.upper.brightness', 0x503, 1) is None and self.live('interior.lower.brightness', 0x503, 1) is None:
                return 'Sensor gateway interior lights are offline'
        elif action.startswith('lighting.'):
            if self.live('lighting.brightness', 0x100) is None: return 'Taillight controller is offline'
            if action in PARKED_LIGHTING and not parked(self.state):
                return 'Park first: shows and overrides replace the turn signals'
            if action in ('lighting.setting', 'lighting.color', 'lighting.text', 'lighting.action') and not self.state.taillight.supported:
                return 'Taillight firmware without the settings extension'
            if action == 'lighting.setting' and value is not None and value >> 16 == SHOW_MODE_KEY and value & 0xFFFF and not parked(self.state):
                return 'Park first: shows and overrides replace the turn signals'
        return None

    def status(self):
        reasons = {name: self.reason(name, 1 if name == 'meth.arm' else None) for name in COMMANDS}
        reasons['meth.disarm'] = self.reason('meth.arm', 0)
        reasons['meth.bench_off'] = self.reason('meth.bench', 0)
        return {'reasons': reasons, 'pending': self.pending['action'] if self.pending else None,
                'knock_built_out': self.knock_built_out(),
                'interior': {'upper': self.interior[1], 'lower': self.interior[2]},
                'lighting_active': self.lighting_active,
                'test_active': self.test_owner is not None, 'last_result': self.last,
                'meth_config_conflict': self.conflict(), 'meth_remembered': self.meth_wanted,
                'meth_rearm': self.meth_rearm_note}

    def observe(self, can_id, data):
        pending = self.pending
        if not pending or pending['future'].done(): return
        # Match the acknowledgement from the board that received this command, even
        # when the PCB and the original combined prototype are also on the bus.
        if pending.get('identifier') == 0x316:
            if can_id in (0x301, 0x30A): return
            can_id = {0x316: 0x301, 0x317: 0x30A}.get(can_id, can_id)
        elif can_id in (0x316, 0x317):
            return
        if can_id == 0x301:
            pending['future'].set_result(('unknown', 'Another controller sent a command; outcome cannot be attributed'))
        elif can_id == 0x103 and len(data) == 8 and data[0] == 1 and pending['action'].startswith('lighting.') and data[1] == pending['code']:
            status = data[2]
            applied = int.from_bytes(data[4:6], 'big')
            if status == 0:
                pending['future'].set_result(('acknowledged', 'Taillights applied the change'))
            elif status == 3:
                pending['future'].set_result(('adjusted', f'Taillights limited the value to {applied}'))
            elif status == 4:
                pending['future'].set_result(('rejected', 'Taillights could not save to memory'))
            elif status == 5:
                pending['future'].set_result(('rejected', 'That profile slot is empty'))
            else:
                pending['future'].set_result(('rejected', 'Taillights rejected the command: ' + ('unsupported' if status == 1 else 'invalid')))
        elif can_id == 0x30F and len(data) == 8 and data[0] == 1 and pending['action'] in METH_TUNE and data[1] == pending['code']:
            # Unlike 0x30A these name the setting, so they cannot be confused with a late reply.
            status, applied = data[2], int.from_bytes(data[4:6], 'big')
            if pending['action'] == 'meth.setting' and data[3] != pending['value'] >> 16:
                return
            if status == 0:
                pending['future'].set_result(('acknowledged', 'Water/meth controller applied the change'))
            elif status == 3:
                pending['future'].set_result(('adjusted', f'Water/meth controller limited the value to {applied}'))
            else:
                pending['future'].set_result(('rejected', 'Water/meth controller rejected the command: ' + ('unsupported' if status == 1 else 'invalid')))
        elif can_id == 0x304 and pending['action'].startswith('meth.'):
            pending['future'].set_result(('unknown', 'CCM meth settings may override this command'))
        elif can_id == 0x30A and len(data) == 4 and data[3] == 2 and data[0] == pending['code']:
            status, applied = data[1], data[2]
            if status == 0 and applied == pending['value']:
                pending['future'].set_result(('acknowledged', f'Controller accepted {LABELS[pending["action"]]}'))
            elif status == 3:
                rejected = pending['action'] in ('meth.test', 'meth.bench') and applied == 0
                pending['future'].set_result(('rejected' if rejected else 'adjusted', f'Controller applied value {applied}' + ('; test refused' if rejected else ' (clamped)')))
            elif status in (1, 2):
                pending['future'].set_result(('rejected', 'Controller rejected command: ' + ('unsupported' if status == 1 else 'invalid length')))
            elif status == 4:
                pending['future'].set_result(('rejected', 'The water/meth controller is busy: the pump is running. Try again parked'))
            elif status != 0:
                pending['future'].set_result(('unknown', f'Unknown acknowledgement status {status}'))

    async def execute(self, action, value=None, owner=None):
        if action not in COMMANDS: raise ValueError('Unknown control action')
        if action == 'meth.test' and owner is None: raise ValueError('Pump test requires a connected control session')
        identifier, code, low, high, ack = COMMANDS[action]
        if action.startswith('knock.') and 0x314 in self.state.frames:
            identifier = 0x316
        if action == 'lighting.text':
            pass  # Validated below; sent as 6-character chunks.
        elif low is None:
            if value is not None: raise ValueError('This command has no value')
        elif type(value) is not int or not low <= value <= high:
            raise ValueError(f'Value must be an integer from {low} to {high}')
        if action == 'lighting.text':
            if not isinstance(value, str) or len(value) > 63 or any(not 0x20 <= ord(c) <= 0x7E for c in value):
                raise ValueError('Show text must be up to 63 plain characters')
        elif action in ('lighting.setting', 'lighting.color', 'lighting.action'):
            self.validate_setting(action, value)
        elif action == 'meth.setting':
            key, number = value >> 16, value & 0xFFFF
            if key not in methtune.SETTINGS:
                raise ValueError('Unknown water/meth setting')
            name, low, high, _ = methtune.SETTINGS[key]
            if not low <= number <= high:
                raise ValueError(f'{name} must be {low} to {high}')
            if name in methtune.DUTY_NAMES and self.state.meth_tune.complete() and name not in self.state.meth_tune.values:
                raise ValueError('This water/meth controller has no pump duty setting')
        if action == 'lighting.override' and (value >> 4 > 6 or value & 15 > 6):
            raise ValueError('Override sides must each be a light state from 0 to 6')
        if action == 'lighting.custom' and not self.valid_custom(value):
            raise ValueError('Unknown custom animation')
        stop = action in ('meth.stop', 'lighting.clear') or (action in ('meth.arm', 'meth.bench') and value == 0)
        reason = self.reason(action, value)
        if reason: raise ValueError(reason)
        now = self.state.clock()
        if not stop and now < self.quiet_until.get(code, 0):
            raise ValueError('Waiting for late controller replies; try again shortly')
        if not stop and now - self.last_send < .25:
            raise ValueError('Please wait before sending another command')
        if stop:
            if self.pending and not self.pending['future'].done():
                self.pending['future'].set_result(('unknown', 'Superseded by stop/disarm'))
            self.test_owner = None
            self.last_stop = now
        if action == 'meth.arm' and owner != 'auto':
            await self.remember_meth(value == 1)   # The driver's choice, kept across starts
        payload = self.payload(action, code, value)
        # Firmware with the settings extension acknowledges every 0x101 command on 0x103.
        ack = ack or (identifier == 0x101 and self.state.taillight.supported)
        future = asyncio.get_running_loop().create_future()
        # The bench test acknowledges the pump % it runs at: full for a prime.
        expected = (100 if value & 2 else value >> 8) if action == 'meth.bench' else value or 0
        pending = {'future': future, 'code': code, 'value': expected, 'action': action, 'identifier': identifier}
        self.pending = pending
        self.last_send = now
        if action == 'meth.test':
            self.test_owner = owner
            self.test_deadline = now + 3
            if self.watchdog is None or self.watchdog.done():
                self.watchdog = asyncio.create_task(self.guard_test())
        try:
            if action == 'lighting.text':
                chunks = [value[i:i + 6] for i in range(0, len(value), 6)] or ['']
                if len(chunks[-1]) == 6:
                    chunks.append('')  # A short final chunk marks the end of the text.
                for offset, chunk in enumerate(chunks):
                    await self.sender(identifier, bytes([code, offset * 6]) + chunk.encode('ascii'))
            else:
                await self.sender(identifier, payload)
            if ack:
                try:
                    status, message = await asyncio.wait_for(future, 1.5)
                except TimeoutError:
                    status, message = 'unknown', 'No controller acknowledgement; check live telemetry'
                if identifier in (0x301, 0x316) and action not in METH_TUNE:
                    # Late 0x30A replies are only matched by command byte. Taillight and
                    # water/meth tuning acknowledgements name their setting on their own
                    # ID, so settings can change quickly (for example while dragging a slider).
                    self.quiet_until[code] = self.state.clock() + 1.5
            else:
                status, message = 'sent', 'Sent; this controller has no command acknowledgement. Check live telemetry.'
            if self.conflict() and stop:
                message += ' CCM settings can re-arm the module until control ownership is transferred.'
            result = {'action': action, 'status': status, 'message': message}
            self.last = result
            # A missing ACK does not prove the test failed to start. Send STOP.
            if action == 'meth.test' and status != 'acknowledged':
                await self.stop_test('Pump test stopped after an unconfirmed request')
            if action == 'interior.light':
                channels = (1, 2) if value >> 32 == 0 else (value >> 32,)
                for channel in channels:
                    self.interior[channel] = [(value >> 24) & 0xFF, (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF]
                self.interior_sent = self.state.clock()
                if self.interior_path:
                    await asyncio.to_thread(atomic_write, self.interior_path, {str(k): v for k, v in self.interior.items()})
            if action in PARKED_LIGHTING:
                self.lighting_active = True
            elif action in ('lighting.clear', 'lighting.mode'):
                self.lighting_active = False
            return result
        except (OSError, TimeoutError) as exc:
            self.last = {'action': action, 'status': 'unknown', 'message': f'Transmission failed; outcome unknown: {exc}'}
            if action == 'meth.test': await self.stop_test('Pump test transmission failed')
            return self.last
        finally:
            if self.pending is pending: self.pending = None

    @staticmethod
    def validate_setting(action, value):
        if type(value) is not int or value < 0:
            raise ValueError('Invalid taillight setting value')
        if action == 'lighting.setting':
            key, number = value >> 16, value & 0xFFFF
            if key not in SETTINGS:
                raise ValueError('Unknown taillight setting')
            _, low, high = SETTINGS[key]
            if not low <= number <= high:
                raise ValueError(f'{SETTINGS[key][0]} must be {low} to {high}')
        elif action == 'lighting.color' and value >> 24 >= len(COLORS):
            raise ValueError('Unknown taillight color')
        elif action == 'lighting.action':
            kind, argument = value >> 8, value & 0xFF
            if kind > 6 or (kind >= 4 and argument >= PROFILE_COUNT) or (kind < 4 and argument):
                raise ValueError('Invalid taillight settings action')

    @staticmethod
    def valid_custom(value):
        if type(value) is not int: return False
        kind = value >> 16
        if kind == CUSTOM_SCROLL_TWO:
            return all(0x20 <= c <= 0x7E for c in ((value >> 8) & 0xFF, value & 0xFF))
        return kind == 0 and value in (CUSTOM_BRAKE_CHECK, CUSTOM_FLASH_AMBER)

    @staticmethod
    def payload(action, code, value):
        if action == 'lighting.mode': return bytes([code, value, 0])  # Show option unused for STOCK/SEQUENTIAL.
        if action == 'lighting.show': return bytes([code, 2, value])
        if action == 'lighting.demo': return bytes([code, 3, 0])
        if action == 'lighting.override': return bytes([code, value >> 4, value & 15])
        if action == 'interior.light': return bytes([value >> 32, (value >> 24) & 0xFF, (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF, 1])
        if action in ('lighting.setting', 'meth.setting'): return bytes([code, value >> 16, (value >> 8) & 0xFF, value & 0xFF])
        if action == 'meth.bench': return bytes([code, value >> 8, value & 0xFF])
        if action == 'lighting.color': return bytes([code, value >> 24, (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF])
        if action == 'lighting.action': return bytes([code, value >> 8, value & 0xFF])
        if action == 'lighting.text': return b''
        if action == 'lighting.custom':
            if value >> 16 == CUSTOM_SCROLL_TWO:
                return bytes([code, CUSTOM_SCROLL_TWO, 0, 0, (value >> 8) & 0xFF, value & 0xFF])
            if value == CUSTOM_FLASH_AMBER:
                return bytes([code, CUSTOM_FLASH_AMBER, 0, 0, 3, 150])  # Three flashes, 150 ms apart.
            return bytes([code, value, 0, 0, 0, 0])
        return bytes([code]) if value is None else bytes([code, value])

    def start(self):
        if self.lighting_guard is None or self.lighting_guard.done():
            self.lighting_guard = asyncio.create_task(self.guard_lighting())

    async def guard_lighting(self):
        """Send 'clear' once the car is moving with a show/override/custom active.

        Covers shows started here and from the taillights' own Wi-Fi page (reported as
        SHOW/CUSTOM). Brake and reverse are protected by the taillight firmware itself.
        """
        jobs = (('taillight guard', self.check_lighting), ('taillight settings sync', self.sync_taillight),
                ('water/meth settings sync', self.sync_meth_tune), ('intake temperature to water/meth', self.send_intake_temp),
                ('interior lights refresh', self.refresh_interior), ('water/meth re-arm', self.keep_meth_armed),
                ('water/meth black box answer', self.answer_black_box))
        while not self.closing:
            await asyncio.sleep(.25)
            for name, job in jobs:
                # One job failing must not stop the others (the brake-safe taillight guard first).
                try:
                    await job()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    self.state.fault(name, error)

    async def keep_meth_armed(self):
        """Arm the water/meth controller again when it is heard disarmed and the driver last
        chose Arm. The controller starts disarmed after a power-on (fail safe) and nothing else
        on the bus arms it: the comfort module's gateway build sends no 0x304. So after every
        key-on it would sit disarmed until Arm was pressed again. Disarm is
        remembered the same way, and every rule that applies to the Arm button applies here."""
        mode = self.live('meth.state', 0x300)
        now = self.state.clock()
        if mode is None:
            self.meth_heard_since = None
            return
        if self.meth_heard_since is None:
            self.meth_heard_since = now
        if (not self.meth_wanted or mode != 'OFF' or now - self.meth_heard_since < METH_REARM_SETTLE_S
                or now - self.meth_rearm_at < METH_REARM_RETRY_S):
            return
        self.meth_rearm_at = now
        reason = self.reason('meth.arm', 1)
        if reason:
            self.meth_rearm_note = f'Not armed again yet: {reason}'
            return
        try:
            result = await self.execute('meth.arm', 1, owner='auto')
            self.meth_rearm_note = 'Armed again after the controller started' if result['status'] != 'error' else result['message']
        except ValueError as error:
            self.meth_rearm_note = f'Not armed again yet: {error}'

    async def refresh_interior(self):
        """Keep lit interior channels alive; the gateway expires them after 5 s of silence."""
        now = self.state.clock()
        if (self.state.mode != 'socketcan' or not self.sender or not self.state.connected
                or self.pending or now - self.interior_sent < INTERIOR_REFRESH):
            return
        self.interior_sent = now
        for channel, (red, green, blue, brightness) in self.interior.items():
            if brightness:
                try:
                    await self.sender(0x502, bytes([channel, red, green, blue, brightness, 1]))
                except (OSError, TimeoutError):
                    return

    async def sync_taillight(self):
        """Ask for a full settings report whenever the controller's revision moved."""
        mirror = self.state.taillight
        if (self.state.mode != 'socketcan' or not self.sender or not self.state.connected
                or self.pending or not mirror.needs_report()):
            return
        mirror.requested()
        try:
            await self.sender(0x101, bytes([0x09, 3, 0]))
        except (OSError, TimeoutError):
            pass

    async def answer_black_box(self):
        """Tell the ESP32 water/meth board its black box arrived, so it stops sending it (blackbox.py)."""
        box = getattr(self.state, 'meth_black_box', None)
        if box:
            await box.answer()

    async def sync_meth_tune(self):
        """Ask the water/meth controller for its settings whenever its revision moved."""
        mirror = self.state.meth_tune
        if (self.state.mode != 'socketcan' or not self.sender or not self.state.connected
                or self.pending or not mirror.needs_report()):
            return
        mirror.requested()
        try:
            await self.sender(0x301, bytes([0x11, 3]))
        except (OSError, TimeoutError):
            pass

    def ecu_intake_c(self):
        """The ECU's own intake air temperature while its broadcast is fresh."""
        now = self.state.clock()
        fresh = [sample for (name, _), sample in self.state.samples.items()
                 if name == 'ecu.iat_c' and sample['quality'] == 'live' and 0 <= now - sample['seen'] <= ECU_TIMEOUT]
        return max(fresh, key=lambda sample: sample['seen'])['value'] if fresh else None

    async def send_intake_temp(self):
        """Forward the ECU's intake temperature to the water/meth controller (0x301 command 0x12).

        The controller uses it for its temperature features until its own sensor before
        the nozzle is fitted. Live data: sent about four times a second, never acknowledged.
        """
        intake = self.ecu_intake_c()
        if (self.state.mode != 'socketcan' or not self.sender or not self.state.connected
                or not self.state.meth_tune.supported or intake is None):
            return
        tenths = max(-32768, min(32767, round(intake * 10)))
        try:
            await self.sender(0x301, bytes([0x12]) + tenths.to_bytes(2, 'big', signed=True))
        except (OSError, TimeoutError):
            pass

    async def check_lighting(self):
        sides = [self.live(f'lighting.{side}_state', 0x100, 1) for side in ('left', 'right')]
        active = self.lighting_active or any(s in ('SHOW', 'CUSTOM') for s in sides)
        if not active or not moving(self.state):
            self.lighting_moving_since = None
            return
        now = self.state.clock()
        if self.lighting_moving_since is None:
            self.lighting_moving_since = now
        if now - self.lighting_moving_since < 1 or now - self.lighting_reset_at < 2:
            return
        self.lighting_reset_at = now
        try:
            if self.state.mode != 'socketcan' or not self.sender or not self.state.connected:
                raise OSError('CAN disconnected')
            await self.sender(0x101, bytes([0x03]))
            self.lighting_active = False
            self.last = {'action': 'lighting.clear', 'status': 'sent', 'message': 'Vehicle moving: taillight show/override cleared so turn signals work'}
        except (OSError, TimeoutError):
            self.last = {'action': 'lighting.clear', 'status': 'unknown', 'message': 'Vehicle moving but the taillight clear could not be sent'}

    async def stop_test(self, reason):
        if self.test_owner is None: return
        self.test_owner = None
        self.last_stop = self.state.clock()
        try:
            if not self.sender or not self.state.connected: raise OSError('CAN disconnected')
            await self.sender(0x301, b'\x03')
            self.last = {'action': 'meth.stop', 'status': 'sent', 'message': reason + '; stop sent, check live pump duty'}
        except (OSError, TimeoutError):
            self.last = {'action': 'meth.stop', 'status': 'unknown', 'message': reason + '; stop could not be sent; controller timeout applies'}

    async def guard_test(self):
        while self.test_owner is not None:
            if (self.state.clock() >= self.test_deadline or not self.state.connected or
                    self.live('meth.state', 0x300) is None or
                    (self.live('meth.fault_flags', 0x300) or 0) & ~METH_INFO_FLAGS or self.conflict() or rolling(self.state)):
                await self.stop_test('Pump test ended')
                return
            await asyncio.sleep(.1)

    async def release(self, owner):
        if self.test_owner is owner: await self.stop_test('Control page disconnected')

    async def close(self):
        self.closing = True
        if self.lighting_guard:
            self.lighting_guard.cancel()
            await asyncio.gather(self.lighting_guard, return_exceptions=True)
        await self.stop_test('Dashboard shutting down')
        if self.watchdog:
            self.watchdog.cancel()
            await asyncio.gather(self.watchdog, return_exceptions=True)
