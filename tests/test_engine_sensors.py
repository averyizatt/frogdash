"""Both split boards on one bus: source ownership, invalidity, controls and old prototype."""
import unittest
from unittest import mock

from hardware.frogdash import protocol, sysconfig
from hardware.frogdash.state import State


class SplitSensorsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 10.0
        self.state = State('socketcan', clock=lambda: self.now)
        self.state.connected = True

    def pressure(self, flags=3):
        self.state.ingest(0x313, bytes.fromhex('01C2025803000000')[:4] + bytes([flags, 1, 0, 0]))

    def test_direct_pressures_work_without_a_water_meth_board(self):
        self.pressure()
        shown = self.state.snapshot()
        self.assertEqual(shown['modules']['engine_sensors'], 'live')
        for name, expected in (('oil', 45), ('fuel', 60)):
            sample = shown['values'][f'engine.{name}_pressure_psi']
            self.assertEqual((sample['value'], sample['quality'], sample['source_id']), (expected, 'live', 0x313))

    def test_pcb_relay_does_not_mask_invalid_or_stale_sensor_node(self):
        self.pressure(flags=0)
        self.state.ingest(0x303, bytes.fromhex('6464000028280000'))
        self.assertEqual(self.state.snapshot()['values']['engine.oil_pressure_psi']['quality'], 'unavailable')
        self.pressure()
        self.now += 2
        self.state.ingest(0x303, bytes.fromhex('6464000028280000'))
        self.assertEqual(self.state.snapshot()['values']['engine.oil_pressure_psi']['quality'], 'stale')

    def test_combined_prototype_still_supplies_pressures_and_knock(self):
        self.state.ingest(0x303, bytes.fromhex('6464000028280000'))
        self.state.ingest(0x307, bytes([3, 50, 20, 40, 0, 30, 100, 0]))
        shown = self.state.snapshot()['values']
        self.assertEqual(shown['engine.oil_pressure_psi']['value'], 50)
        self.assertEqual(shown['knock.energy']['value'], 50)

    def test_sensor_unplug_after_fitted_is_a_fault(self):
        for _ in range(5):
            self.pressure()
            self.now += 1
        self.pressure(flags=2)
        shown = self.state.snapshot()['values']
        self.assertEqual(shown['engine.oil_pressure_psi']['quality'], 'fault')
        self.assertEqual(shown['engine.fuel_pressure_psi']['quality'], 'live')

    def test_pcb_disabled_knock_never_overwrites_separate_knock_even_after_timeout(self):
        self.state.ingest(0x314, bytes([3, 50, 20, 40, 0, 30, 100, 0]))
        self.state.ingest(0x307, bytes(8))
        self.assertEqual(self.state.snapshot()['values']['knock.energy']['value'], 50)
        self.now += 2
        self.state.ingest(0x307, bytes(8))
        self.assertEqual(self.state.snapshot()['values']['knock.energy']['quality'], 'stale')
        self.assertEqual(self.state.snapshot()['modules']['knock'], 'stale')

    async def test_knock_commands_and_acks_only_use_the_selected_sensor_board(self):
        controls = self.state.controls
        sent = []
        async def sender(identifier, data):
            sent.append((identifier, data))
            self.state.ingest(0x30A, bytes([data[0], 1, 0, 2]))  # Wrong board refuses; ignored.
            self.assertFalse(controls.pending['future'].done())
            self.state.ingest(0x317, bytes([data[0], 0, data[1], 2]))
        controls.attach(sender)
        self.now += 5
        self.state.ingest(0x314, bytes([3, 50, 20, 40, 0, 30, 100, 0]))
        self.state.ingest(0x318, bytes(8))
        self.state.ingest(0x307, bytes(8))
        result = await controls.execute('knock.enable', 1)
        self.assertEqual(sent, [(0x316, bytes([0x40, 1]))])
        self.assertEqual(result['status'], 'acknowledged')

    def test_sensor_only_profile_has_knock_controls_runtime_and_firmware(self):
        profile = sysconfig.preset('generic')
        profile['modules']['engine_sensors'] = True
        self.assertTrue(sysconfig.ui_features(profile)['knock'])
        self.assertNotIn('--no-engine-runtime', sysconfig.to_args(profile))
        with mock.patch.dict(protocol.MODULES_PRESENT, profile['modules']):
            from hardware.frogdash.fwupdate import Firmware
            self.assertEqual(set(Firmware(self.state, None).modules), {'engine_sensors'})
            self.assertTrue(protocol.has_module('knock'))
        self.assertIn((0x313, 0x31F), protocol.owned_ranges(profile))


if __name__ == '__main__':
    unittest.main()
