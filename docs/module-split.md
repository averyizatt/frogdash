# Water/meth PCB and engine sensor prototype

The fourth module is **Engine sensors**, firmware target **4**. It uses the existing
DevKitC-1 prototype and its oil/fuel pressure ADC and knock implementation. No new PCB
pin assignments are assumed. The pump output is forced off in this build, and it ignores
water/meth commands. The dedicated water/meth PCB remains target **3**.

| Physical board / role | PlatformIO environment in DIYWaterMethInjection | Dash firmware row |
| --- | --- | --- |
| Water/meth PCB rev D, XIAO ESP32-S3 | `WaterMethPCBFrogDash` (default) | Water/meth, PCB (rev D) |
| Existing DevKitC-1, oil/fuel and knock only | `EngineSensorsPrototype` | Engine sensors |
| Original combined DevKitC-1, including water/meth | `WaterMethPrototypeV2` | Water/meth, Combined prototype |
| Earlier oil/fuel-only experiment | `WaterMethPrototypeV2-PressureNode` | USB-only; replace with EngineSensorsPrototype for CAN updates |

Keep the combined prototype as an alternative to the PCB, never beside it. To use the prototype alongside the PCB,
flash `EngineSensorsPrototype` to the prototype once over USB. Its subsequent updates
and restarts use the fourth row on the dash and phone software pages.

The combined build is still available in the same project, with the same pins,
pressure readings, intake sensors and injection logic. Knock listening retains the
existing `ESP32_KNOCK=0` default until the amplifier is validated. Both prototype builds
can be compiled with `-DESP32_KNOCK=1`; the split moves the existing implementation,
not its calibration or hardware validation.

## Two water/meth controllers on one bus

The drive log of 18 December 2026 shows the PCB and the old prototype both on the bus as
water/meth controllers: every water/meth frame alternates between two sets of values.
Both answer as target 3, so an install would send the PCB image to both, and the old
prototype checks no board mark: it would take it and drive the wrong pins.

- **Until the old board has been flashed by USB with `EngineSensorsPrototype`, or
  unplugged, do not install water/meth firmware.**
- The dash now notices two boards (two answers to one question, state frames at twice the
  rate, or the PCB's status beside the prototype's knock frame), shows **Two boards** on
  the row and sends nothing. A dash from before this change does not notice.

## First-time setup of the fourth module

1. Connect the old DevKitC-1 to a PC by USB, with DIYComfortControlModule cloned beside
   DIYWaterMethInjection, and run `pio run -e EngineSensorsPrototype -t upload`.
2. Oil and fuel pressure appear, and the **Engine sensors** row under Dash management,
   Software & power, shows its build.
3. Every later update is by CAN from that row.

## Firmware and deployment

Order for pushing: **DIYComfortControlModule first** (the water/meth build reads the shared
contract from its `main`), then DIYWaterMethInjection, then frogdash. CustomTaillights
needs no change: its copy of `firmware_update.h` only lacks the target 4 name.

Order in the car: Update now (the dash), the old board by USB as above, then the gateway,
then the water/meth PCB, each from its own row with the engine off.

The updated workflow retains `watermeth-latest` and `watermeth-pcb-latest` and adds
`engine-sensors-latest`, containing `engine-sensors-firmware.bin` and its manifest.
Frogdash's setup downloads it as `firmware/engine_sensors.bin` and `.json`.
These local edits do not publish releases or flash a vehicle.

The foxbody preset enables the fourth module; the generic preset leaves it off.
An existing foxbody profile inherits the new setting unless explicitly overridden.
For another preset, set `modules.engine_sensors` to `true` in the system profile.

Water/meth now defaults to the PCB image, detects the PCB from `0x311`, and retains
saved board choices. An unidentified board must be selected explicitly before sending
the PCB image. The new sensor image carries its own role mark and cannot be offered
as the combined prototype image. The sensor firmware also refuses an OTA image without
its role mark.

## CAN ownership

All modules remain on standard 11-bit CAN at 500 kbit/s. Firmware commands and replies
stay `0x680`/`0x681`; the addressed target distinguishes the four boards.

| CAN ID | Engine sensor module content |
| --- | --- |
| `0x313` | Oil/fuel pressure in tenths of psi, individual validity bits, sequence; existing extension-12 payload |
| `0x314` | Knock state, same payload as legacy `0x307` |
| `0x315` | Knock fault event, same payload as `0x308` |
| `0x316` | Knock commands only (`0x40`–`0x4D`), same payload as legacy `0x301` |
| `0x317` | Command acknowledgement, same payload as `0x30A` |
| `0x318`–`0x31B` | Knock live/config/detail, same payloads as `0x30B`–`0x30E` |

The sensor build publishes no water/meth state, tuning, sensor-extension or black-box
frames. The PCB can continue sending its legacy disabled-knock report without a
collision. Frogdash reads oil/fuel directly, so they work even with the PCB off. Once
the separate sensor source is heard, stale or invalid readings are not replaced by
the PCB relay or its disabled-knock state. Original combined-board telemetry and
commands remain supported when there is no separate sensor source.

After an update, target 4 must return pressure and knock-status frames steadily before
confirmation. Water/meth must return its own state and tuning frames; it no longer
depends on another board's knock reports.

## Gateway failure near 90%

The dash shows the image transfer as 0-90%, the module's check of it as 92%, its restart as
95% and the check of its messages as 97%. A failure "at about 90%" is therefore the end of
the transfer, not the data.

**Found in the code, and reproduced by tests:**

- The gateway answers the last command (END) once, on the lowest-priority ID, with its CAN
  controller in one-shot mode. If that one frame was lost, the dash reported a failure
  although the gateway had already started the new firmware; unconfirmed, it went back to
  the old one 90 seconds later.
- While the gateway restarts it acknowledges nothing. With no other module on, or with
  `can0` being brought up again, the dash's next question could not be sent, and that one
  send error ended the update.

**Now:** the dash asks what the module runs when the answer to END is missing, sends END
again if the transfer is still open, and waits through send errors during the restart and
the confirmation. It never confirms a build that is not the new one or whose own messages
are not back. The gateway repeats its answer until it has really left, restarts only after
that, and recovers its CAN controller during a transfer too. The first update from the
older gateway firmware relies on the dash's half of this.

**Not proven:** which of these the car hit. The uploaded logs end while that update was at
40 of 342 KB, so the failure itself was not recorded. The dash's CAN watcher (`canwatch`)
brings `can0` up again only after 10 seconds with nothing received, so it is an unlikely
cause while other modules talk. The logs also show the gateway going quiet for 1.1 s at a
time, which is its pause after a failed send and points at the wiring or termination.

If it fails again, the event log entry now names the stage, the retries and the last bus
trouble: Dash management, Support, What happened.

## Tested, and not tested

Host tests run the dash's sender against the modules' own receiver code, with all four
targets on one simulated bus, and every firmware compiles. Nothing here has run on the
hardware: check both boards together, unplugging a pressure sensor, and a gateway update
with the engine off before relying on it.
