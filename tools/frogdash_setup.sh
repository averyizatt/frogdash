#!/bin/sh
# Everything this version of the dash needs on the Pi beyond its own files, done as root
# so that nothing ever has to be typed over SSH. Run by the updater after every update
# (tools/frogdash_update.sh, also on "Already up to date"), and when the dash asks at
# start because this file changed (request word 'setup'), or by hand:
#   sudo sh /opt/frogdash/tools/frogdash_setup.sh
#
# Each step looks at the Pi first and acts only when something is missing, so running it
# again changes nothing. A step that needs the internet waits for the next Update now.
# A NEW REQUIREMENT ON THE PI IS ADDED HERE AS A STEP, never as a command for the owner.
# The outcome of every step is written to setup-status.json for System check.
REPO=${FROGDASH_REPO:-/opt/frogdash}
STATE=${FROGDASH_STATE:-$(readlink -f /var/lib/frogdash 2>/dev/null || echo /var/lib/frogdash)}
UNITS=${FROGDASH_UNITS:-/etc/systemd/system}
ETC=${FROGDASH_ETC:-/etc}
OPT=${FROGDASH_OPT:-/opt}
STATUS=$STATE/setup-status.json
# Services that are not started by a request file but belong to every install.
SERVICES="frogdash-netkeeper frogdash-screen-boot frogdash-guard frogdash-rescue frogdash-warm"
# Where the recovery guard and the rescue screen run from: outside the dash's own files,
# and copied there only by this script, which runs after a version has started.
LIB=${FROGDASH_LIB:-/usr/local/lib/frogdash}
# Module firmware, built and published by each module's repository on every change.
GATEWAY_FW_URL=${FROGDASH_GATEWAY_FW_URL:-https://github.com/averyizatt/DIYComfortControlModule/releases/download/gateway-latest}
TAILLIGHT_FW_URL=${FROGDASH_TAILLIGHT_FW_URL:-https://github.com/averyizatt/CustomTaillights/releases/download/taillights-latest}
WATERMETH_FW_URL=${FROGDASH_WATERMETH_FW_URL:-https://github.com/averyizatt/DIYWaterMethInjection/releases/download/watermeth-latest}
# The water/meth controller PCB (rev D) has its own image, in a release of its own.
WATERMETH_PCB_FW_URL=${FROGDASH_WATERMETH_PCB_FW_URL:-https://github.com/averyizatt/DIYWaterMethInjection/releases/download/watermeth-pcb-latest}
ENGINE_SENSORS_FW_URL=${FROGDASH_ENGINE_SENSORS_FW_URL:-https://github.com/averyizatt/DIYWaterMethInjection/releases/download/engine-sensors-latest}
# TunerStudio MS for Linux, from its publisher. The archive must match this SHA-256.
TS_URL=${FROGDASH_TS_URL:-https://www.tunerstudio.com/downloads2/TunerStudioMS_v3.3.01.tar.gz}
TS_SHA=${FROGDASH_TS_SHA:-4f4781a6ff90127ef36672cc43d3edc78c4f61ef682dca38a02f9e17e652517f}
# Wine for Windows tuners (x86-64, run through Box64): Kron4ek's build of the stable release.
WINE_VERSION=11.0
WINE_URL=${FROGDASH_WINE_URL:-https://github.com/Kron4ek/Wine-Builds/releases/download/11.0/wine-11.0-amd64.tar.xz}
WINE_SHA=${FROGDASH_WINE_SHA:-632f2c8e9150841c26d277000e76b82c425cd4564bfb050780705b9d37b2567f}
WINE_DIR=${FROGDASH_WINE_ROOT:-$OPT/frogdash-wine}
# The dash compares this with its own copy of the file to see whether setup has run.
STAMP=$(sha256sum "$0" 2>/dev/null | cut -c1-12)
online=${1:-}   # 'online' from the updater, which has just reached GitHub; else found out when needed

steps=""; did=""; restart_screen=""; restart_dash=""; apt_ready=""; reboot_note=""; now=""
LOG=$STATE/setup.log   # What the installs said, for the diagnostics (the screen shows the steps)
[ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 400000 ] && tail -c 100000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
write_status() {  # running: true or false
    printf '{"stamp":"%s","running":%s,"time":%s,"now":"%s","steps":[%s]}\n' "$STAMP" "$1" "$(date +%s)" "$now" "$steps" > "$STATUS.tmp"
    chmod 644 "$STATUS.tmp"; mv "$STATUS.tmp" "$STATUS"
}
doing() {  # What takes a while, shown on the dash's update panel until the next step
    now=$(printf '%s' "$1" | tr -cd 'A-Za-z0-9 .,:;()/_+-' | cut -c1-160)
    printf '%s %s\n' "$(date '+%F %T')" "$now" >> "$LOG" 2>/dev/null
    write_status true
}
step() {  # name, result (ok, done, waiting, failed, skipped), detail
    detail=$(printf '%s' "$3" | tr -cd 'A-Za-z0-9 .,:;()/_+-' | cut -c1-200)
    steps="$steps${steps:+,}{\"name\":\"$1\",\"result\":\"$2\",\"detail\":\"$detail\"}"
    [ "$2" = done ] && did="$did${did:+, }$1"
    now=""
    write_status true
}
is_online() {
    if [ -z "$online" ]; then
        if timeout 10 git -C "$REPO" ls-remote --exit-code origin HEAD >/dev/null 2>&1; then online=online; else online=offline; fi
    fi
    [ "$online" = online ]
}
have() { dpkg -s "$1" 2>/dev/null | grep -q '^Status: install ok installed'; }
install_packages() {
    if [ -z "$apt_ready" ]; then
        # An install cut short earlier (power off, a timeout) is finished first, or apt refuses to work.
        # A fresh Pi runs its own package updates at first boot: wait for those (up to 10 minutes)
        # instead of failing at once on apt's lock.
        timeout 600 dpkg --configure -a >> "$LOG" 2>&1
        timeout 900 apt-get update -q -o DPkg::Lock::Timeout=600 >> "$LOG" 2>&1; apt_ready=1
    fi
    DEBIAN_FRONTEND=noninteractive timeout 1500 apt-get install -y -q -o DPkg::Lock::Timeout=600 "$@" >> "$LOG" 2>&1
}
fetch() {  # url, file, most seconds (300)
    # Silent: this script's only output is its closing summary line, which the updater shows.
    if command -v curl >/dev/null 2>&1; then curl -fsSL --connect-timeout 20 -m "${3:-300}" -o "$2" "$1" >/dev/null 2>&1
    else timeout "${3:-300}" python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2" >/dev/null 2>&1
    fi
}
kiosk_user() {  # The user the dash screen runs as: the name after frogdash-console@
    for link in "$UNITS"/*.wants/frogdash-console@*.service; do
        [ -e "$link" ] || [ -L "$link" ] || continue
        name=${link##*@}; echo "${name%.service}"; return
    done
}
NEEDS_NET="needs the internet: press Update now with Wi-Fi connected"

write_status true

# --- System profile: what this Pi has (hardware/frogdash/sysconfig.py) ---
# /etc/frogdash/system.json says which parts this car uses; the steps below read it from
# system.env next to it. A Pi set up before profiles gets one from the foxbody preset, with
# the options it already runs. Without one (Python failed) every FD_ value is unset, and each
# step does what it did before profiles existed.
VENV_PY=${FROGDASH_VENV_PY:-$REPO/.venv/bin/python}
SYS_PY=${FROGDASH_SYS_PY:-$VENV_PY}; [ -x "$SYS_PY" ] || SYS_PY=python3
said=""
[ -f "$REPO/hardware/frogdash/sysconfig.py" ] && said=$(cd "$REPO" && "$SYS_PY" -m hardware.frogdash.sysconfig --etc "$ETC" sync 2>&1 | tail -n 1)
if [ ! -f "$REPO/hardware/frogdash/sysconfig.py" ] && [ ! -f "$ETC/frogdash/system.env" ]; then
    step "System profile" skipped "No system profile in this version"
elif [ -f "$ETC/frogdash/system.env" ]; then
    . "$ETC/frogdash/system.env"
    case "$said" in
        done:*) step "System profile" done "${said#done: }";;
        failed:*) step "System profile" failed "${said#failed: }; the last good values are used";;
        *) step "System profile" ok "Preset ${FD_PRESET:-unknown}";;
    esac
else
    step "System profile" failed "Could not write $ETC/frogdash/system.json: ${said:-no answer}. Setup does what it did before"
fi

# --- Recovery: the guard and the rescue screen ---
# The guard puts back the last version that ran if the dash stops starting; the rescue
# screen replaces a black screen with what went wrong and buttons to put it right
# (tools/frogdash_guard.sh, tools/frogdash_rescue.py). They are copied out of the dash's
# files, so a later version that does not start cannot take them down with it.
copied=""; broken_copy=""
mkdir -p "$LIB" 2>/dev/null
for file in frogdash_guard.sh frogdash_rescue.py; do
    [ -f "$REPO/tools/$file" ] || continue
    cmp -s "$REPO/tools/$file" "$LIB/$file" && continue
    if cp "$REPO/tools/$file" "$LIB/$file.new" && mv "$LIB/$file.new" "$LIB/$file"; then copied="$copied $file"; else broken_copy="$broken_copy $file"; fi
done
if [ -n "$broken_copy" ]; then step "Recovery guard and rescue screen" failed "Could not copy:$broken_copy"
elif [ -n "$copied" ]; then
    systemctl try-restart frogdash-guard.service frogdash-rescue.service >/dev/null 2>&1
    step "Recovery guard and rescue screen" done "Updated:$copied"
else step "Recovery guard and rescue screen" ok "Up to date"
fi

# --- PiSugar power monitor: keep the installed copy current (the installer put it there) ---
POWER_LIB=${FROGDASH_POWER_LIB:-/usr/local/lib/frogdash-power}
if [ -f "$POWER_LIB/monitor.py" ] && [ -f "$REPO/hardware/power/monitor.py" ]; then
    if cmp -s "$REPO/hardware/power/monitor.py" "$POWER_LIB/monitor.py"; then
        step "PiSugar power monitor" ok "Up to date"
    elif cp "$REPO/hardware/power/monitor.py" "$POWER_LIB/monitor.py.new" && mv "$POWER_LIB/monitor.py.new" "$POWER_LIB/monitor.py"; then
        systemctl try-restart frogdash-power.service >/dev/null 2>&1
        step "PiSugar power monitor" done "Updated and restarted"
    else step "PiSugar power monitor" failed "Could not copy into $POWER_LIB"
    fi
fi

# --- Helpers: update, Wi-Fi and GPS recovery (request-file units), and the Wi-Fi keeper ---
added=""; broken=""
install_unit() {  # service name without extension, the unit to enable
    cp "$REPO/hardware/systemd/$1.service" "$UNITS/" || return 1
    [ "$2" = "$1.service" ] || cp "$REPO/hardware/systemd/$1.path" "$UNITS/" || return 1
    systemctl daemon-reload
    systemctl enable --now "$2" >/dev/null 2>&1
}
for path in "$REPO"/hardware/systemd/frogdash-*.path; do
    [ -f "$path" ] || continue
    name=$(basename "$path" .path)
    [ -f "$REPO/hardware/systemd/$name.service" ] || continue
    [ -f "$UNITS/$name.path" ] && [ -f "$UNITS/$name.service" ] && systemctl is-enabled --quiet "$name.path" && continue
    if install_unit "$name" "$name.path"; then added="$added ${name#frogdash-}"; else broken="$broken ${name#frogdash-}"; fi
done
# Timers: a service run every so often (the reports sent by themselves).
for timer in "$REPO"/hardware/systemd/frogdash-*.timer; do
    [ -f "$timer" ] || continue
    name=$(basename "$timer" .timer)
    [ -f "$REPO/hardware/systemd/$name.service" ] || continue
    [ -f "$UNITS/$name.timer" ] && [ -f "$UNITS/$name.service" ] && systemctl is-enabled --quiet "$name.timer" && continue
    if cp "$REPO/hardware/systemd/$name.service" "$REPO/hardware/systemd/$name.timer" "$UNITS/" && systemctl daemon-reload &&
        systemctl enable --now "$name.timer" >/dev/null 2>&1; then added="$added ${name#frogdash-}"; else broken="$broken ${name#frogdash-}"; fi
done
for name in $SERVICES; do
    [ -f "$REPO/hardware/systemd/$name.service" ] || continue
    [ -f "$UNITS/$name.service" ] && systemctl is-enabled --quiet "$name.service" && continue
    if install_unit "$name" "$name.service"; then added="$added ${name#frogdash-}"; else broken="$broken ${name#frogdash-}"; fi
done
# --- Python packages the dash uses (requirements.lock) ---
# The updater moves the code on with git; a package added to requirements.lock is
# installed here, into the dash's own environment, and the dash restarted to use it.
# Only packages that are missing: a version that is already there and working is kept.
# The dash starts without these (tests/test_starts_without_new_packages.py).
VENV_PY=${FROGDASH_VENV_PY:-$REPO/.venv/bin/python}
if [ ! -x "$VENV_PY" ] || [ ! -f "$REPO/requirements.lock" ]; then
    step "Python packages" skipped "No dash environment at $REPO/.venv"
else
    missing=$("$VENV_PY" -c '
import sys
from importlib.metadata import PackageNotFoundError, version
need = []
for line in open(sys.argv[1], encoding="utf-8"):
    pin = line.split("#")[0].strip()
    if not pin or pin.startswith("-") or "==" not in pin:
        continue
    try:
        version(pin.split("==")[0])
    except PackageNotFoundError:
        need.append(pin)
print(" ".join(need))' "$REPO/requirements.lock" 2>/dev/null)
    shown=$(printf '%s' "$missing" | sed 's/==/ /g')   # The status keeps no '='
    if [ -z "$missing" ]; then
        step "Python packages" ok "All installed"
    elif ! is_online; then
        step "Python packages" waiting "Needs the internet (next Update now): $shown"
    elif doing "Installing Python packages: $shown" && timeout 900 "$VENV_PY" -m pip install --quiet --disable-pip-version-check --no-deps $missing >> "$LOG" 2>&1; then
        step "Python packages" done "Installed: $shown"; restart_dash=1
    else
        step "Python packages" failed "Could not install: $shown"
    fi
fi
if [ -n "$broken" ]; then step "Dash helpers" failed "Could not install:$broken"
elif [ -n "$added" ]; then step "Dash helpers" done "Installed:$added"
else step "Dash helpers" ok "All installed"
fi

# --- GPS service: start with the Pi, read at once, and open only the GPS receiver ---
config=$ETC/default/gpsd
GPS_OFF="No GPS in this car (system profile)"
if [ "${FD_GPS:-}" = 1 ] && [ ! -f "$config" ] && command -v dpkg >/dev/null 2>&1; then
    # Chosen in the profile: gpsd comes with it (a new install no longer gets it regardless).
    if ! is_online; then step "GPS service" waiting "gpsd $NEEDS_NET"
    elif doing "Installing gpsd (the GPS receiver)" && install_packages gpsd gpsd-clients python3-gps && [ -f "$config" ]; then
        restart_dash=1
    else step "GPS service" failed "Could not install gpsd"
    fi
fi
if [ "${FD_GPS:-}" = 0 ]; then
    step "GPS service" skipped "$GPS_OFF"
elif [ ! -f "$config" ]; then
    [ "${FD_GPS:-}" = 1 ] || step "GPS service" skipped "gpsd is not installed"
elif grep -qx 'USBAUTO="false"' "$config" && grep -q '^DEVICES="..*"' "$config" && grep -q '^GPSD_OPTIONS=".*-n' "$config"; then
    systemctl is-enabled --quiet gpsd.service || systemctl enable gpsd.service >/dev/null 2>&1
    step "GPS service" ok "Starts with the Pi and opens only the GPS receiver"
else
    FROGDASH_STATE=$STATE FROGDASH_GPSD_DEFAULT=$config sh "$REPO/tools/frogdash_gps.sh" repin >/dev/null 2>&1
    said=$(sed -n 's/.*"message":"\([^"]*\)".*/\1/p' "$STATE/gps-status.json" 2>/dev/null)
    if grep -q '"result":"ok"' "$STATE/gps-status.json" 2>/dev/null; then step "GPS service" done "$said"
    else step "GPS service" waiting "${said:-No answer from the GPS helper}. Done by itself once the receiver is plugged in"
    fi
fi

# --- Clock from GPS: chrony reads the time gpsd shares ---
if [ "${FD_GPS:-}" = 0 ]; then
    step "Clock from GPS" skipped "$GPS_OFF"
elif [ ! -f "$REPO/hardware/chrony/frogdash-gps.conf" ] || ! command -v dpkg >/dev/null 2>&1; then
    step "Clock from GPS" skipped "Not a Debian system"
else
    result=ok; detail="chrony sets the clock from the GPS"
    if ! have chrony; then
        if ! is_online; then result=waiting; detail="chrony $NEEDS_NET"
        elif doing "Installing chrony (the clock from GPS)" && install_packages chrony && have chrony; then result=done; detail="Installed chrony"
        else result=failed; detail="Could not install chrony"
        fi
    fi
    if [ $result = ok ] || [ $result = done ]; then
        if ! cmp -s "$REPO/hardware/chrony/frogdash-gps.conf" "$ETC/chrony/conf.d/frogdash-gps.conf"; then
            mkdir -p "$ETC/chrony/conf.d" && cp "$REPO/hardware/chrony/frogdash-gps.conf" "$ETC/chrony/conf.d/" &&
                systemctl restart chrony >/dev/null 2>&1 && result=done && detail="chrony now sets the clock from the GPS"
        fi
        # The Pi has no battery clock. Without this it starts every boot on the time chrony was
        # installed (2026-10-27 here), and a drive's first recording carried that date until
        # the GPS fix. chronyd -s starts the clock from when it last saved its drift file,
        # which it does at every shutdown. Takes effect at the next start.
        defaults="$ETC/default/chrony"
        if ! grep -Eq '^DAEMON_OPTS=.*[" ]-s([" ]|$)' "$defaults" 2>/dev/null; then
            mkdir -p "$ETC/default" && touch "$defaults"
            if grep -q '^DAEMON_OPTS="' "$defaults"; then
                sed -i 's/^DAEMON_OPTS="/DAEMON_OPTS="-s /' "$defaults"
            else
                echo 'DAEMON_OPTS="-s -F 1"' >> "$defaults"
            fi
            if grep -Eq '^DAEMON_OPTS=.*[" ]-s([" ]|$)' "$defaults"; then
                result=done; detail="$detail; each start begins from the time saved at shutdown"
            else
                result=failed; detail="Could not set chrony to start from the saved time ($defaults)"
            fi
        fi
    fi
    step "Clock from GPS" $result "$detail"
fi

# --- TunerStudio on the dash screen: Java and an X display, the program, the serial port ---
# Only when asked for (Tune > Install TunerStudio writes tunerstudio-wanted) or already on
# the Pi: Java and TunerStudio are a few hundred MB, and an update should not wait for them.
user=$(kiosk_user)
home=$(getent passwd "$user" 2>/dev/null | cut -d: -f6)
found=""
for folder in "$home/TunerStudioMS" "$OPT/TunerStudioMS" /usr/local/TunerStudioMS; do
    [ -f "$folder/TunerStudio.sh" ] && found=$folder
done
ts_wanted=""
{ [ -f "$STATE/tunerstudio-wanted" ] || [ -n "$found" ] || [ "${FD_TUNERSTUDIO:-}" = 1 ]; } && ts_wanted=1
TS_LATER="Not installed (a few hundred MB): Tune, Install TunerStudio when you want it"
if [ -z "$ts_wanted" ]; then
    step "TunerStudio: Java and display" skipped "$TS_LATER"
elif ! command -v dpkg >/dev/null 2>&1; then
    step "TunerStudio: Java and display" skipped "Not a Debian system"
else
    need=""
    for package in xwayland default-jre; do have $package || need="$need $package"; done
    if [ -z "$need" ]; then step "TunerStudio: Java and display" ok "Installed"
    elif ! is_online; then step "TunerStudio: Java and display" waiting "Missing$need: $NEEDS_NET"
    elif doing "Installing Java for TunerStudio:$need (a few hundred MB: 10-30 minutes on Wi-Fi)" && install_packages $need; then
        restart_screen=1; step "TunerStudio: Java and display" done "Installed$need"
    else step "TunerStudio: Java and display" failed "Could not install$need"
    fi
fi
if [ -n "$found" ]; then
    step "TunerStudio: program" ok "In $found"
elif [ -z "$ts_wanted" ]; then
    step "TunerStudio: program" skipped "$TS_LATER"
elif ! is_online; then
    step "TunerStudio: program" waiting "Not downloaded yet: $NEEDS_NET"
else
    # Into the screen user's home when there is one, so TunerStudio can keep its own files there.
    if [ -n "$home" ] && [ -d "$home" ]; then target=$home; else target=$OPT; fi
    work=$(mktemp -d)
    doing "Downloading TunerStudio"
    if ! fetch "$TS_URL" "$work/ts.tar.gz" 900; then
        step "TunerStudio: program" failed "Download failed from tunerstudio.com"
    elif [ "$(sha256sum "$work/ts.tar.gz" | cut -c1-64)" != "$TS_SHA" ]; then
        step "TunerStudio: program" failed "The download is not the expected file, so it was not installed"
    elif tar -xzf "$work/ts.tar.gz" -C "$target" --no-same-owner && [ -f "$target/TunerStudioMS/TunerStudio.sh" ]; then
        chmod -R a+rX "$target/TunerStudioMS"
        [ "$target" = "$home" ] && chown -R "$user": "$target/TunerStudioMS"
        step "TunerStudio: program" done "Installed in $target/TunerStudioMS"
    else
        step "TunerStudio: program" failed "Could not unpack into $target"
    fi
    rm -rf "$work"
fi
if [ -z "$user" ]; then
    step "TunerStudio: serial port" skipped "The dash screen service is not installed"
elif id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx dialout; then
    step "TunerStudio: serial port" ok "$user can open the tuning cable"
elif usermod -aG dialout "$user" >/dev/null 2>&1; then
    restart_screen=1; step "TunerStudio: serial port" done "$user can now open the tuning cable"
else
    step "TunerStudio: serial port" failed "Could not add $user to the dialout group"
fi

# --- Screen and start-up: the size chosen in the setup wizard (1920 x 720 in the car) ---
# The updater also refreshes the console unit: start_console.sh now records Cage
# startup, and the dedicated browser skips extensions and forced accessibility.
# The fixed 1920 x 720 EDID and matching early firmware mode, applied on updates.
# Keep the panel's normal boot delay; removing it caused signal trouble.
if [ "${FD_SCREEN:-}" = auto ]; then
    # Only the car's panel needs its mode forced; another screen describes itself.
    step "Screen and start-up" skipped "The screen's own resolution (system profile: auto)"
elif [ ! -f "$REPO/tools/frogdash_screen.py" ]; then
    step "Screen and start-up" skipped "No screen helper in this version"
else
    said=$(FROGDASH_STATE=$STATE FROGDASH_SCREEN_SIZE=${FD_SCREEN:-1920x720} python3 "$REPO/tools/frogdash_screen.py" install 2>/dev/null | tail -n 1)
    case "$said" in
        done:*) step "Screen and start-up" done "${said#done: }"; reboot_note=". Restart the Pi to apply the screen boot settings";;
        ok:*) step "Screen and start-up" ok "${said#ok: }";;
        skipped:*) step "Screen and start-up" skipped "${said#skipped: }";;
        *) step "Screen and start-up" failed "The screen helper did not finish";;
    esac
fi
# --- CAN board: the MCP2515's SPI clock ---
# 1 MHz suited the old 5 V module behind a level shifter. The Waveshare RS485 CAN HAT sits on
# the header at 3.3 V; the MCP2515 is rated to 10 MHz. With two receive buffers, a slow read
# loses frames when the bus is busy: after the HAT went in, every module dropped out for about
# a second, 227 times on one drive (November 2026). Only the speed in the line is changed.
CAN_SPI_HZ=${FROGDASH_CAN_SPI_HZ:-${FD_CAN_SPI_HZ:-8000000}}
BOOT_DIR=${FROGDASH_BOOT:-/boot/firmware}; [ -f "$BOOT_DIR/config.txt" ] || BOOT_DIR=${FROGDASH_BOOT:-/boot}
can_line=$(grep '^dtoverlay=mcp2515' "$BOOT_DIR/config.txt" 2>/dev/null | head -n 1)
# A CAN board in the profile and none in config.txt (a new install): its line is added, with
# the crystal and interrupt pin the profile names. One already there is never replaced here.
if [ -z "$can_line" ] && [ "${FD_CAN_HAT:-}" = 1 ] && [ -f "$BOOT_DIR/config.txt" ]; then
    overlay="dtoverlay=mcp2515-can0,oscillator=$FD_CAN_OSC,interrupt=$FD_CAN_INT,spimaxfrequency=$CAN_SPI_HZ"
    if { [ -f "$BOOT_DIR/config.txt.before-frogdash-can" ] || cp "$BOOT_DIR/config.txt" "$BOOT_DIR/config.txt.before-frogdash-can"; } &&
            { cat "$BOOT_DIR/config.txt"; printf '\n[all]\n# Frogdash MCP2515 (%s Hz crystal, interrupt GPIO %s)\ndtparam=spi=on\n%s\n' "$FD_CAN_OSC" "$FD_CAN_INT" "$overlay"; } > "$BOOT_DIR/config.txt.frogdash-tmp" &&
            sync && mv "$BOOT_DIR/config.txt.frogdash-tmp" "$BOOT_DIR/config.txt" && sync; then
        step "CAN board" done "Added: $((FD_CAN_OSC / 1000000)) MHz crystal, interrupt GPIO $FD_CAN_INT, from the next start"
        reboot_note=". Restart the Pi to apply the new boot settings"
    else
        rm -f "$BOOT_DIR/config.txt.frogdash-tmp"
        step "CAN board" failed "Could not change $BOOT_DIR/config.txt"
    fi
elif [ "${FD_CAN_HAT:-}" = 0 ] && [ -z "$can_line" ]; then
    step "CAN board" skipped "No CAN board in this car (system profile)"
fi
if [ -n "$can_line" ]; then
    if printf '%s\n' "$can_line" | grep -q "spimaxfrequency=$CAN_SPI_HZ\(,\|\$\)"; then
        step "CAN board: SPI speed" ok "$((CAN_SPI_HZ / 1000000)) MHz"
    elif { [ -f "$BOOT_DIR/config.txt.before-frogdash-spi" ] || cp "$BOOT_DIR/config.txt" "$BOOT_DIR/config.txt.before-frogdash-spi"; } &&
            awk -v hz="$CAN_SPI_HZ" '/^dtoverlay=mcp2515/ && !done {
                if ($0 ~ /spimaxfrequency=[0-9]+/) sub(/spimaxfrequency=[0-9]+/, "spimaxfrequency=" hz); else $0 = $0 ",spimaxfrequency=" hz
                done = 1 } { print }' "$BOOT_DIR/config.txt" > "$BOOT_DIR/config.txt.frogdash-tmp" &&
            sync && mv "$BOOT_DIR/config.txt.frogdash-tmp" "$BOOT_DIR/config.txt" && sync; then
        step "CAN board: SPI speed" done "$((CAN_SPI_HZ / 1000000)) MHz from the next start (was $(printf '%s\n' "$can_line" | sed -n 's/.*spimaxfrequency=\([0-9]*\).*/\1/p' | awk '{printf "%g", $1 / 1000000}') MHz)"
        reboot_note=". Restart the Pi to apply the new boot settings"
    else
        rm -f "$BOOT_DIR/config.txt.frogdash-tmp"
        step "CAN board: SPI speed" failed "Could not change $BOOT_DIR/config.txt"
    fi
fi
# --- CAN bus speed: the profile's (ecu.bitrate; some ECUs run their CAN at 1 Mbit/s) ---
# frogdash-can.service brings can0 up at FD_CAN_BITRATE. A change only takes effect when the
# link is brought up again, so a can0 running at another speed is restarted here.
if [ -n "${FD_CAN_BITRATE:-}" ] && command -v ip >/dev/null 2>&1 && ip link show can0 >/dev/null 2>&1; then
    running=$(ip -details link show can0 2>/dev/null | sed -n 's/.*bitrate \([0-9][0-9]*\).*/\1/p' | head -n 1)
    if [ "$running" = "$FD_CAN_BITRATE" ]; then
        step "CAN bus speed" ok "$((FD_CAN_BITRATE / 1000)) kbit/s"
    elif systemctl restart frogdash-can.service >/dev/null 2>&1; then
        step "CAN bus speed" done "$((FD_CAN_BITRATE / 1000)) kbit/s (was ${running:-unknown})"
    else
        step "CAN bus speed" failed "Could not restart can0 at $((FD_CAN_BITRATE / 1000)) kbit/s"
    fi
fi
# rpi-eeprom-update checks for and applies a bootloader update at every start: 1.2 s of SD
# card reads while Chromium is reading its own (boot reports, October 2026). The bootloader
# works as it is; an update can still be applied by hand (sudo rpi-eeprom-update -a).
if ! systemctl is-enabled --quiet rpi-eeprom-update.service 2>/dev/null; then
    step "Start-up: bootloader update check" ok "Off"
elif systemctl disable rpi-eeprom-update.service >/dev/null 2>&1; then
    step "Start-up: bootloader update check" done "Switched off rpi-eeprom-update at start (1.2 s of disk work)"
else
    step "Start-up: bootloader update check" failed "Could not switch off rpi-eeprom-update"
fi
# e2scrub_reap looks for LVM snapshots, which this Pi does not use: 1.8 s of disk work at every start.
if ! systemctl is-enabled --quiet e2scrub_reap.service 2>/dev/null; then
    step "Start-up: unused disk check" ok "Off"
elif systemctl disable e2scrub_reap.service >/dev/null 2>&1; then
    step "Start-up: unused disk check" done "Switched off e2scrub_reap (1.8 s of disk work at every start)"
else
    step "Start-up: unused disk check" failed "Could not switch off e2scrub_reap"
fi
# Boot report from the Trixie card (October 2026): cloud-init held up the dash by 9-10 s at every
# start, and NetworkManager-wait-online took 9.4 s. Neither is needed once the Pi is set up.
start_off() {  # step name, unit, why
    if ! systemctl is-enabled --quiet "$2" 2>/dev/null; then step "$1" ok "Off"
    elif systemctl disable "$2" >/dev/null 2>&1; then step "$1" done "Switched off $2 ($3)"
    else step "$1" failed "Could not switch off $2"
    fi
}
# The updater checks for the internet itself; nothing in the car waits for it at start.
start_off "Start-up: network wait" NetworkManager-wait-online.service "up to 9 s at every start"
# Nothing in the dash uses Bluetooth.
start_off "Start-up: Bluetooth" bluetooth.service "not used by the dash"
# The login prompt on tty1 showed on the screen until the dash took over: the dash is on tty7.
# A keyboard login is still there with Ctrl+Alt+F2 (logind starts one when it is asked for).
start_off "Start-up: login text on the screen" getty@tty1.service "shown before the dash; Ctrl+Alt+F2 for a login"
# Wi-Fi radio on and a Wi-Fi country set. Without a country the built-in Wi-Fi stays blocked or
# limited (no 5 GHz: an iPhone hotspot without "Maximize Compatibility" is 5 GHz), and in the car
# it could not join the phone hotspot (November 2026). The profile's country (locale.wifi_country)
# is used; empty there means none was chosen yet. FROGDASH_WIFI_COUNTRY overrides both.
wanted_country=${FROGDASH_WIFI_COUNTRY:-${FD_WIFI_COUNTRY-US}}
if command -v iw >/dev/null 2>&1 && command -v raspi-config >/dev/null 2>&1; then
    rfkill unblock wifi >/dev/null 2>&1
    country=$(iw reg get 2>/dev/null | sed -n 's/^country \([A-Z0-9][A-Z0-9]\):.*/\1/p' | head -n 1)
    if [ -n "$country" ] && [ "$country" != 00 ]; then step "Wi-Fi country" ok "$country"
    elif [ -z "$wanted_country" ]; then step "Wi-Fi country" waiting "Not set: choose the country in the dash's Setup"
    elif raspi-config nonint do_wifi_country "$wanted_country" >/dev/null 2>&1; then
        step "Wi-Fi country" done "Set to $wanted_country: the built-in Wi-Fi can use every channel (5 GHz too)"
    else step "Wi-Fi country" failed "Could not set the Wi-Fi country (raspi-config nonint do_wifi_country)"
    fi
fi
# The profile's time zone (locale.timezone; the foxbody car is in Grand Junction, Colorado,
# and Imager had left it on Europe/London). GPS fixes UTC but cannot choose the local zone.
# Empty in the profile: the Pi's own is kept. FROGDASH_TIMEZONE overrides both.
if command -v timedatectl >/dev/null 2>&1; then
    zone=$(timedatectl show -p Timezone --value 2>/dev/null)
    wanted_zone=${FROGDASH_TIMEZONE:-${FD_TIMEZONE-America/Denver}}
    if [ -z "$wanted_zone" ]; then
        step "Time zone" ok "${zone:-Not set} (the Pi's own: choose another in the dash's Setup)"
    elif [ "$zone" != "$wanted_zone" ]; then
        if timedatectl set-timezone "$wanted_zone" >/dev/null 2>&1; then
            restart_screen=1; restart_dash=1
            step "Time zone" done "Set to $wanted_zone (was ${zone:-not set})"
        else step "Time zone" failed "Could not set the time zone to $wanted_zone"
        fi
    else step "Time zone" ok "$zone"
    fi
fi
# Wi-Fi power saving off: the adapters doze between packets, and a phone hotspot drops a client
# that does not answer, then the Pi joins again ("disconnects and comes back", November 2026).
powersave="$ETC/NetworkManager/conf.d/frogdash-wifi-powersave.conf"
if [ -d "$ETC/NetworkManager" ]; then
    wanted_ps='# Frogdash: Wi-Fi power saving off (dropped and rejoined the phone hotspot)
[connection]
wifi.powersave = 2'
    if [ "$(cat "$powersave" 2>/dev/null)" = "$wanted_ps" ]; then step "Wi-Fi power saving" ok "Off"
    elif mkdir -p "$ETC/NetworkManager/conf.d" && printf '%s\n' "$wanted_ps" > "$powersave"; then
        nmcli general reload conf >/dev/null 2>&1
        for dev in $(ls /sys/class/net 2>/dev/null | grep '^wlan'); do iw dev "$dev" set power_save off >/dev/null 2>&1; done
        step "Wi-Fi power saving" done "Switched off (from now on, every adapter)"
    else step "Wi-Fi power saving" failed "Could not write $powersave"
    fi
fi
# Raspberry Pi Imager's settings (user, Wi-Fi, SSH) are applied by cloud-init at the first start
# and kept; after that it only re-checks them, 9-10 s at every start. Its own off switch is a file.
CLOUD=${FROGDASH_CLOUD_DIR:-/etc/cloud}
if [ -d "$CLOUD" ]; then
    if [ -f "$CLOUD/cloud-init.disabled" ]; then step "Start-up: first-boot settings (cloud-init)" ok "Off"
    elif touch "$CLOUD/cloud-init.disabled"; then
        step "Start-up: first-boot settings (cloud-init)" done "Switched off: the Imager settings are kept (9-10 s at every start)"
    else step "Start-up: first-boot settings (cloud-init)" failed "Could not write $CLOUD/cloud-init.disabled"
    fi
fi

# --- Car signals wired to the Pi (system profile: signals; hardware/frogdash/inputs.py) ---
# Only in a car that uses them: turn, brake, lights or reverse on a Pi pin need libgpiod's
# Python module; a fuel sender on an ADS1115 needs I2C on.
if [ "${FD_GPIO_INPUTS:-0}" = 1 ]; then
    if have python3-libgpiod; then step "Car signals: Pi pins" ok "python3-libgpiod is installed"
    elif ! is_online; then step "Car signals: Pi pins" waiting "python3-libgpiod $NEEDS_NET"
    elif doing "Installing python3-libgpiod (car signals on Pi pins)" && install_packages python3-libgpiod && have python3-libgpiod; then
        step "Car signals: Pi pins" done "Installed python3-libgpiod"; restart_dash=1
    else step "Car signals: Pi pins" failed "Could not install python3-libgpiod"
    fi
fi
if [ "${FD_ADC_INPUTS:-0}" = 1 ]; then
    if grep -q '^dtparam=i2c_arm=on' "$BOOT_DIR/config.txt" 2>/dev/null; then step "Car signals: fuel sender (ADS1115)" ok "I2C is on"
    elif [ -f "$BOOT_DIR/config.txt" ] && { printf '\n[all]\n# Frogdash: I2C for the ADS1115 (fuel sender)\ndtparam=i2c_arm=on\n' >> "$BOOT_DIR/config.txt"; } && sync; then
        step "Car signals: fuel sender (ADS1115)" done "I2C switched on, from the next start"; reboot_note=". Restart the Pi to apply the new boot settings"
    else step "Car signals: fuel sender (ADS1115)" failed "Could not switch I2C on in $BOOT_DIR/config.txt"
    fi
fi
# --- Windows tuning (experimental; hardware/frogdash/wintune.py, tools/frogdash_wine.py) ---
# The ECU's Windows tuner on the dash through Wine (x86-64) and Box64, and USB sharing
# (USB/IP) for a cable that needs its maker's Windows driver, which Wine cannot load: a
# Windows PC on the dash's network attaches it and runs the tuner with the real driver.
# Only when chosen in the setup wizard (windows_tuner): Wine is about 75 MB, 300 MB unpacked.
if [ "${FD_WINDOWS_TUNER:-0}" = 1 ]; then
    # Box64 runs only on a kernel with 4 KB pages; the Pi 5's own kernel uses 16 KB.
    if [ "$(getconf PAGESIZE 2>/dev/null)" = 16384 ]; then
        if grep -q '^kernel=kernel8.img' "$BOOT_DIR/config.txt" 2>/dev/null; then
            step "Windows tuning: 4 KB kernel" waiting "Chosen: restart the Pi to use it"
        elif [ -f "$BOOT_DIR/config.txt" ] && { [ -f "$BOOT_DIR/config.txt.before-frogdash-kernel" ] || cp "$BOOT_DIR/config.txt" "$BOOT_DIR/config.txt.before-frogdash-kernel"; } &&
                printf '\n[all]\n# Frogdash: Box64 (Windows tuners) needs 4 KB memory pages\nkernel=kernel8.img\n' >> "$BOOT_DIR/config.txt" && sync; then
            step "Windows tuning: 4 KB kernel" done "The Pi 5 starts the 4 KB-page kernel from the next start"; reboot_note=". Restart the Pi to apply the new boot settings"
        else step "Windows tuning: 4 KB kernel" failed "Could not change $BOOT_DIR/config.txt"
        fi
    fi
    need=""
    for package in box64 xwayland usbip; do have $package || need="$need $package"; done
    if [ -z "$need" ]; then step "Windows tuning: Box64, display, USB sharing" ok "Installed"
    elif ! is_online; then step "Windows tuning: Box64, display, USB sharing" waiting "Missing$need: $NEEDS_NET"
    elif doing "Installing$need (Windows tuning)" && install_packages $need; then
        restart_screen=1; step "Windows tuning: Box64, display, USB sharing" done "Installed$need"
    else step "Windows tuning: Box64, display, USB sharing" failed "Could not install$need (Box64 comes with Debian 13 and later)"
    fi
    if [ -x "$WINE_DIR/wine/bin/wine" ]; then step "Windows tuning: Wine" ok "In $WINE_DIR/wine ($WINE_VERSION)"
    elif ! is_online; then step "Windows tuning: Wine" waiting "Not downloaded yet: $NEEDS_NET"
    else
        work=$(mktemp -d)
        doing "Downloading Wine $WINE_VERSION (about 75 MB)"
        if ! fetch "$WINE_URL" "$work/wine.tar.xz" 1800; then
            step "Windows tuning: Wine" failed "Download failed from github.com"
        elif [ "$(sha256sum "$work/wine.tar.xz" | cut -c1-64)" != "$WINE_SHA" ]; then
            step "Windows tuning: Wine" failed "The download is not the expected file, so it was not installed"
        elif mkdir -p "$WINE_DIR/unpack" && tar -xJf "$work/wine.tar.xz" -C "$WINE_DIR/unpack" --no-same-owner &&
                rm -rf "$WINE_DIR/wine" && mv "$WINE_DIR/unpack/"wine-* "$WINE_DIR/wine" && [ -x "$WINE_DIR/wine/bin/wine" ]; then
            chmod -R a+rX "$WINE_DIR"; step "Windows tuning: Wine" done "Installed Wine $WINE_VERSION in $WINE_DIR/wine"
        else
            step "Windows tuning: Wine" failed "Could not unpack into $WINE_DIR"
        fi
        rm -rf "$work" "$WINE_DIR/unpack"
    fi
    mkdir -p "$WINE_DIR/installers" 2>/dev/null && chmod 755 "$WINE_DIR" "$WINE_DIR/installers" 2>/dev/null
    user=$(kiosk_user)
    if [ -n "$user" ] && ! id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx dialout; then
        usermod -aG dialout "$user" >/dev/null 2>&1 && restart_screen=1
    fi
fi

# --- Dash options: the system profile becomes FROGDASH_ARGS, after a check ---
# The profile (sysconfig.to_args) is what the dash runs with, so an option is turned on or
# off by changing the profile (the dash's Setup), never by editing /etc/default/frogdash.
# A list the dash would refuse (a typo in extra_args) is not used: the dash keeps what it
# had. The file as it was before the first change is kept as frogdash.before-options.
DEFAULTS=$ETC/default/frogdash
if [ -z "${FD_ARGS+set}" ]; then
    step "Dash options" skipped "No system profile: the dash keeps the options it has"
else
    wanted=$FD_ARGS
    current=$(sed -n 's/^FROGDASH_ARGS="\(.*\)"[[:space:]]*$/\1/p' "$DEFAULTS" 2>/dev/null | tail -n 1)
    if [ "$wanted" = "$current" ]; then
        step "Dash options" ok "$wanted"
    elif printf '%s' "$wanted" | grep -q '[^A-Za-z0-9 ._/:=,-]'; then
        step "Dash options" failed "Not used: the profile's options have a character no option has"
    elif ! problem=$(cd "$REPO" && "$VENV_PY" -c 'import sys; from hardware.frogdash.server import options; options(sys.argv[1:])' $wanted 2>&1 >/dev/null); then
        step "Dash options" failed "Not used, the dash would refuse them: $(printf '%s' "$problem" | tail -n 1 | sed 's/^.*error: //')"
    else
        added=""; removed=""
        for word in $wanted; do case "$word" in --*) case " $current " in *" $word "*) ;; *) added="$added $word";; esac;; esac; done
        for word in $current; do case "$word" in --*) case " $wanted " in *" $word "*) ;; *) removed="$removed $word";; esac;; esac; done
        [ -f "$DEFAULTS.before-options" ] || [ ! -f "$DEFAULTS" ] || cp "$DEFAULTS" "$DEFAULTS.before-options"
        if { grep -v '^FROGDASH_ARGS=' "$DEFAULTS" 2>/dev/null; printf 'FROGDASH_ARGS="%s"\n' "$wanted"; } > "$DEFAULTS.tmp" &&
            chmod 644 "$DEFAULTS.tmp" && mv "$DEFAULTS.tmp" "$DEFAULTS"; then
            restart_dash=1
            step "Dash options" done "${added:+On:$added. }${removed:+Off:$removed. }Now: $wanted"
        else
            rm -f "$DEFAULTS.tmp"
            step "Dash options" failed "Could not write $DEFAULTS"
        fi
    fi
fi

# --- Terminal tab with sudo: only while --terminal is in /etc/default/frogdash ---
# A helper (tools/frogdash_terminal.py, socket-activated, root) runs each command as the
# screen user, so sudo works as at the keyboard. The dash service gets the group that may
# reach it through a drop-in; without --terminal both are taken away again.
dropin=$UNITS/frogdash.service.d/terminal.conf
if grep -qs -- '--terminal' "$ETC/default/frogdash"; then
    if [ -z "$user" ]; then
        step "Terminal with sudo" skipped "The dash screen service is not installed"
    else
        changed=""
        groupadd --system --force frogdash-terminal >/dev/null 2>&1
        for unit in frogdash-terminal.socket frogdash-terminal@.service; do
            cmp -s "$REPO/hardware/systemd/$unit" "$UNITS/$unit" || { cp "$REPO/hardware/systemd/$unit" "$UNITS/$unit" && changed=1; }
        done
        if ! cmp -s "$REPO/config/terminal-service.conf" "$dropin"; then
            mkdir -p "$UNITS/frogdash.service.d" && cp "$REPO/config/terminal-service.conf" "$dropin" && changed=1 && restart_dash=1
        fi
        [ -n "$changed" ] && systemctl daemon-reload
        if ! systemctl is-enabled --quiet frogdash-terminal.socket; then
            systemctl enable --now frogdash-terminal.socket >/dev/null 2>&1 && changed=1
        fi
        if [ -n "$changed" ]; then step "Terminal with sudo" done "Commands from the Terminal tab now run as $user, so sudo works"
        else step "Terminal with sudo" ok "Commands from the Terminal tab run as $user, so sudo works"
        fi
    fi
elif [ -f "$dropin" ]; then
    rm -f "$dropin"
    systemctl disable --now frogdash-terminal.socket >/dev/null 2>&1
    systemctl daemon-reload; restart_dash=1
    step "Terminal with sudo" done "Off, as --terminal is no longer set"
else
    step "Terminal with sudo" ok "Off (the Terminal is switched on in the system profile: terminal true)"
fi

# --- Module firmware: the newest published builds, kept ready to install over the CAN bus ---
# Only downloaded here. Installing is a button on the dash (Dash management > Software & power).
# A new module is one more firmware_file line.
firmware=$STATE/firmware
field() { sed -n "s/.*\"$1\": *\"\([0-9a-zA-Z]*\)\".*/\1/p" "$2" 2>/dev/null | head -n 1; }
firmware_file() {  # name on the Pi, step name, release URL, and the release's file name when not <name>-firmware
    asset=${4:-$1-firmware}
    on_pi=$(field build "$firmware/$1.json")
    [ -f "$firmware/$1.bin" ] || on_pi=""
    if ! is_online; then
        if [ -n "$on_pi" ]; then step "$2" ok "Build $on_pi is on the Pi (no internet to look for a newer one)"
        else step "$2" waiting "Not downloaded yet: $NEEDS_NET"
        fi
        return
    fi
    work=$(mktemp -d)
    doing "$2: looking for a newer build"
    fetch "$3/$asset.json" "$work/$1.json" 60
    newest=$(field build "$work/$1.json"); sum=$(field sha256 "$work/$1.json")
    if [ -z "$newest" ] || [ ${#sum} != 64 ]; then
        if [ -n "$on_pi" ]; then step "$2" ok "Build $on_pi is on the Pi (the published list could not be read)"
        else step "$2" waiting "No firmware has been published yet"
        fi
    elif [ -n "$on_pi" ] && [ "$sum" = "$(field sha256 "$firmware/$1.json")" ]; then
        step "$2" ok "Build $on_pi is the newest"
    elif fetch "$3/$asset.bin" "$work/$1.bin" && [ "$(sha256sum "$work/$1.bin" | cut -c1-64)" = "$sum" ]; then
        # The image first, its manifest last: the dash only offers an image whose manifest matches it.
        mkdir -p "$firmware" && chmod 755 "$firmware" && rm -f "$firmware/$1.json" &&
            cp "$work/$1.bin" "$firmware/$1.bin" && cp "$work/$1.json" "$firmware/$1.json" &&
            chmod 644 "$firmware/$1.bin" "$firmware/$1.json"
        step "$2" done "Downloaded build $newest: install it under Dash management, Software and power"
    else
        step "$2" failed "Build $newest did not download or did not match its checksum"
    fi
    rm -rf "$work"
}
module_firmware() {  # profile switch (1, 0 or unset: on), then firmware_file's arguments
    if [ "$1" = 0 ]; then step "$3" skipped "Not in this car (system profile)"; else shift; firmware_file "$@"; fi
}
module_firmware "${FD_GATEWAY:-1}" gateway "Gateway firmware file" "$GATEWAY_FW_URL"
module_firmware "${FD_TAILLIGHTS:-1}" taillights "Taillight firmware file" "$TAILLIGHT_FW_URL"
# For the ESP32 water/meth board, installed over CAN from the dash.
module_firmware "${FD_WATERMETH:-1}" watermeth "Water/meth firmware file" "$WATERMETH_FW_URL"
# And for the PCB: both are kept, so the dash can send either (its board setting chooses).
module_firmware "${FD_WATERMETH:-1}" watermeth-pcb "Water/meth PCB firmware file" "$WATERMETH_PCB_FW_URL" WaterMethPCBFrogDash
module_firmware "${FD_ENGINE_SENSORS:-1}" engine_sensors "Engine sensors firmware file" "$ENGINE_SENSORS_FW_URL" engine-sensors-firmware

# --- Phone hotspot: the dash's own Wi-Fi network for logs, faults and updates from a phone ---
# Off until switched on under Controls > Wi-Fi. Made on a Wi-Fi adapter the dash cam does
# not use, with a password generated on the Pi and shown only on the dash.
hotspot=$ETC/frogdash/hotspot.json
if ! command -v nmcli >/dev/null 2>&1; then
    step "Phone hotspot" skipped "NetworkManager is not installed"
else
    made=""; problem=""
    if [ ! -f "$hotspot" ]; then
        # An adapter the dash cam does not use if there is one. Otherwise the dash cam's own:
        # the hotspot has priority, and the cameras are off while it is switched on.
        camera=$(nmcli -g connection.interface-name con show dashcam 2>/dev/null)
        chosen=""; shared=""
        for device in $(nmcli -t -f DEVICE,TYPE dev 2>/dev/null | awk -F: '$2=="wifi"{print $1}'); do
            [ "$(LC_ALL=C nmcli -g WIFI-PROPERTIES.AP device show "$device" 2>/dev/null)" = yes ] || continue
            if [ "$device" = "$camera" ]; then shared=$device; else chosen=$device; break; fi
        done
        [ -n "$chosen" ] || chosen=$shared
        if [ -z "$chosen" ]; then problem="waiting"
        elif python3 "$REPO/tools/setup_hotspot.py" --interface "$chosen" --ssid "${FD_HOTSPOT_NAME:-Foxbody Dash}" >/dev/null 2>&1 && [ -f "$hotspot" ]; then made=1
        else problem="failed"
        fi
    fi
    if [ "$problem" = waiting ]; then
        step "Phone hotspot" waiting "No Wi-Fi adapter that can be a hotspot was found"
    elif [ "$problem" = failed ]; then
        step "Phone hotspot" failed "Could not create the hotspot on $chosen"
    else
        if ! { [ -f "$UNITS/frogdash-hotspot.service" ] && systemctl is-enabled --quiet frogdash-hotspot.service; }; then
            install_unit frogdash-hotspot frogdash-hotspot.service && made=1
        fi
        # Lets the dash service talk to the hotspot helper; it takes effect when the dash restarts.
        if ! cmp -s "$REPO/config/hotspot-service.conf" "$UNITS/frogdash.service.d/hotspot.conf"; then
            mkdir -p "$UNITS/frogdash.service.d" && cp "$REPO/config/hotspot-service.conf" "$UNITS/frogdash.service.d/hotspot.conf" &&
                systemctl daemon-reload && made=1 && restart_dash=1
        fi
        if [ -n "$made" ]; then step "Phone hotspot" done "Ready: switch it on under Controls, Wi-Fi"
        else step "Phone hotspot" ok "Ready: switch it on under Controls, Wi-Fi"
        fi
    fi
fi

# --- System log kept across restarts (for the reports uploaded after an update) ---
if [ -d "$ETC/systemd" ]; then
    if cmp -s "$REPO/config/journald-frogdash.conf" "$ETC/systemd/journald.conf.d/frogdash.conf"; then
        step "System log kept" ok "Kept across restarts, at most 150 MB"
    elif mkdir -p "$ETC/systemd/journald.conf.d" && cp "$REPO/config/journald-frogdash.conf" "$ETC/systemd/journald.conf.d/frogdash.conf"; then
        systemctl restart systemd-journald >/dev/null 2>&1
        step "System log kept" done "Kept across restarts from now on, at most 150 MB"
    else
        step "System log kept" failed "Could not install the journal setting"
    fi
fi

# --- Dash cam Wi-Fi only while the engine runs ---
# The Wi-Fi keeper (tools/frogdash_netkeeper.sh) brings the dash cam connection up when the
# engine is running and lets it go when it is off, so a saved home Wi-Fi or phone hotspot
# can connect for updates and SSH. For that the dash cam profile must not connect itself.
if command -v nmcli >/dev/null 2>&1 && nmcli -t -f NAME con show 2>/dev/null | grep -qx dashcam; then
    if [ "$(nmcli -g connection.autoconnect con show dashcam 2>/dev/null)" = no ]; then
        step "Dash cam Wi-Fi" ok "Joined only while the engine runs"
    elif nmcli con modify dashcam connection.autoconnect no >/dev/null 2>&1; then
        step "Dash cam Wi-Fi" done "Joined only while the engine runs; with it off the adapter is free for other networks"
    else
        step "Dash cam Wi-Fi" failed "Could not change the dash cam connection"
    fi
else
    step "Dash cam Wi-Fi" skipped "No dash cam connection on this Pi"
fi
# The keeper runs the script it started with: a new version of it takes over now.
keeper=$(sha256sum "$REPO/tools/frogdash_netkeeper.sh" 2>/dev/null | cut -c1-12)
if [ -n "$keeper" ] && [ "$keeper" != "$(cat "$STATE/netkeeper-stamp" 2>/dev/null)" ]; then
    systemctl try-restart frogdash-netkeeper.service >/dev/null 2>&1
    echo "$keeper" > "$STATE/netkeeper-stamp"
fi

# A new display package or group reaches the screen only when its session starts again.
[ -n "$restart_screen" ] && [ -n "$user" ] && systemctl try-restart "frogdash-console@$user.service" >/dev/null 2>&1

write_status false
# The dash picks up its new permission on a restart. Last, so the status above is what it reads.
[ -n "$restart_dash" ] && systemctl restart frogdash.service >/dev/null 2>&1
[ -n "$did" ] && echo "Set up: $did$reboot_note"
exit 0
