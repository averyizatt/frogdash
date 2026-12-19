"""The Pi setup script, run for real against a stand-in system: nothing is typed over SSH.

systemctl, dpkg, apt-get, usermod, id, getent, chown, curl and git are small stand-ins that
record what was asked and keep their "installed" state in a folder, so the script's own
logic runs unchanged. The units, GPS helper and chrony file are the repository's own.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

from hardware.frogdash import sysconfig
from hardware.frogdash.helpers import stamp

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/frogdash_setup.sh'
SHELL = shutil.which('sh')
CAR_ARGS = '--interface can0 --gpsd --log-dir /var/lib/frogdash/logs --terminal'   # The car's options before profiles
UBLOX = 'usb-u-blox_AG_-_www.u-blox.com_u-blox_7_-_GPS_GNSS_Receiver-if00'
LAST = 'for a; do last=$a; done\n'
SHIMS = {
    # The time zone as the test says (zone file), else one chosen by hand: never the test machine's own.
    'timedatectl': 'case "$1" in show) cat "$FAKE_ZONE" 2>/dev/null || echo America/Denver;; set-timezone) echo "$2" > "$FAKE_ZONE";; esac\n',
    'systemctl': 'echo "$@" >> "$FAKE/systemctl.log"\n' + LAST +
                 'case "$1" in is-enabled) [ -f "$FROGDASH_UNITS/enabled-$last" ] || exit 1;;\n'
                 'enable) touch "$FROGDASH_UNITS/enabled-$last";; disable) rm -f "$FROGDASH_UNITS/enabled-$last";; esac\nexit 0\n',
    'dpkg': '[ -f "$FAKE/pkg-$2" ] || exit 1\necho "Status: install ok installed"\n',
    'apt-get': 'echo "$@" >> "$FAKE/apt.log"\n[ "$1" = install ] || exit 0\n[ -f "$FAKE/apt-fails" ] && exit 100\n'
               'for a; do case "$a" in -*|install) ;; *) touch "$FAKE/pkg-$a";; esac; done\n',
    'usermod': 'echo "$@" >> "$FAKE/usermod.log"\ntouch "$FAKE/dialout"\n',
    'id': 'if [ -f "$FAKE/dialout" ]; then echo "$2 video dialout"; else echo "$2 video"; fi\n',
    'getent': 'echo "$2:x:1000:1000::$FAKE_HOME:/bin/sh"\n',
    'chown': 'echo "$@" >> "$FAKE/chown.log"\n',
    # A file per published name (dl-<name>); the TunerStudio archive is "download". Anything else: 404.
    'curl': 'while [ $# -gt 0 ]; do case "$1" in -o) out=$2; shift;; *) url=$1;; esac; shift; done\n'
            'name=${url##*/}\nif [ -f "$FAKE/dl-$name" ]; then src="$FAKE/dl-$name"\n'
            'elif [ "$name" = ts.tar.gz ] && [ -f "$FAKE/download" ]; then src="$FAKE/download"\nelse exit 22\nfi\n'
            'cp "$src" "$out"\n',
    'git': '[ -f "$FAKE/internet" ] || exit 2\n',
    # Wi-Fi adapters as NetworkManager reports them: wlan0 built in, wlan1 on the dash cam.
    'nmcli': 'echo "$@" >> "$FAKE/nmcli.log"\ncase "$*" in\n'
             '*"-t -f NAME con show"*) echo dashcam;;\n'
             '*"connection.autoconnect con show dashcam"*) [ -f "$FAKE/dashcam-manual" ] && echo no || echo yes;;\n'
             '*"con modify dashcam connection.autoconnect no"*) touch "$FAKE/dashcam-manual";;\n'
             '*"connection.interface-name con show dashcam"*) [ -f "$FAKE/no-dashcam" ] || echo wlan1;;\n'
             '*"DEVICE,TYPE dev"*) [ -f "$FAKE/one-adapter" ] || echo wlan0:wifi; echo wlan1:wifi; echo eth0:ethernet;;\n'
             '*"WIFI-PROPERTIES.AP device show"*) [ -f "$FAKE/no-ap" ] && echo no || echo yes;;\nesac\n',
    # Stands in for tools/setup_hotspot.py, which only runs as root on the Pi.
    # The screen helper (tools/frogdash_screen.py) has its own tests; here it answers as on a Pi.
    'python3': 'echo "$@" >> "$FAKE/python.log"\ncase "$*" in *setup_hotspot.py*) mkdir -p "$FROGDASH_ETC/frogdash" && echo "{}" > "$FROGDASH_ETC/frogdash/hotspot.json";;\n'
               '*frogdash_screen.py*install*) if [ -f "$FAKE/screen-done" ]; then echo "ok: The screen gets exactly 1920 x 720, from start-up on"; '
               'else touch "$FAKE/screen-done"; echo "done: The screen gets exactly 1920 x 720, from start-up on. Takes effect at the next start"; fi;; esac\n',
    'sleep': 'exit 0\n',
    'groupadd': 'echo "$@" >> "$FAKE/groupadd.log"\n',
}


@unittest.skipUnless(SHELL, 'needs sh')
class SetupScriptTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        base = Path(self.folder.name)
        self.fake, self.state, self.units, self.etc, self.opt, self.serial = (base / n for n in ('fake', 'state', 'units', 'etc', 'opt', 'by-id'))
        bin_dir = base / 'bin'
        for folder in (self.fake / 'home', self.state, self.units / 'multi-user.target.wants', self.etc / 'default', self.etc / 'systemd', self.opt, self.serial, bin_dir, base / 'sys'):
            folder.mkdir(parents=True)
        for name, body in SHIMS.items():
            (bin_dir / name).write_text('#!/bin/sh\n' + body, newline='\n')
            (bin_dir / name).chmod(0o755)
        (self.state / 'tunerstudio-wanted').write_text('')   # Asked for under Tune (see the test without it)
        # A Pi as it is today: the update helper and the screen service by hand, gpsd on auto-detect.
        for name in ('frogdash-update.path', 'frogdash-update.service'):
            shutil.copy(ROOT / 'hardware/systemd' / name, self.units / name)
        (self.units / 'enabled-frogdash-update.path').write_text('')
        (self.units / 'enabled-e2scrub_reap.service').write_text('')   # On by default in Raspberry Pi OS
        (self.units / 'multi-user.target.wants/frogdash-console@foxbody.service').write_text('')
        self.gpsd = self.etc / 'default/gpsd'
        self.gpsd.write_text('DEVICES=""\nGPSD_OPTIONS=""\nUSBAUTO="true"\n', newline='\n')
        (self.serial / UBLOX).write_text('')
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            for name, text in (('TunerStudioMS/TunerStudio.sh', b'#!/bin/sh\n'), ('TunerStudioMS/TunerStudioMS.jar', b'jar')):
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text))
        self.archive = archive.getvalue()
        # A passwd line is split on colons, so the home folder is given without a drive letter's colon.
        home = (self.fake / 'home').as_posix()
        home = f'/{home[0].lower()}{home[2:]}' if home[1:2] == ':' else home
        self.env = {**os.environ, 'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'], 'FAKE': self.fake.as_posix(), 'FAKE_HOME': home,
                    'FROGDASH_REPO': ROOT.as_posix(), 'FROGDASH_STATE': self.state.as_posix(), 'FROGDASH_UNITS': self.units.as_posix(),
                    'FROGDASH_ETC': self.etc.as_posix(), 'FROGDASH_OPT': self.opt.as_posix(), 'FROGDASH_SERIAL_DIR': self.serial.as_posix(),
                    'FROGDASH_SYS': (base / 'sys').as_posix(), 'FROGDASH_TS_URL': 'https://example.invalid/ts.tar.gz',
                    'FROGDASH_TS_SHA': hashlib.sha256(self.archive).hexdigest()}
        # The dash's Python environment, with every package already there (one test makes one missing).
        venv = self.fake / 'venv-python'
        venv.write_text('#!/bin/sh\necho "$@" >> "$FAKE/venv.log"\n', newline='\n')
        venv.chmod(0o755)
        self.env['FROGDASH_VENV_PY'] = venv.as_posix()
        self.env['FROGDASH_LIB'] = (base / 'lib').as_posix()
        self.env['FROGDASH_CLOUD_DIR'] = (base / 'cloud').as_posix()   # Absent: no cloud-init (see its own test)
        self.env['FROGDASH_BOOT'] = (base / 'boot').as_posix()     # No boot files unless a test makes them
        # The profile is made and read by the real code (hardware/frogdash/sysconfig.py). The Pi as
        # the car's is before profiles: its options already in /etc/default/frogdash, so the
        # profile is made from the foxbody preset, and every step does what it did before.
        self.env['FROGDASH_SYS_PY'] = sys.executable
        (self.etc / 'default/frogdash').write_text(f'FROGDASH_ARGS="{CAR_ARGS}"\n', newline='\n')

    def tearDown(self):
        self.folder.cleanup()

    def run_setup(self, *args):
        done = subprocess.run([SHELL, SCRIPT.as_posix(), *args], env=self.env, capture_output=True, text=True, timeout=300)   # A busy Windows PC runs sh slowly
        status = json.loads((self.state / 'setup-status.json').read_text())
        return done.stdout.strip(), status, {s['name']: (s['result'], s['detail']) for s in status['steps']}

    def profile(self, preset='foxbody', **fields):
        """This Pi's system profile, as the dash's Setup would save it (key__sub=value)."""
        profile = sysconfig.validate(sysconfig.preset(preset))
        for key, value in fields.items():
            sysconfig.assignment(f"{key.replace('__', '.')}={json.dumps(value)}", profile)
        return sysconfig.write(profile, self.etc)

    def log(self, name):
        path = self.fake / name
        return path.read_text() if path.exists() else ''

    def test_a_python_package_the_new_version_adds_is_installed_and_the_dash_restarted(self):
        # The dash's environment, missing the package until pip has run.
        (self.fake / 'venv-python').write_text('#!/bin/sh\necho "$@" >> "$FAKE/venv.log"\n'
                        'case "$1" in -c) [ -f "$FAKE/installed" ] || echo "pyubx2==1.3.9";; -m) touch "$FAKE/installed";; esac\n', newline='\n')
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Python packages'], ('waiting', 'Needs the internet (next Update now): pyubx2 1.3.9'))
        said, status, steps = self.run_setup('online')
        self.assertEqual(steps['Python packages'], ('done', 'Installed: pyubx2 1.3.9'))
        self.assertIn('-m pip install --quiet --disable-pip-version-check --no-deps pyubx2==1.3.9', self.log('venv.log'))
        self.assertIn('restart frogdash.service', self.log('systemctl.log'))

    def test_utc_and_london_get_the_cars_time_zone_and_an_explicit_override_wins(self):
        zone = Path(self.folder.name) / 'zone'
        self.env['FAKE_ZONE'] = zone.as_posix()
        zone.write_text('Etc/UTC\n')                       # The car's card: the dash clock 7 hours ahead
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Time zone'], ('done', 'Set to America/Denver (was Etc/UTC)'))
        self.assertEqual(zone.read_text().strip(), 'America/Denver')
        zone.write_text('Europe/London\n')                 # The car's Imager setting.
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Time zone'], ('done', 'Set to America/Denver (was Europe/London)'))
        self.assertEqual(zone.read_text().strip(), 'America/Denver')
        self.assertIn('restart frogdash.service', self.log('systemctl.log'))
        self.env['FROGDASH_TIMEZONE'] = 'Europe/Berlin'
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Time zone'][0], 'done')
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Time zone'], ('ok', 'Europe/Berlin'))
        self.assertEqual(zone.read_text().strip(), 'Europe/Berlin')

    def test_the_can_board_spi_clock_is_raised_once_and_only_that(self):
        boot = Path(self.env['FROGDASH_BOOT']); boot.mkdir()
        before = ('dtparam=audio=on\n[all]\n# Frogdash MCP2515\ndtparam=spi=on\n'
                  'dtoverlay=mcp2515-can0,oscillator=12000000,interrupt=25,spimaxfrequency=1000000\n')
        (boot / 'config.txt').write_text(before, newline='\n')
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['CAN board: SPI speed'], ('done', '8 MHz from the next start (was 1 MHz)'))
        self.assertEqual((boot / 'config.txt').read_text(), before.replace('spimaxfrequency=1000000', 'spimaxfrequency=8000000'))
        self.assertEqual((boot / 'config.txt.before-frogdash-spi').read_text(), before)
        self.assertIn('Restart the Pi', said)
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['CAN board: SPI speed'], ('ok', '8 MHz'))
        # No CAN line, no step: the Pi without the board is left alone.
        (boot / 'config.txt').write_text('dtparam=audio=on\n', newline='\n')
        said, status, steps = self.run_setup('offline')
        self.assertNotIn('CAN board: SPI speed', steps)

    def test_cloud_init_the_network_wait_and_bluetooth_are_switched_off_at_start(self):
        # A Trixie card from Raspberry Pi Imager: cloud-init, the network wait and Bluetooth all on.
        cloud = Path(self.env['FROGDASH_CLOUD_DIR']); cloud.mkdir()
        for unit in ('NetworkManager-wait-online.service', 'bluetooth.service'):
            (self.units / f'enabled-{unit}').write_text('')
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Start-up: first-boot settings (cloud-init)'][0], 'done')
        self.assertTrue((cloud / 'cloud-init.disabled').is_file())
        self.assertEqual(steps['Start-up: network wait'][0], 'done')
        self.assertEqual(steps['Start-up: Bluetooth'][0], 'done')
        self.assertIn('disable NetworkManager-wait-online.service', self.log('systemctl.log'))
        self.assertIn('disable bluetooth.service', self.log('systemctl.log'))
        said, status, steps = self.run_setup('offline')
        for name in ('Start-up: first-boot settings (cloud-init)', 'Start-up: network wait', 'Start-up: Bluetooth'):
            self.assertEqual(steps[name], ('ok', 'Off'))

    def test_the_bootloader_update_check_is_switched_off_at_start(self):
        (self.units / 'enabled-rpi-eeprom-update.service').write_text('')     # On by default in Raspberry Pi OS
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Start-up: bootloader update check'][0], 'done')
        self.assertIn('disable rpi-eeprom-update.service', self.log('systemctl.log'))
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Start-up: bootloader update check'], ('ok', 'Off'))
        # The browser is read into memory early in boot from now on.
        self.assertTrue((self.units / 'frogdash-warm.service').is_file())
        self.assertIn('enable --now frogdash-warm.service', self.log('systemctl.log'))

    def test_the_terminal_gets_sudo_only_while_it_is_switched_on(self):
        self.profile(terminal=False)
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Dash options'], ('done', 'Off: --terminal. Now: --interface can0 --gpsd --log-dir /var/lib/frogdash/logs'))
        self.assertEqual(steps['Terminal with sudo'][0], 'ok')                  # Off: nothing installed
        self.assertFalse((self.units / 'frogdash-terminal.socket').exists())
        self.profile(terminal=True)                                             # Switched on in the dash's Setup
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Terminal with sudo'], ('done', 'Commands from the Terminal tab now run as foxbody, so sudo works'))
        for unit in ('frogdash-terminal.socket', 'frogdash-terminal@.service'):
            self.assertEqual((self.units / unit).read_bytes(), (ROOT / 'hardware/systemd' / unit).read_bytes())
        self.assertEqual((self.units / 'frogdash.service.d/terminal.conf').read_bytes(), (ROOT / 'config/terminal-service.conf').read_bytes())
        self.assertIn('--system --force frogdash-terminal', self.log('groupadd.log'))
        self.assertIn('enable --now frogdash-terminal.socket', self.log('systemctl.log'))
        self.assertTrue(self.log('systemctl.log').rstrip().endswith('restart frogdash.service'))   # Its new group
        self.assertEqual(self.run_setup('offline')[2]['Terminal with sudo'][0], 'ok')             # Nothing more to do
        self.profile(terminal=False)
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Terminal with sudo'], ('done', 'Off, as --terminal is no longer set'))
        self.assertFalse((self.units / 'frogdash.service.d/terminal.conf').exists())
        self.assertIn('disable --now frogdash-terminal.socket', self.log('systemctl.log'))

    def test_the_dash_options_come_from_the_system_profile(self):
        defaults = self.etc / 'default/frogdash'
        defaults.write_text('# Set by hand once\nFROGDASH_ARGS="--interface can0 --gpsd"\n', newline='\n')
        said, status, steps = self.run_setup('offline')
        # The car's Pi before profiles: one is made from its preset, with the options it runs.
        self.assertEqual(steps['System profile'], ('done', 'Made from the foxbody preset'))
        self.assertEqual(json.loads((self.etc / 'frogdash/system.json').read_text())['preset'], 'foxbody')
        self.assertEqual(steps['Dash options'], ('done', f'On: --log-dir --terminal. Now: {CAR_ARGS}'))
        self.assertEqual(defaults.read_text(), f'# Set by hand once\nFROGDASH_ARGS="{CAR_ARGS}"\n')
        self.assertEqual((self.etc / 'default/frogdash.before-options').read_text(), '# Set by hand once\nFROGDASH_ARGS="--interface can0 --gpsd"\n')
        self.assertIn(f'options(sys.argv[1:]) {CAR_ARGS}', self.log('venv.log'))
        self.assertEqual(steps['Terminal with sudo'][0], 'done')       # Read from the file just written
        self.assertIn('restart frogdash.service', self.log('systemctl.log'))
        said, status, steps = self.run_setup('offline')
        self.assertEqual((steps['System profile'], steps['Dash options']), (('ok', 'Preset foxbody'), ('ok', CAR_ARGS)))
        # Options the dash would refuse are not used: it keeps running with what it had.
        (self.fake / 'venv-python').write_text('#!/bin/sh\necho "$@" >> "$FAKE/venv.log"\n'
                        'case "$*" in *--bogus*) echo "-c: error: unrecognized arguments: --bogus" >&2; exit 2;; esac\n', newline='\n')
        self.profile(extra_args=['--bogus'])
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['Dash options'], ('failed', 'Not used, the dash would refuse them: unrecognized arguments: --bogus'))
        self.assertIn(f'{CAR_ARGS}"', defaults.read_text())
        # A damaged profile is not used: the last good values are, and System check says why.
        (self.etc / 'frogdash/system.json').write_text('{"preset": "foxbody", "gps": "yes"}')
        said, status, steps = self.run_setup('offline')
        self.assertEqual(steps['System profile'][0], 'failed')
        self.assertIn('the last good values are used', steps['System profile'][1])
        self.assertIn(f'{CAR_ARGS}"', defaults.read_text())

    def test_the_presets_options_are_ones_the_dash_takes(self):
        try:
            from hardware.frogdash.server import options
        except ImportError as exc:     # pragma: no cover (CI has the dash's packages)
            self.skipTest(f'needs the dash packages: {exc}')
        for name in sysconfig.preset_names():
            args, parser = options(sysconfig.to_args(sysconfig.validate(sysconfig.preset(name))).split())
            self.assertEqual(args.interface, 'can0', name)
            self.assertTrue(args.log_dir, name)

    def test_a_new_car_on_the_generic_preset_gets_only_what_it_has(self):
        # A fresh install: no options before, so the profile comes from the generic preset (in a
        # real install, tools/frogdash_install.sh writes it first). A CAN board, nothing else.
        (self.etc / 'default/frogdash').unlink()
        boot = Path(self.env['FROGDASH_BOOT']); boot.mkdir()
        (boot / 'config.txt').write_text('dtparam=audio=on\n', newline='\n')
        zone = Path(self.folder.name) / 'zone'
        self.env['FAKE_ZONE'] = zone.as_posix()
        zone.write_text('Europe/Berlin\n')
        said, status, steps = self.run_setup('online')
        self.assertEqual(steps['System profile'], ('done', 'Made from the generic preset'))
        self.assertEqual(steps['Dash options'], ('done', 'On: --interface --log-dir --no-engine-runtime. Now: '
                                                         '--interface can0 --log-dir /var/lib/frogdash/logs --no-engine-runtime'))
        for name in ('GPS service', 'Clock from GPS'):
            self.assertEqual(steps[name], ('skipped', 'No GPS in this car (system profile)'), name)
        for name in ('Gateway firmware file', 'Taillight firmware file', 'Water/meth firmware file', 'Water/meth PCB firmware file',
                     'Engine sensors firmware file'):
            self.assertEqual(steps[name], ('skipped', 'Not in this car (system profile)'), name)
        self.assertEqual(steps['Screen and start-up'][0], 'skipped')
        self.assertNotIn('frogdash_screen.py', self.log('python.log'))
        self.assertEqual(steps['Time zone'][0], 'ok')
        self.assertEqual(zone.read_text().strip(), 'Europe/Berlin')                 # Its own, until chosen
        self.assertIn('--ssid Frogdash', self.log('python.log'))
        self.assertEqual(steps['CAN board'], ('done', 'Added: 12 MHz crystal, interrupt GPIO 25, from the next start'))
        self.assertTrue((boot / 'config.txt').read_text().endswith(
            '[all]\n# Frogdash MCP2515 (12000000 Hz crystal, interrupt GPIO 25)\ndtparam=spi=on\n'
            'dtoverlay=mcp2515-can0,oscillator=12000000,interrupt=25,spimaxfrequency=8000000\n'))
        self.assertNotEqual(steps['Terminal with sudo'][0], 'done')
        self.assertIn('Restart the Pi', said)
        said, status, steps = self.run_setup('online')
        self.assertNotIn('CAN board', steps)                         # Once there, the line is the SPI step's
        self.assertEqual(steps['CAN board: SPI speed'], ('ok', '8 MHz'))

    def test_first_run_without_internet_does_all_it_can_and_names_what_waits(self):
        said, status, steps = self.run_setup('offline')
        self.assertEqual((status['stamp'], status['running']), (stamp(SCRIPT), False))   # The dash recognises this run.
        self.assertEqual(steps['Dash helpers'], ('done', 'Installed: canreset config gps screen tuning update-cancel wifi autoreport netkeeper screen-boot guard rescue warm'))
        for unit in ('frogdash-canreset.path', 'frogdash-canreset.service', 'frogdash-gps.path', 'frogdash-gps.service', 'frogdash-wifi.path', 'frogdash-wifi.service', 'frogdash-netkeeper.service',
                     'frogdash-screen.path', 'frogdash-screen.service', 'frogdash-screen-boot.service'):
            self.assertTrue((self.units / unit).is_file(), unit)
        self.assertIn('enable --now frogdash-gps.path', self.log('systemctl.log'))
        self.assertIn('enable --now frogdash-netkeeper.service', self.log('systemctl.log'))
        self.assertFalse((self.units / 'frogdash-netkeeper.path').exists())
        # Updates install the fixed mode and explain that it takes effect on reboot.
        self.assertEqual(steps['Screen and start-up'][0], 'done')
        self.assertIn('Takes effect at the next start', steps['Screen and start-up'][1])
        self.assertIn('frogdash_screen.py install', self.log('python.log'))
        self.assertIn('enable --now frogdash-screen-boot.service', self.log('systemctl.log'))
        self.assertEqual(steps['Start-up: unused disk check'][0], 'done')
        self.assertIn('disable e2scrub_reap.service', self.log('systemctl.log'))
        # The dash cam's Wi-Fi is the keeper's to bring up, only while the engine runs.
        self.assertEqual(steps['Dash cam Wi-Fi'][0], 'done')
        self.assertIn('con modify dashcam connection.autoconnect no', self.log('nmcli.log'))
        self.assertIn('try-restart frogdash-netkeeper.service', self.log('systemctl.log'))
        self.assertFalse((self.units / 'frogdash-kiosk.service').exists())               # Only the listed services.
        # gpsd is pointed at the receiver alone, so it can never open the tuning cable.
        self.assertEqual(steps['GPS service'][0], 'done')
        text = self.gpsd.read_text()
        self.assertIn(f'DEVICES="{(self.serial / UBLOX).as_posix()}"', text)
        self.assertIn('USBAUTO="false"', text)
        self.assertIn('GPSD_OPTIONS="-n"', text)
        self.assertEqual(steps['TunerStudio: serial port'], ('done', 'foxbody can now open the tuning cable'))
        # The phone hotspot: made on the adapter the dash cam does not use, helper and permission installed.
        self.assertEqual(steps['Phone hotspot'][0], 'done')
        self.assertIn('setup_hotspot.py --interface wlan0 --ssid Foxbody Dash', self.log('python.log'))
        self.assertTrue((self.units / 'frogdash-hotspot.service').is_file())
        self.assertIn('enable --now frogdash-hotspot.service', self.log('systemctl.log'))
        self.assertEqual((self.units / 'frogdash.service.d/hotspot.conf').read_bytes(), (ROOT / 'config/hotspot-service.conf').read_bytes())
        self.assertTrue(self.log('systemctl.log').rstrip().endswith('restart frogdash.service'))   # Last: its new permission.
        self.assertIn('-aG dialout foxbody', self.log('usermod.log'))
        self.assertIn('try-restart frogdash-console@foxbody.service', self.log('systemctl.log'))
        for name in ('Gateway firmware file', 'Taillight firmware file', 'Water/meth firmware file', 'Water/meth PCB firmware file', 'Clock from GPS',
                     'TunerStudio: Java and display', 'TunerStudio: program'):
            self.assertEqual(steps[name][0], 'waiting', name)
            self.assertIn('press Update now', steps[name][1])
        self.assertEqual((self.log('apt.log'), list(self.fake.glob('home/*'))), ('', []))  # Nothing was fetched.
        self.assertEqual(said, 'Set up: System profile, Recovery guard and rescue screen, Dash helpers, GPS service, TunerStudio: serial port, Screen and start-up, Start-up: unused disk check, Terminal with sudo, Phone hotspot, System log kept, Dash cam Wi-Fi. Restart the Pi to apply the screen boot settings')
        # The guard and the rescue screen run from copies outside the dash's own files.
        for name in ('frogdash_guard.sh', 'frogdash_rescue.py'):
            self.assertEqual((Path(self.env['FROGDASH_LIB']) / name).read_bytes(), (ROOT / 'tools' / name).read_bytes())
        self.assertIn('enable --now frogdash-guard.service', self.log('systemctl.log'))
        self.assertIn('enable --now frogdash-rescue.service', self.log('systemctl.log'))
        # The system log is kept across restarts, so the reports show how the Pi last stopped.
        self.assertEqual((self.etc / 'systemd/journald.conf.d/frogdash.conf').read_bytes(), (ROOT / 'config/journald-frogdash.conf').read_bytes())
        self.assertIn('restart systemd-journald', self.log('systemctl.log'))

    def publish_firmware(self, image=b'gateway firmware image', build='1a2b3c4d', name='gateway'):
        (self.fake / f'dl-{name}-firmware.bin').write_bytes(image)
        (self.fake / f'dl-{name}-firmware.json').write_text(json.dumps(
            {'build': build, 'size': len(image), 'sha256': hashlib.sha256(image).hexdigest()}))

    def test_the_newest_gateway_firmware_is_kept_on_the_pi_for_the_dash_to_install(self):
        from hardware.frogdash.fwupdate import load_image
        folder = self.state / 'firmware'
        _, _, steps = self.run_setup('online')
        self.assertEqual(steps['Gateway firmware file'], ('waiting', 'No firmware has been published yet'))
        self.assertEqual(steps['Taillight firmware file'], ('waiting', 'No firmware has been published yet'))
        self.assertFalse(folder.exists())
        self.publish_firmware()
        _, _, steps = self.run_setup('online')
        self.assertEqual(steps['Gateway firmware file'][0], 'done')
        self.assertEqual(steps['Taillight firmware file'][0], 'waiting')       # Each module by itself.
        self.publish_firmware(b'taillight image', '4d5e6f70', 'taillights')
        _, _, steps = self.run_setup('online')
        self.assertEqual((steps['Gateway firmware file'][0], steps['Taillight firmware file'][0]), ('ok', 'done'))
        self.assertEqual(load_image(folder, 'taillights')[1], b'taillight image')
        # The water/meth image is kept ready too (for the ESP32 board), from its own release.
        self.assertEqual(steps['Water/meth firmware file'], ('waiting', 'No firmware has been published yet'))
        self.publish_firmware(b'water/meth image', '5e6f7081', 'watermeth')
        self.assertEqual(self.run_setup('online')[2]['Water/meth firmware file'][0], 'done')
        self.assertEqual(load_image(folder, 'watermeth')[1], b'water/meth image')
        self.assertIn('DIYWaterMethInjection/releases/download/watermeth-latest', (ROOT / 'tools/frogdash_setup.sh').read_text(encoding='utf-8'))
        # The PCB's image too, from its own release and under its own name there, kept beside it.
        self.assertEqual(steps['Water/meth PCB firmware file'], ('waiting', 'No firmware has been published yet'))
        pcb = b'water/meth PCB image WMPCB-REVD-FROGDASH-IMAGE'
        (self.fake / 'dl-WaterMethPCBFrogDash.bin').write_bytes(pcb)
        (self.fake / 'dl-WaterMethPCBFrogDash.json').write_text(json.dumps(
            {'build': '5e6f7081', 'size': len(pcb), 'sha256': hashlib.sha256(pcb).hexdigest()}))
        self.assertEqual(self.run_setup('online')[2]['Water/meth PCB firmware file'][0], 'done')
        self.assertEqual(load_image(folder, 'watermeth-pcb')[1], pcb)
        self.assertEqual(load_image(folder, 'watermeth')[1], b'water/meth image')       # The prototype's untouched.
        self.assertIn('DIYWaterMethInjection/releases/download/watermeth-pcb-latest', (ROOT / 'tools/frogdash_setup.sh').read_text(encoding='utf-8'))
        # The engine sensor module's, from its own release; its manifest names target 4.
        self.assertEqual(steps['Engine sensors firmware file'], ('waiting', 'No firmware has been published yet'))
        sensors = b'sensor image ENGINE-SENSORS-DEVKITC1-IMAGE-1'
        (self.fake / 'dl-engine-sensors-firmware.bin').write_bytes(sensors)
        (self.fake / 'dl-engine-sensors-firmware.json').write_text(json.dumps(
            {'build': '5e6f7081', 'target': 4, 'size': len(sensors), 'sha256': hashlib.sha256(sensors).hexdigest()}))
        self.assertEqual(self.run_setup('online')[2]['Engine sensors firmware file'][0], 'done')
        self.assertEqual(load_image(folder, 'engine_sensors')[1], sensors)
        self.assertIn('DIYWaterMethInjection/releases/download/engine-sensors-latest', (ROOT / 'tools/frogdash_setup.sh').read_text(encoding='utf-8'))
        steps['Gateway firmware file'] = ('done', 'Downloaded build 1a2b3c4d: install it under Dash management, Software and power')
        self.assertIn('Downloaded build 1a2b3c4d', steps['Gateway firmware file'][1])
        manifest, image = load_image(folder, 'gateway')        # Exactly what the dash's installer accepts.
        self.assertEqual((manifest['build'], image), ('1a2b3c4d', b'gateway firmware image'))
        self.assertEqual(self.run_setup('online')[2]['Gateway firmware file'], ('ok', 'Build 1a2b3c4d is the newest'))
        self.assertIn('no internet', self.run_setup('offline')[2]['Gateway firmware file'][1])
        # A newer build replaces it; one that does not match its checksum never does.
        self.publish_firmware(b'second build', '2b3c4d5e')
        self.assertEqual(self.run_setup('online')[2]['Gateway firmware file'][0], 'done')
        self.assertEqual(load_image(folder, 'gateway')[1], b'second build')
        self.publish_firmware(b'third build', '3c4d5e6f')
        (self.fake / 'dl-gateway-firmware.bin').write_bytes(b'tampered with')
        self.assertEqual(self.run_setup('online')[2]['Gateway firmware file'][0], 'failed')
        self.assertEqual(load_image(folder, 'gateway')[1], b'second build')

    def test_with_internet_the_rest_is_installed_and_a_second_run_changes_nothing(self):
        (self.fake / 'download').write_bytes(self.archive)
        self.publish_firmware()
        self.publish_firmware(b'taillight image', '4d5e6f70', 'taillights')
        self.publish_firmware(b'water/meth image', '5e6f7081', 'watermeth')
        self.publish_firmware(b'sensor image', '5e6f7081', 'engine-sensors')
        self.publish_firmware(b'water/meth PCB image', '5e6f7081', 'WaterMethPCBFrogDash')
        for kind in ('bin', 'json'):   # Published under the build's own name, not <name>-firmware.
            (self.fake / f'dl-WaterMethPCBFrogDash-firmware.{kind}').rename(self.fake / f'dl-WaterMethPCBFrogDash.{kind}')
        (self.etc / 'default').mkdir(parents=True, exist_ok=True)   # As Debian's chrony leaves it
        (self.etc / 'default/chrony').write_text('# Options to pass to chronyd\nDAEMON_OPTS="-F 1"\n', newline='\n')
        said, _, steps = self.run_setup('online')
        self.assertEqual(steps['TunerStudio: Java and display'], ('done', 'Installed xwayland default-jre'))
        # Waits for the first-boot package updates to free apt's lock instead of failing at once.
        self.assertIn('install -y -q -o DPkg::Lock::Timeout=600 xwayland default-jre', self.log('apt.log'))
        self.assertEqual(steps['Clock from GPS'][0], 'done')
        self.assertEqual((self.etc / 'chrony/conf.d/frogdash-gps.conf').read_bytes(), (ROOT / 'hardware/chrony/frogdash-gps.conf').read_bytes())
        self.assertIn('restart chrony', self.log('systemctl.log'))
        # No battery clock: each start begins from the time chrony saved at the last shutdown.
        self.assertIn('DAEMON_OPTS="-s -F 1"', (self.etc / 'default/chrony').read_text())
        self.assertIn('each start begins from the time saved at shutdown', steps['Clock from GPS'][1])
        self.assertEqual(steps['TunerStudio: program'][0], 'done')
        self.assertTrue((self.fake / 'home/TunerStudioMS/TunerStudio.sh').is_file())   # Where the screen's launcher looks.
        self.assertIn('foxbody:', self.log('chown.log'))
        self.assertEqual(self.log('apt.log').count('update'), 1)
        self.assertNotIn('failed', [result for result, _ in steps.values()])
        logs = [self.log(name) for name in ('apt.log', 'usermod.log', 'chown.log')]
        calls = self.log('systemctl.log')
        said, _, steps = self.run_setup('online')
        self.assertEqual(said, '')
        self.assertEqual({result for result, _ in steps.values()}, {'ok'})
        self.assertEqual([self.log(name) for name in ('apt.log', 'usermod.log', 'chown.log')], logs)
        self.assertEqual(self.log('python.log').count('setup_hotspot.py'), 1)       # The profile is made once.
        self.assertEqual(self.log('systemctl.log').count('restart frogdash.service'), 1)
        new = self.log('systemctl.log')[len(calls):]
        self.assertTrue(all(line.startswith('is-enabled') for line in new.splitlines()), new)   # It only looked.

    def test_java_and_tunerstudio_only_when_asked_for(self):
        # An update fetches the code and its few packages; not a few hundred MB of Java.
        (self.state / 'tunerstudio-wanted').unlink()
        (self.fake / 'download').write_bytes(self.archive)
        _, _, steps = self.run_setup('online')
        for name in ('TunerStudio: Java and display', 'TunerStudio: program'):
            self.assertEqual(steps[name][0], 'skipped', name)
            self.assertIn('Install TunerStudio', steps[name][1])
        self.assertNotIn('default-jre', self.log('apt.log'))
        self.assertEqual(list(self.fake.glob('home/TunerStudioMS')), [])
        (self.state / 'tunerstudio-wanted').write_text('')                 # Tune > Install TunerStudio
        _, _, steps = self.run_setup('online')
        self.assertEqual((steps['TunerStudio: Java and display'][0], steps['TunerStudio: program'][0]), ('done', 'done'))

    def test_a_download_that_is_not_the_expected_file_is_never_unpacked(self):
        (self.fake / 'download').write_bytes(self.archive + b'tampered')
        _, _, steps = self.run_setup('online')
        self.assertEqual(steps['TunerStudio: program'], ('failed', 'The download is not the expected file, so it was not installed'))
        self.assertEqual(list(self.fake.glob('home/*')), [])
        (self.fake / 'download').unlink()
        self.assertEqual(self.run_setup('online')[2]['TunerStudio: program'], ('failed', 'Download failed from tunerstudio.com'))
        (self.fake / 'apt-fails').write_text('')
        (self.fake / 'pkg-xwayland').unlink()
        self.assertEqual(self.run_setup('online')[2]['TunerStudio: Java and display'], ('failed', 'Could not install xwayland'))

    def test_an_unrecognised_receiver_is_left_on_auto_detect(self):
        (self.serial / UBLOX).unlink()
        (self.serial / 'usb-Prolific_Technology_Inc._USB-Serial_Controller-if00-port0').write_text('')
        before = self.gpsd.read_text()
        _, _, steps = self.run_setup('offline')
        self.assertEqual(steps['GPS service'][0], 'waiting')
        self.assertIn('No GPS receiver recognised', steps['GPS service'][1])
        self.assertEqual(self.gpsd.read_text(), before)       # Pinning nothing would switch a working receiver off.

    def test_with_one_adapter_the_hotspot_shares_it_with_the_dash_cam(self):
        self.profile(terminal=False)                          # The Terminal's own restart aside
        (self.etc / 'default/frogdash').write_text('FROGDASH_ARGS="--interface can0 --gpsd --log-dir /var/lib/frogdash/logs"\n', newline='\n')
        (self.fake / 'no-ap').write_text('')                  # No adapter can be an access point at all.
        _, _, steps = self.run_setup('offline')
        self.assertEqual(steps['Phone hotspot'][0], 'waiting')
        self.assertNotIn('setup_hotspot.py', self.log('python.log'))
        self.assertFalse((self.units / 'frogdash-hotspot.service').exists())
        self.assertNotIn('restart frogdash.service', self.log('systemctl.log'))
        (self.fake / 'no-ap').unlink()
        (self.fake / 'one-adapter').write_text('')            # Only wlan1, and the dash cam is on it:
        self.assertEqual(self.run_setup('offline')[2]['Phone hotspot'][0], 'done')
        self.assertIn('--interface wlan1', self.log('python.log'))   # the hotspot takes it while it is switched on.

    def test_asked_by_the_dash_it_finds_out_about_the_internet_itself(self):
        self.assertEqual(self.run_setup()[2]['TunerStudio: Java and display'][0], 'waiting')
        (self.fake / 'internet').write_text('')
        (self.fake / 'download').write_bytes(self.archive)
        _, _, steps = self.run_setup()
        self.assertEqual((steps['TunerStudio: Java and display'][0], steps['TunerStudio: program'][0]), ('done', 'done'))


if __name__ == '__main__':
    unittest.main()
