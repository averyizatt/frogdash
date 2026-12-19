"""Monotonic freshness, bounded diagnostics, and source arbitration."""
from collections import OrderedDict, deque
import sys
import time
import traceback

from .protocol import ANALOG_BITS, EVENT_IDS, TIMEOUTS, decode, has_module, is_ecu, timeout
from .alerts import ecu_off_without_gps_motion
from .controls import Controls
from .taillight import TaillightSettings
from .methtune import MethTune
from .knockview import KnockDetail
from .blackbox import ID as BLACK_BOX_ID, BlackBox
from .fitted import FittedSensors
from .fuel import FuelGauge
from .parking import parked
from .race import Race
from .driving import Driving
from .trip import Trip
from .operations import Operations
from .backlight import Backlight
from .wheel import SteeringWheel
from .runtime import EngineRuntime
from .nav import Navigator
from .tune import Tune
from .wintune import WinTune

ALIASES = {
    "engine.rpm": ("ecu.rpm", "tach.rpm", "gateway.rpm"),
    "engine.coolant_c": ("ecu.coolant_c",),
    "engine.afr": ("ecu.afr",),
    "engine.ego_correction_pct": ("ecu.ego_correction_pct",),
    "vehicle.battery_v": ("ecu.battery_v",),
}
UNAVAILABLE = ("vehicle.fuel_pct", "lighting.highbeam", "lighting.parking_brake", "engine.oil_temp_c")

# Readings the dash shows in one form that some ECUs send in another, and readings the
# owner's modules give that other ECUs broadcast themselves. Each is filled from the ECU
# only when it has no live value of its own, so a car whose modules or ECU send it keeps
# exactly what it had. (dash value, ECU value, conversion)
STOICH_AFR = 14.7   # petrol: the AFR gauge's scale, for an ECU that sends lambda
KPA_PER_PSI = 6.894757293168361
AFR_FROM_LAMBDA = (("ecu.afr", "ecu.lambda1"), ("ecu.afr2", "ecu.lambda2"), ("ecu.afr_target", "ecu.lambda_target"))
FROM_ECU = (("engine.oil_pressure_psi", "ecu.oil_pressure_kpa", lambda kpa: kpa / KPA_PER_PSI),
            ("engine.fuel_pressure_psi", "ecu.fuel_pressure_kpa", lambda kpa: kpa / KPA_PER_PSI),
            ("engine.oil_temp_c", "ecu.oil_temp_c", None),
            ("vehicle.fuel_pct", "ecu.fuel_level_pct", None),
            ("vehicle.speed_kph", "ecu.vehicle_speed_kph", None),
            # An ECU with a GPS of its own (gps.source "can" in the system profile).
            ("gps.latitude", "ecu.gps_latitude", None), ("gps.longitude", "ecu.gps_longitude", None),
            ("gps.track_deg", "ecu.gps_heading_deg", None))


def fill_from_ecu(values, pairs):
    """Put an ECU reading in for a dash value that has none live (see FROM_ECU)."""
    for target, source, convert in pairs:
        have, ecu = values.get(target), values.get(source)
        if ecu is None or (have and have["quality"] == "live") or (have and ecu["quality"] != "live"):
            continue
        value = ecu["value"]
        if convert and isinstance(value, (int, float)):
            value = convert(value)
        values[target] = {**ecu, "value": value, "from": source}


def file_name(path):
    return path.replace('\\', '/').rsplit('/', 1)[-1]


# Modules whose frames come several times a second: a longer silence is worth recording.
GAP_WATCH = {0x100: 'taillights', 0x300: 'water/meth', 0x500: 'sensor gateway', 0x313: 'engine sensors'}
HELD_FLAGS = ('meth.fault_flags', 'sensors.fault_flags')
FLAG_HOLD_S = 1.5


class State:
    def __init__(self, mode="socketcan", clock=time.monotonic, wall=time.time):
        self.clock, self.wall = clock, wall
        self.mode = mode
        self.connected = False
        self.status = "starting"
        self.samples = {}
        self.raw = OrderedDict()
        self.capture, self.capture_until = None, 0.0  # Timed raw capture for the CAN recorder tool.
        self.capture_saved = False
        self.recordings = None    # Folder the finished captures are kept in (server.py save_recording)
        self.frames = {}  # Per standard ID: count, first/last time, last payload and decode error.
        self.events = deque(maxlen=100)
        self.gaps = deque(maxlen=100)  # Modules that went quiet for a moment (a restart or a dropout)
        self.flag_since = {}  # (fault value name, bit) -> when the module first reported it
        self.fitted = FittedSensors()  # Which modules' analog inputs have a sensor on them (fitted.py)
        self.received = self.malformed = self.ignored = self.seq = 0
        self.tx_full = 0          # Sends that waited for room in can0's queue (adapters.send_frame)
        self.gps = None
        self.gps_recovery = None  # GpsRecovery when the USB GPS is in use.
        self.gps_aid = None       # GpsAid: the receiver's satellite data kept across power-offs (gpsaid.py).
        self.can_watch = None     # CanWatch: can0 reset when it stops receiving with the key on (canwatch.py).
        self.firmware = None  # Firmware: the modules' firmware over CAN (fwupdate.py).
        self.helpers = None  # Helpers: has the updater run this version's Pi setup (helpers.py).
        self.recorder = None
        self.eventlog = None  # EventLog: what went wrong and when, kept on the Pi (eventlog.py).
        self.github = None    # GitHubLink: reports to GitHub after updates, linked by a code (github_link.py).
        self.summary = None   # DriveSummary: this drive, shown at key-off during the shutdown countdown (summary.py).
        self.faults = {}      # Part of the dash -> the unexpected error it last raised (fault())
        self.camera = None
        self.dashcam = None
        self.terminal_enabled = False
        self.features = None      # Which screens to show (sysconfig.ui_features); None shows them all
        self.inputs = None        # Inputs: car signals from Pi pins, an ADS1115, any CAN frame or the ECU (inputs.py)
        self.obd = None           # obd2.Poller when the ECU profile is generic OBD-II: what to ask the car next
        self.paint = None
        self.imports = None
        self.race = Race(clock=clock, wall=wall)
        self.driving = Driving(self)
        self.trip = Trip(self)
        self.operations = Operations(self)
        self.backlight = Backlight()
        self.wheel = SteeringWheel(clock)
        self.health = None
        self.shutdown_history = None
        self.can_errors = {'frames': 0, 'bus_off': 0, 'restarts': 0}
        self.taillight = TaillightSettings(clock)
        self.meth_tune = MethTune(clock)
        self.knock_detail = KnockDetail(clock)
        self.meth_black_box = BlackBox(self)  # The ESP32 water/meth board's last ten seconds before a reset
        self.fuel_gauge = FuelGauge(clock)  # Display damping only: no sender, calibration or settings.
        self.runtime = EngineRuntime(self, enabled=mode == 'socketcan')
        self.tune = Tune(self)
        self.wintune = WinTune(self)   # Windows tuners in Wine, and USB sharing to a Windows PC (wintune.py)
        self.nav = Navigator(clock, wall)
        self.controls = Controls(self)

    def fault(self, name, error):
        """A part of the dash raised an unexpected error. It is kept (the event log and the
        diagnostics show it, with where it happened), printed once to the journal, and
        everything else carries on."""
        if isinstance(error, str):   # Already words (an error the screen reported)
            text = error[:200]
        else:
            where = traceback.extract_tb(error.__traceback__)[-1] if error.__traceback__ else None
            text = f'{type(error).__name__}: {error}'[:200] + (f' ({file_name(where.filename)}:{where.lineno})' if where else '')
        if self.faults.get(name) != text:
            print(f'frogdash: {name} failed: {text}', file=sys.stderr, flush=True)
        if name not in self.faults and len(self.faults) >= 40:
            self.faults.pop(next(iter(self.faults)))   # Bounded: the oldest goes
        self.faults[name] = text

    def guarded(self, name, function, default=None):
        """One part of the snapshot. If it fails, it is left out (default) and recorded, so the
        screen, the recorder and the alerts, which all read the snapshot, keep going."""
        try:
            return function()
        except Exception as error:
            self.fault(name, error)
            return default

    def ingest(self, can_id, data, extended=False, remote=False, error=False):
        now, stamp = self.clock(), int(self.wall() * 1000)
        self.received += 1
        if error:
            self.can_errors['frames'] += 1
            self.can_errors['bus_off'] += bool(can_id & 0x40)
            self.can_errors['restarts'] += bool(can_id & 0x100)
        raw_key = f"{'err' if error else 'ext' if extended else 'std'}:{can_id:X}"
        self.raw[raw_key] = {"id": can_id, "data": data.hex().upper(), "dlc": len(data),
                             "extended": extended, "remote": remote, "error": error,
                             "timestamp_ms": stamp}
        self.raw.move_to_end(raw_key)
        while len(self.raw) > 256:
            self.raw.popitem(last=False)
        if self.capture is not None and now <= self.capture_until and len(self.capture) < 200000:
            self.capture.append(f"({stamp / 1000:.6f}) can0 {can_id:0{8 if extended else 3}X}#{'R' if remote else data.hex().upper()}")
        if self.obd and not (remote or error) and is_ecu(can_id, extended):
            self.obd.seen(data)
        if self.inputs and self.inputs.by_id and not (remote or error):
            self.guarded('car signals', lambda: self.inputs.ingest(can_id, data))
        # A 29-bit frame is read only when it is the ECU's (an ECU profile with 29-bit IDs).
        if remote or error or (extended and not is_ecu(can_id, True)):
            self.ignored += 1
            return
        if can_id in self.frames or len(self.frames) < 512:
            entry = self.frames.setdefault(can_id, {'count': 0, 'first': now, 'error': None, 'error_at': None})
            # A module that restarts goes quiet for a second or two, then reports from scratch.
            if can_id in GAP_WATCH and has_module(GAP_WATCH[can_id]) and not extended and not is_ecu(can_id) and 'seen' in entry and self.connected and now - entry['seen'] > max(1.0, 2 * TIMEOUTS[can_id]) \
                    and not (self.firmware and GAP_WATCH[can_id] in self.firmware.quiet()):   # Quiet while it is updated
                self.gaps.append({'id': can_id, 'module': GAP_WATCH[can_id], 'seconds': round(now - entry['seen'], 1), 't': self.wall()})
            entry.update(count=entry['count'] + 1, seen=now, data=data.hex().upper())
        try:
            signals = decode(can_id, data, extended)
        except ValueError as exc:
            self.malformed += 1
            if can_id in self.frames:
                self.frames[can_id].update(error=str(exc), error_at=now)
            if can_id in (0x205, 0x501) and not extended and not is_ecu(can_id):
                self.wheel.reset()
            self.status = str(exc)
            for (name, source), sample in self.samples.items():
                if source == can_id:
                    sample["quality"] = "fault"
            return
        for name in HELD_FLAGS:
            if name in signals and isinstance(signals[name].value, int):
                for bit in range(16):
                    if signals[name].value >> bit & 1:
                        self.flag_since.setdefault((name, bit), now)
                    else:
                        self.flag_since.pop((name, bit), None)
        if "sensors.fault_flags" in signals and isinstance(signals["sensors.fault_flags"].value, int):
            self.fitted.observe(signals["sensors.fault_flags"].value, now, 0xFFFC if 0x313 in self.frames else 0xFFFF)
        if can_id == 0x313 and 'pressure_node.oil_psi' in signals:
            flags = sum(1 << bit for bit, key in enumerate(('pressure_node.oil_psi', 'pressure_node.fuel_psi'))
                        if signals[key].quality != 'live')
            self.fitted.observe(flags, now, 3)
        for name, signal in signals.items():
            self.samples[name, can_id] = {"value": signal.value, "quality": signal.quality,
                                         "source_id": can_id, "timestamp_ms": stamp,
                                         "seen": now}
        battery = signals.get("ecu.battery_v")
        if battery is not None and battery.quality == "live" and isinstance(battery.value, (int, float)):
            self.meth_black_box.battery(now, battery.value)
        if extended or is_ecu(can_id):
            return   # The engine computer's frame (its profile may use IDs of modules this car does not have)
        if can_id == 0x205 and self.mode == "socketcan" and self.connected:
            self.wheel.observe(data)
        elif can_id == 0x501 and self.mode == "socketcan" and self.connected:
            self.wheel.observe_gateway(data)
        if can_id == 0x103:
            self.taillight.observe(data)
        elif can_id == 0x30F:
            self.meth_tune.observe(data)
        elif can_id == 0x31B or (can_id == 0x30E and 0x314 not in self.frames):
            self.knock_detail.observe(data)
        elif can_id == BLACK_BOX_ID:
            self.meth_black_box.observe(data)
        elif can_id == 0x300:
            self.meth_black_box.heartbeat(now)
        elif can_id == 0x681 and self.firmware:
            self.firmware.observe(data)
        self.controls.observe(can_id, data)
        if can_id in EVENT_IDS:
            self.events.append({"id": can_id, "timestamp_ms": stamp, "data": data.hex().upper(),
                                "values": {k: v.value for k, v in signals.items()}})

    def snapshot(self):
        now = self.clock()
        values = {}
        for (name, source), sample in self.samples.items():
            if name.startswith('knock.') and 0x314 in self.frames and source < 0x313:
                continue   # Never substitute the PCB's disabled knock state for the sensor node.
            value = {k: v for k, v in sample.items() if k != "seen"}
            age = now - sample["seen"]
            # Event/config replies describe history, not current fault state.
            limit = timeout(source)
            if source not in EVENT_IDS and (not self.connected or age > limit):
                value["quality"] = "stale"
            previous = values.get(name)
            if previous is None or (value["quality"] == "live", value["timestamp_ms"]) > (previous["quality"] == "live", previous["timestamp_ms"]):
                values[name] = value
        missing = {"value": None, "quality": "unavailable", "source_id": None, "timestamp_ms": None}
        # A fault bit is shown once it has lasted FLAG_HOLD_S: a module restarting or a glitch
        # on its sensor supply sets several for a moment, which flashed a row of warnings. The
        # controller acts on its faults itself; every blip is still in the event log ('raw').
        for name in HELD_FLAGS:
            sample = values.get(name)
            if sample and isinstance(sample.get("value"), int):
                shown = sum(1 << bit for bit in range(16) if sample["value"] >> bit & 1
                            and now - self.flag_since.get((name, bit), now) >= FLAG_HOLD_S)
                values[name] = {**sample, "value": shown, "raw": sample["value"]}
        faults = values.get("sensors.fault_flags", missing)
        not_fitted = []
        for name, bit in ANALOG_BITS.items():
            if name not in values or values[name]["quality"] != "live":
                continue
            if faults["quality"] != "live":
                values[name] = {**values[name], "quality": "unavailable" if faults["quality"] == "unavailable" else "stale"}
            elif faults["value"] & (1 << bit):
                # An input that has never read in range has no sensor on it (fitted.py): not a fault.
                if self.fitted.fitted(name):
                    values[name] = {**values[name], "quality": "fault"}
                else:
                    values[name] = {**values[name], "quality": "unavailable", "not_fitted": True}
                    not_fitted.append(name)
        # Direct pressure telemetry owns these gauges once the node has been heard. A stale
        # or invalid node stays stale/invalid; a PCB relay must not hide its sensor failure.
        if 0x313 in self.frames:
            for target, source in (('engine.oil_pressure_psi', 'pressure_node.oil_psi'),
                                   ('engine.fuel_pressure_psi', 'pressure_node.fuel_psi')):
                values[target] = dict(values.get(source, missing))
                if values[target]['quality'] == 'unavailable' and self.fitted.fitted(target):
                    values[target]['quality'] = 'fault'
        # Prefer ECU IAT only while its own frame is fresh.
        ecu_iat = values.get("ecu.iat_c")
        if ecu_iat and ecu_iat["quality"] == "live":
            values["engine.iat_c"] = dict(ecu_iat)
        fill_from_ecu(values, [(afr, lam, lambda v: v * STOICH_AFR) for afr, lam in AFR_FROM_LAMBDA])
        for target, sources in ALIASES.items():
            candidates = [values[s] for s in sources if s in values]
            chosen = next((v for v in candidates if v["quality"] == "live"), candidates[0] if candidates else missing)
            values[target] = dict(chosen)
        # The comfort heartbeat carries defaults and no battery validity bit;
        # keep that value diagnostic-only rather than treating it as measured.
        for name in UNAVAILABLE:
            if name != 'vehicle.fuel_pct' or name not in values:
                values[name] = dict(missing)
        fill_from_ecu(values, FROM_ECU)
        if self.inputs:
            values.update(self.guarded('car signals', lambda: self.inputs.values(values, int(self.wall() * 1000)), {}))
        # The gateway's fuel sender sits in a tank with no baffles: damp the slosh and ride
        # through brief dropouts (fuel.py). A separate fuel controller (0x204) filters its own.
        fuel = values.get('vehicle.fuel_pct')
        if fuel and fuel.get('source_id') == 0x500:
            values.update(self.guarded('fuel gauge', lambda: self.fuel_gauge.step(fuel, parked(self)), {}))
        if self.gps:
            # USB GPS is authoritative when configured; do not silently switch
            # to a different receiver on CAN when the USB receiver loses fix.
            values.update(self.guarded('GPS', self.gps.values, {}))
        boost = values.get("engine.boost_kpa")
        map_value, baro = values.get("ecu.map_kpa", missing), values.get("ecu.baro_kpa", missing)
        # Barometric pressure barely changes: keep the last reading so boost follows MAP alone.
        if baro["quality"] == "live":
            self.last_baro = baro
        elif map_value["quality"] == "live" and getattr(self, "last_baro", None):
            baro = {**self.last_baro, "quality": "live", "timestamp_ms": map_value["timestamp_ms"]}
        if map_value["quality"] == baro["quality"] == "live":
            values["engine.boost_kpa"] = {**map_value, "value": map_value["value"] - baro["value"],
                                          "timestamp_ms": min(map_value["timestamp_ms"], baro["timestamp_ms"])}
        elif boost and values.get("meth.fault_flags", missing)["quality"] == "live" and values["meth.fault_flags"]["value"] & 2:
            # The controller gets MAP from MicroSquirt. With the ECU off, show no
            # reading; raise the missing-data fault only once fresh GPS shows motion.
            quality = "unavailable" if ecu_off_without_gps_motion(values) else "fault"
            values["engine.boost_kpa"] = {**boost, "quality": quality}
        self.seq += 1
        # GPS when it has a fix; otherwise wheel speed and dead reckoning (nav.py).
        values.update(self.guarded('navigation', lambda: self.nav.step(self, values), {}))
        # Water/meth flow now and its share of estimated fuel flow (methtune.py).
        values.update(self.guarded('water/meth figures', lambda: self.meth_tune.derived(values, int(self.wall() * 1000)), {}))
        race = self.guarded('race timer', self.race.snapshot) or {'phase': 'idle', 'elapsed': None, 'distance_m': None,
                                                                   'lap_count': 0, 'best_lap': None, 'splits': {}}
        values.update(self.guarded('trip', self.trip.values, {}))
        values['dash.bookmark_id'] = {'value': self.driving.marker_seq, 'quality': 'live', 'source_id': None,
                                       'source': 'Drive review', 'timestamp_ms': int(self.wall() * 1000)}
        race_quality = 'fault' if race['phase'] == 'invalid' else 'unavailable' if race['phase'] == 'idle' else 'live'
        race_values = {'phase': race['phase'], 'elapsed_s': race['elapsed'], 'distance_m': race['distance_m'],
                       'lap_count': race['lap_count'], 'best_lap_s': race['best_lap'], **race['splits']}
        for key, value in race_values.items():
            values['race.' + key] = {'value': value, 'quality': 'live' if key == 'phase' else race_quality if value is not None else 'unavailable',
                                    'source_id': None, 'source': 'GPS timer', 'timestamp_ms': int(self.wall() * 1000)}
        modules = {}
        # The comfort module is live from its dashboard heartbeat or its sensor-gateway frames.
        for name, sources in (("taillights", (0x100,)), ("comfort", (0x200, 0x500, 0x501, 0x503)),
                              ("watermeth", (0x300,)), ("engine_sensors", (0x313,)),
                              ("knock", (0x314,) if 0x314 in self.frames else (0x307,))):
            if not has_module(name):
                continue   # Not in this car (system profile): no health to show or alert on
            matching = [v for v in values.values() if v["source_id"] in sources]
            modules[name] = "live" if any(v["quality"] == "live" for v in matching) else "stale" if matching else "unavailable"
        result = {"type": "state", "seq": self.seq, "timestamp_ms": int(self.wall() * 1000),
                "mode": self.mode, "values": values, "modules": modules, "features": self.features,
                "analog": {"fitted": sorted(self.fitted.seen), "not_fitted": not_fitted},
                "transport": {"connected": self.connected, "status": self.status,
                              "received": self.received, "malformed": self.malformed, "ignored": self.ignored,
                              "tx_full": self.tx_full},
                "runtime": self.guarded('engine runtime', self.runtime.snapshot), "nav": self.guarded('navigation', self.nav.snapshot),
                "tune": self.guarded('TunerStudio', self.tune.snapshot),
                "gaps": list(self.gaps),
                "summary": self.guarded('drive summary', self.summary.snapshot) if self.summary else None,
                "gps": self.guarded('GPS', self.gps_snapshot) if self.gps else None,
                "controls": self.guarded('controls', self.controls.status) or {'reasons': {}},
                "taillight": self.guarded('taillight settings', self.taillight.snapshot),
                "meth_tune": self.guarded('water/meth tuning', self.meth_tune.snapshot),
                "knock_detail": self.guarded('knock detail', self.knock_detail.snapshot), "meth_black_box": self.guarded('water/meth black box', self.meth_black_box.snapshot, None), "events": list(self.events), "race": race,
                "drive": self.guarded('drive alerts', self.driving.snapshot), "trip": self.guarded('trip', self.trip.snapshot),
                "operations": self.guarded('dash management', self.operations.status), "system": dict(self.health.status) if self.health else None,
                "can_errors": dict(self.can_errors),
                "can_watch": self.guarded('CAN watch', self.can_watch.snapshot) if self.can_watch else None,
                "firmware": self.guarded('module firmware', self.firmware.snapshot_shown) if self.firmware else None,
                "updating": sorted(self.guarded('module firmware', self.firmware.quiet) or ()) if self.firmware else [],
                "wheel": self.guarded('steering wheel', lambda: self.wheel.snapshot(self.connected and self.mode == "socketcan")),
                "recording": dict(self.recorder.status) if self.recorder else {"enabled": False, "state": "disabled"}}
        result["faults"] = dict(self.faults)   # Last, so a part that failed just now is in it
        return result

    def gps_snapshot(self):
        return {"status": self.gps.status, "diagnosis": self.gps.diagnosis(), "brief_losses": self.gps.brief_losses,
                "receiver_setup": self.gps.configure_note, "hardware": self.gps.hardware,
                "satellite_data": self.gps_aid.note if self.gps_aid else None,
                "recovery": self.gps_recovery.snapshot() if self.gps_recovery else None, "tx_status": self.gps.tx_status,
                "tx_count": self.gps.tx_count, "conflict": self.gps.conflict,
                "bad_reports": self.gps.bad_reports, "last_bad": self.gps.last_bad}
