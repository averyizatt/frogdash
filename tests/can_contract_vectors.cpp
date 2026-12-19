// Host-only wire vectors using the actual shared firmware builders.
#include <cassert>
#include <iomanip>
#include <iostream>
#include "can_contract/can_protocol.h"
#include "can_contract/gateway_protocol.h"
#include "can_contract/firmware_update.h"
#include "can_contract/engine_sensors.h"
using namespace can_protocol;
void emit(const char* name, const CanFrame& f) {
  std::cout << name << " " << std::hex << f.id << " ";
  for (uint8_t i = 0; i < f.dlc; ++i) std::cout << std::setw(2) << std::setfill('0') << unsigned(f.data[i]);
  std::cout << "\n";
}
int main() {
  static_assert(firmware::TARGET_ENGINE_SENSORS == 4, "Engine sensor firmware target changed");
  assert(engine_sensors::outputId(0x300) == 0 && engine_sensors::outputId(0x303) == 0);
  assert(engine_sensors::outputId(0x30F) == 0 && engine_sensors::outputId(0x310) == 0);
  assert(engine_sensors::outputId(0x313) == 0x313 && engine_sensors::outputId(0x681) == 0x681);
  assert(engine_sensors::knockCommand(0x40) && engine_sensors::knockCommand(0x4D));
  assert(!engine_sensors::knockCommand(0x01) && !engine_sensors::knockCommand(0x02));
  for (uint16_t id : {0x307, 0x308, 0x30A, 0x30B, 0x30C, 0x30D, 0x30E}) {
    assert(engine_sensors::outputId(id) >= 0x314 && engine_sensors::outputId(id) <= 0x31B);
  }
  static_assert(CAN_BITRATE == 500000 && CAN_PROTOCOL_SCHEMA_VERSION == 2, "Existing bus/schema changed");
  TaillightState lights{};
  lights.left_state=5; lights.right_state=1; lights.driver_input_flags=5; lights.passenger_input_flags=2;
  lights.brightness=128; lights.die_temp_c=70; lights.thermal_derate=16;
  emit("lights", packTaillightState(lights));
  EngineMethState meth{};
  meth.meth_state=2; meth.pump_duty=50; meth.tank_level=100; meth.flow_status=1;
  meth.boost_kpa=85; meth.iat_c=-10; meth.engine_bay_c=40;
  emit("meth", packEngineMethState(meth));
  EngineSensorExt sensors{};
  sensors.oil_pressure_psi_x2=125; sensors.fuel_pressure_psi_x2=79;
  sensors.ambient_temp_c=20; sensors.cabin_temp_c=25; sensors.analog_fault_flags=256;
  emit("sensors", packEngineSensorExt(sensors));
  EngineRuntime runtime{}; runtime.rpm=3450; runtime.map_kpa=100; runtime.valid_flags=3;
  emit("runtime", packEngineRuntime(runtime));
  EngineKnockState knock{}; knock.status_flags=19; knock.energy=20; knock.baseline=15;
  knock.threshold=180; knock.event_count=3; knock.last_event_rpm_div100=34; knock.last_event_boost_kpa=85;
  emit("knock", packEngineKnockState(knock));
  KnockLiveHook hook{}; hook.flags=3; hook.live_knock_rms=20; hook.adaptive_threshold=80;
  hook.adaptive_baseline=12; hook.event_count=4; hook.bias_adc_div16=32; hook.raw_adc_div16=40; hook.envelope_level=10;
  emit("hook", packKnockLiveHook(hook));
  KnockConfigPage1 p1{}; p1.config_flags=1; p1.threshold_offset=20; p1.adaptive_multiplier_x10=24;
  p1.min_rpm_div100=15; p1.min_map_kpa=80; p1.debounce_ms_div10=3; p1.gain_x10=10; p1.center_frequency_div100=65;
  emit("knock_config1", packKnockConfigPage1(p1));
  KnockConfigPage2 p2{}; p2.bandwidth_div100=15; p2.sample_rate_div100=200; p2.samples_per_update=64;
  p2.bias_alpha_x1000=10; p2.rms_alpha_x100=20; p2.envelope_alpha_x100=30; p2.bore_mm=87;
  emit("knock_config2", packKnockConfigPage2(p2));
  MethConfigBroadcast config{}; config.version=7; config.desired_armed=1; config.ratio_percent=50;
  config.boost_trigger_kpa=114; config.iat_threshold_offset40=90; config.max_pump_duty=100; config.failsafe_flags=3;
  emit("meth_config", packMethConfigBroadcast(config));
  emit("meth_config_ack", packMethConfigAck(7,0,0,50));
  emit("command_ack", packConfigAck(0x41,0,20,CAN_PROTOCOL_SCHEMA_VERSION));
  emit("knock_fault", packEngineKnockFault(1,2,3,4));
  // Extension 8: the ESP32 water/meth board's start report (a brownout, pump running, armed again).
  emit("meth_start", packMethStartReport(9, meth_start_flag::PUMP_WAS_ON | meth_start_flag::ARMED_AGAIN));
  // Extension 9: a black box of two samples after a brownout: the pump started at 32% in its
  // soft start, then 35%. The header and its three data frames.
  {
    const uint8_t box[20] = {64, 64, 132, 106, 0x30, 0x07, 1, 21, 75, 124,
                             70, 70, 132, 106, 0x10, 0x03, 1, 22, 75, 124};
    uint16_t sum = 0;
    for (uint8_t b : box) sum = static_cast<uint16_t>(sum + b);
    emit("meth_box_header", packMethBlackBoxHeader(2, 10, 9, 3, sum));
    emit("meth_box_data0", packMethBlackBoxData(0, box, 20));
    emit("meth_box_data1", packMethBlackBoxData(1, box, 20));
    emit("meth_box_data2", packMethBlackBoxData(2, box, 20));
  }
  // Extension 11: the water/meth PCB's readings and checks, its active codes, and its commands.
  {
    MethBoardStatus b;
    b.line_psi = 152.5f; b.pump_amps = 6.2f; b.supply_v = 13.8f; b.flow_ml_min = 410.0f;
    b.flags = meth_board_flag::VALVE_OPEN | meth_board_flag::LINE_LEAK;
    b.keyon = meth_board_keyon::NO_PRESSURE; b.warnings = 3; b.faults = 1;
    emit("meth_board", packMethBoardStatus(b));
    emit("meth_board_empty", packMethBoardStatus(MethBoardStatus()));
    const uint8_t active[3] = {7, 27, 25};
    emit("meth_codes", packMethBoardCodes(active, 3));
  }
  {
    EnginePressureNode n;
    n.oil_psi = 62.4f; n.fuel_psi = -1.0f; n.sequence = 7;
    emit("pressure_node", packEnginePressureNode(n));
  }
  emit("meth.bench", packMethBench(100, meth_bench_flag::VALVE));
  emit("meth.relearn", packMethRelearnPumpCurrent());
  emit("meth.arm", packMethArm(true));
  emit("meth.test", packMethManualTest(25));
  emit("meth.stop", packMethStopManualTest());
  emit("meth.boost", packMethSetBoostThreshold(40));
  emit("meth.clear_faults", packMethClearFaults());
  {
    CanFrame restart = packMethClearFaults();   // Same frame, the extension 7 command byte.
    restart.data[0] = meth_command::RESTART;
    emit("meth.restart", restart);
  }
  emit("knock.enable", packEngineKnockCommand(knock_command::SET_ENABLE,1));
  emit("knock.threshold", packEngineKnockCommand(knock_command::SET_THRESHOLD_OFFSET,20));
  emit("knock.multiplier", packEngineKnockCommand(knock_command::SET_ADAPTIVE_MULTIPLIER,24));
  // Controller's CLEAR_EVENTS handler accepts the one-byte no-argument command.
  CanFrame clear = packEngineKnockCommand(knock_command::CLEAR_EVENTS_AND_FAULTS); clear.dlc=1;
  emit("knock.clear_events", clear);
  emit("knock.refresh", packEngineKnockConfigRequest());
  emit("lighting.brightness", packTaillightBrightness(128));
  emit("lighting.mode", packTaillightMode(1));
  emit("lighting.show", packTaillightMode(taillight_mode::SHOW, 7));
  emit("lighting.demo", packTaillightMode(taillight_mode::DEMO, 0));
  // Override, clear and custom animations have command IDs but no shared builder;
  // frames follow CustomTaillights canbus.cpp (dd4d971).
  CanFrame taillight{}; taillight.id = ID_TAILLIGHT_COMMAND;
  taillight.dlc = 3; taillight.data[0] = taillight_command::SET_OVERRIDE; taillight.data[1] = 2; taillight.data[2] = 3;
  emit("lighting.override", taillight);
  taillight = CanFrame{}; taillight.id = ID_TAILLIGHT_COMMAND; taillight.dlc = 1; taillight.data[0] = taillight_command::CLEAR_OVERRIDE;
  emit("lighting.clear", taillight);
  taillight = CanFrame{}; taillight.id = ID_TAILLIGHT_COMMAND; taillight.dlc = 6;
  taillight.data[0] = taillight_command::TRIGGER_CUSTOM_ANIMATION; taillight.data[1] = 2; taillight.data[4] = 3; taillight.data[5] = 150;
  emit("lighting.custom", taillight);
  emit("lighting.setting", packTaillightSetting(taillight_setting::TURN_ANIM, 5));
  emit("lighting.color", packTaillightColor(taillight_color::TURN, 0xFF, 0x64, 0x00));
  emit("lighting.text", packTaillightShowText(0, "FOX", 3));
  emit("lighting.action", packTaillightAction(taillight_action::PROFILE_SAVE, 2));
  emit("meth.setting", packMethTuneSetting(meth_tune_setting::MAX_ON_MS, 1500));
  emit("meth.tune_action", packMethTuneAction(meth_tune_action::SAVE));
  emit("meth_intake_temp", packMethLiveIntakeTemp(487));
  emit("meth_intake_temp_cold", packMethLiveIntakeTemp(-123));
  emit("meth_tune_ack", packMethTuneAck(meth_tune_command::SET_SETTING, config_ack_status::VALUE_CLAMPED, meth_tune_setting::MAX_ON_MS, 2000, 7));
  emit("meth_tune_setting", packMethTuneSettingReport(meth_tune_setting::MIN_RPM, 2500, 7, meth_tune_flag::UNSAVED, meth_drive::PULSE));
  emit("meth_tune_setting_pwm", packMethTuneSettingReport(meth_tune_setting::MAX_DUTY_PCT, 50, 7, 0, meth_drive::PWM));
  emit("meth_tune_status", packMethTuneStatus(7, meth_tune_flag::UNSAVED | meth_tune_flag::PUMP_ON | meth_tune_flag::RPM_OK | meth_tune_flag::EARLY_START, meth_hold::DOSE_LIMIT, 1500, 4000));
  static_assert(meth_tune_setting::COUNT == 19 && meth_tune_setting::MAX_DOSE_PCT == 14 && meth_tune_setting::HOT_FULL_C == 17 && meth_tune_setting::MAX_DUTY_PCT == 19, "Water/meth tuning keys changed");
  emit("meth_tune_temps", packMethTuneTemps(612, -35, 3));
  // Knock detail (extension 6): the ESP32 controller's amplifier, frequency and spectrum.
  static_assert(ID_KNOCK_DETAIL == 0x30E && knock_detail::SPECTRUM_POINTS == 36 && knock_detail::SPECTRUM_PER_FRAME == 6 &&
                knock_detail::SPECTRUM_START_HZ == 2000 && knock_detail::SPECTRUM_STEP_HZ == 300, "Knock spectrum layout changed");
  emit("knock_amplifier", packKnockAmplifier(knock_amplifier_flag::AUTOMATIC, 80, 21, 30, 825, 150, 800));
  emit("knock_amplifier_fixed", packKnockAmplifier(knock_amplifier_flag::FIXED | knock_amplifier_flag::OVERLOADED, 10, 0, 30, 830, 760, 800));
  emit("knock_frequency", packKnockFrequency(knock_frequency_flag::LEARNING | knock_frequency_flag::LEARNED | knock_frequency_flag::SECOND_ACTIVE, 6250, 6262, 84, 120));
  emit("knock_engine", packKnockEngine(5966, 6000, 38460));
  emit("knock_listening", packKnockListening(knock_listening_flag::NOTABLE | knock_listening_flag::CONFIRMED, 44, 12, 9, 31));
  { const uint8_t values[6] = {30, 33, 60, 150, 255, 0}; emit("knock_spectrum_normal", packKnockSpectrum(knock_detail::SPECTRUM_NORMAL, 12, values));
    emit("knock_spectrum_burst", packKnockSpectrum(knock_detail::SPECTRUM_BURST, 30, values)); }
  emit("knock.amp_gain", packEngineKnockCommand(knock_detail_command::SET_AMPLIFIER_GAIN, 13));
  emit("knock.bore", packEngineKnockCommand(knock_detail_command::SET_BORE_MM, 96));
  { CanFrame relearn = packEngineKnockCommand(knock_detail_command::RELEARN_FREQUENCY); relearn.dlc = 1; emit("knock.relearn", relearn); }
  emit("knock.min_rpm", packEngineKnockCommand(knock_command::SET_MIN_RPM, 25));
  emit("knock.min_map", packEngineKnockCommand(knock_command::SET_MIN_MAP_KPA, 120));
  emit("knock.hold", packEngineKnockCommand(knock_command::SET_DEBOUNCE, 30));
  emit("knock.level_gain", packEngineKnockCommand(knock_command::SET_GAIN, 15));
  emit("knock.center", packEngineKnockCommand(knock_command::SET_CENTER_FREQUENCY, 62));
  emit("knock.bandwidth", packEngineKnockCommand(knock_command::SET_BANDWIDTH, 9));
  emit("knock.auto_frequency", packEngineKnockCommand(knock_command::SET_AUTO_FREQUENCY_FROM_BORE, 1));
  emit("meth_tune_temps_pre_only", packMethTuneTemps(612, 0, 1));
  gateway::Light interior; interior.channel = 1; interior.red = interior.green = interior.blue = 255; interior.brightness = 35;
  emit("interior.light", gateway::packLight(interior));
  emit("wheel", packSteeringButtons(steering_button::RIGHT, 255));
  FuelLevelState fuel{}; fuel.percent_x10=500; fuel.status=FuelLevelStatus::VALID;
  CanFrame frame=packFuelLevelState(fuel); emit("fuel",frame);
  FuelLevelState received{}; assert(unpackFuelLevelState(frame,received)); assert(received.percent_x10==500);
  fuel.percent_x10=1001; frame=packFuelLevelState(fuel); assert(frame.data[2]==2); emit("fuel_fault",frame);
  frame.data[2]=3; assert(!unpackFuelLevelState(frame,received));
  frame.data[2]=1; frame.data[0]=0xff; assert(!unpackFuelLevelState(frame,received));
  frame.dlc=2; assert(!unpackFuelLevelState(frame,received));
  fuel.status=FuelLevelStatus::UNAVAILABLE; emit("fuel_unavailable",packFuelLevelState(fuel));
  // Firmware update over CAN (firmware_update.h): the dash's sender is checked against these.
  const uint8_t part[10] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10};
  emit("fw_query", firmware::packQuery(firmware::TARGET_GATEWAY));
  emit("fw_begin", firmware::packBegin(firmware::TARGET_GATEWAY, 0x05A1B2));
  emit("fw_data_full", firmware::packData(0, part, 7));
  emit("fw_data_last", firmware::packData(1, part + 7, 3));
  emit("fw_block_end", firmware::packBlockEnd(firmware::TARGET_GATEWAY, 0x0123, firmware::crc16(part, 10), 2));
  emit("fw_end", firmware::packEnd(firmware::TARGET_GATEWAY, firmware::crc32(part, 10)));
  emit("fw_abort", firmware::packAbort(firmware::TARGET_GATEWAY));
  emit("fw_confirm", firmware::packConfirm(firmware::TARGET_GATEWAY, 0x1A2B3C4D));
  emit("fw_info", firmware::packInfo(firmware::TARGET_GATEWAY, 0x1A2B3C4D, firmware::FLAG_ON_TRIAL));
  emit("fw_ack", firmware::packAck(firmware::TARGET_GATEWAY, firmware::BLOCK_END, firmware::STATUS_RESEND, 0x0123));
  // Version 2: bigger blocks, frames named in two bytes, only the missing frames again.
  emit("fw_begin_2", firmware::packBegin(firmware::TARGET_GATEWAY, 0x05A1B2, firmware::MODE_LARGE | firmware::MODE_COMPRESSED));
  emit("fw_data2_full", firmware::packData2(0, part, 6));
  emit("fw_data2_last", firmware::packData2(1, part + 6, 4));
  emit("fw_data2_high", firmware::packData2(0x0456, part, 6));
  emit("fw_block_end_2", firmware::packBlockEnd2(firmware::TARGET_GATEWAY, 0x0123, firmware::crc16(part, 10), 10));
  emit("fw_missing", firmware::packMissing(firmware::TARGET_GATEWAY, 0x0011, 0x0345));
  emit("fw_info_2", firmware::packInfo(firmware::TARGET_GATEWAY, 0x1A2B3C4D, firmware::FLAG_COMPRESSION));
  GpsState gps{}; gps.speed_kph_x10=756; gps.altitude_m=-10; gps.satellites=1;
  gps.fix_type=3; gps.status_flags=0x1b; gps.satellites_in_view=2; emit("gps",packGpsState(gps));
}
