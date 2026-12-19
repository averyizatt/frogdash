/* Production client: values come exclusively from the local state service. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  let snapshot = {values: {}, modules: {}, events: [], transport: {}};
  let connected = false, lastMessage = 0, retry = 250, ws;
  let commandSeq = 0, testRequested = false, lastControlResult = '';
  const commands = new Map();
  const absent = {value: null, quality: 'unavailable'};
  const qualityNames = {live: 'Live', stale: 'Stale', unavailable: 'No signal', fault: 'Fault'};
  const instrumentCards = [...document.querySelectorAll('[data-signal]')];
  const moduleNames = {taillights: 'LIGHTING', comfort: 'COMFORT', watermeth: 'WATER / METH', engine_sensors: 'ENGINE SENSORS', knock: 'KNOCK'};
  for (const [name, label] of Object.entries(moduleNames)) {
    const tag = document.createElement('span'); tag.className = 'module-tag'; tag.dataset.module = name;
    const title = document.createElement('span'); title.textContent = label;
    const state = document.createElement('b'); state.textContent = 'No signal';
    tag.append(title, state); $('module-strip').append(tag);
  }
  function signal(key) {
    const v = snapshot.values[key] || absent;
    return connected ? v : {...v, quality: v.value === null ? 'unavailable' : 'stale'};
  }
  function live(key) { const v = signal(key); return v.quality === 'live' ? v.value : null; }
  function display(id, key, digits = 0, convert = v => v) {
    const el = $(id), v = signal(key);
    el.dataset.quality = v.quality;
    el.title = `${key}: ${v.quality}`;
    const value = v.quality === 'live' ? convert(v.value) : null;
    el.textContent = value === null ? '—' :
      typeof value === 'number' ? value.toFixed(digits) : value;
    return value;
  }
  // Speed on the screen, smoothed: a GPS receiver that does not see the sky well jumps several
  // mph between fixes (November 2026). The logs and the race timer keep the receiver's own
  // readings. A single wild reading is dropped (the middle of the last three), the needle moves
  // no faster than a car can (about 20 km/h a second up, 35 down), and what is left is eased.
  const speedo = {raw: [], value: null, at: 0, stamp: null};
  function smoothSpeed(sample, stamp) {
    if (!sample || sample.quality !== 'live' || typeof sample.value !== 'number' || !isFinite(sample.value)) {
      speedo.raw = []; speedo.value = null;
      return sample;
    }
    // The same reading again (the receiver reports a few times a second, the screen updates more
    // often): the needle holds until a new one.
    if (stamp !== undefined && stamp === speedo.stamp && speedo.value !== null) return {...sample, value: speedo.value < 2 ? 0 : speedo.value};
    speedo.stamp = stamp;
    const now = performance.now();
    speedo.raw = [...speedo.raw.slice(-2), sample.value];
    const middle = [...speedo.raw].sort((a, b) => a - b)[Math.floor(speedo.raw.length / 2)];
    if (speedo.value === null) speedo.value = middle;
    else {
      const dt = Math.min((now - speedo.at) / 1000, 1);
      // Eased toward the reading, and that step itself no bigger than a car's acceleration.
      speedo.value += clamp((middle - speedo.value) * (1 - Math.exp(-dt / .6)), -35 * dt, 20 * dt);
    }
    speedo.at = now;
    return {...sample, value: speedo.value < 2 ? 0 : speedo.value};
  }
  function bar(id, value, min, max) {
    $(id).style.width = `${value === null ? 0 : clamp((value - min) / (max - min) * 100, 0, 100)}%`;
  }
  function render() {
    window.dispatchEvent(new CustomEvent('frogdash-state', {detail: {snapshot, connected}}));
    const replay = snapshot.mode === 'replay';
    const demo = snapshot.mode === 'demo';
    $('connection').textContent = !connected ? 'DISCONNECTED — reconnecting' :
      `${demo ? 'DEMO — simulated data' : replay ? 'REPLAY — recorded data' : 'CAN'} · ${snapshot.transport.status || 'waiting'}`;
    const sourceState = !connected || !snapshot.transport.connected ? 'offline' : demo ? 'demo' : replay ? 'replay' : 'live';
    $('connection-summary').dataset.state = sourceState;
    $('connection-summary').textContent = sourceState === 'live' ? 'LIVE CAN' : sourceState === 'demo' ? 'DEMO · SIMULATED' : sourceState === 'replay' ? 'REPLAY · RECORDED' : connected ? 'CAN OFFLINE' : 'DISCONNECTED';
    if (demo && sourceState === 'offline') $('connection-summary').textContent = 'DEMO · OFFLINE';
    $('connection-summary').hidden = sourceState === 'live'; // Normal running needs no label; faults still show.
    const recording = snapshot.recording || {state: 'disabled'};
    const recordingState = !connected ? 'unknown' : recording.state;
    $('recording-badge').dataset.state = recordingState;
    $('recording-badge').textContent = demo ? 'LOG DEMO' : recordingState === 'recording' ? `REC ${recording.hz} Hz` : recordingState === 'error' ? 'LOG ERROR' : recordingState === 'disabled' ? 'LOG OFF' : 'LOG WAIT';
    $('recording-badge').title = recording.error || recording.file || 'MLG recording status';
    $('recording-badge').hidden = recordingState !== 'error';
    $('log-status').textContent = demo ? 'Preview only — no files are recorded here.' : !connected ? 'Connection lost — recording status unknown.' :
      recordingState === 'recording' ? `${recording.file} · ${recording.rows} samples · ${recording.dropped} dropped` :
      recordingState === 'error' ? `Recording paused: ${recording.error}` : recordingState === 'disabled' ? 'Recording disabled. Enable a log directory in the service configuration.' : 'Waiting for recorder';
    // Module status lives under Sensors; flag the Sensors icon when any module is not live.
    // Only the modules this car has are in snapshot.modules (the system profile).
    $('diagnostics-launch').dataset.warning = String([...$('module-strip').children].some(tag => tag.dataset.module in snapshot.modules && tag.dataset.quality && tag.dataset.quality !== 'live'));
    for (const tag of $('module-strip').children) {
      const quality = connected ? (snapshot.modules[tag.dataset.module] || 'unavailable') : 'stale';
      tag.dataset.quality = quality;
      tag.hidden = !(tag.dataset.module in snapshot.modules);
      tag.querySelector('b').textContent = quality === 'live' ? 'Online' : quality === 'stale' ? 'Offline' : 'No signal';
    }
    for (const card of instrumentCards) {
      const v = signal(card.dataset.signal);
      card.dataset.quality = v.quality;
      const label = card.querySelector('.quality-label');
      if (label) label.textContent = qualityNames[v.quality] || v.quality;
    }
    $('source-health').textContent = Object.entries(snapshot.modules).map(([k, v]) => `${k.toUpperCase()} ${connected ? v : 'stale'}`).join(' · ');
    if (snapshot.gps) $('connection').textContent += ` · ${snapshot.gps.status} · GPS TX: ${snapshot.gps.tx_status}`;
    if (snapshot.runtime) $('connection').textContent += ` · Engine RPM 0x309: ${snapshot.runtime.status}`;
    const rpm = display('rpm-value', 'engine.rpm');
    $('rpm-bar-fill').setAttribute('stroke-dasharray', `${rpm === null ? 0 : clamp(rpm / 7000 * 100, 0, 100)} 100`);
    document.querySelector('.tach').dataset.tone = rpm !== null && rpm >= 6000 ? 'danger' : 'normal';
    display('speed-digits', 'vehicle.speed_kph', 0, window.FrogdashUnits.distance);
    document.body.dataset.speedLive = live('vehicle.speed_kph') !== null;
    const gpsState = snapshot.gps?.diagnosis?.state;
    renderSpeedProblem(gpsState);
    $('gps-sats').textContent = live('vehicle.speed_kph') === null ? ({'no-gpsd': 'GPS · SERVICE NOT RUNNING', silent: 'GPS · RECEIVER NOT FOUND',
        deaf: 'GPS · NO SATELLITES HEARD', weak: 'GPS · SIGNAL TOO WEAK', searching: 'GPS · FINDING POSITION'})[gpsState] || 'GPS · NO LIVE FIX' :
      live('nav.speed_source') === 'wheel' && snapshot.gps ? 'WHEEL SPEED · GPS LOST' :
      live('nav.speed_source') === 'held' ? 'GPS SPEED · HOLDING' :
      `GPS SPEED${live('gps.satellites') === null ? '' : ' · ' + live('gps.satellites') + ' SAT'}`;
    const temp = window.FrogdashUnits.temperature;
    bar('coolant-fill', display('coolant-val', 'engine.coolant_c', 0, temp), temp((100 - 32) / 1.8), temp((250 - 32) / 1.8));
    document.querySelector('[data-signal="engine.coolant_c"]').dataset.tone = live('engine.coolant_c') !== null && live('engine.coolant_c') >= (snapshot.drive?.settings?.coolant_c ?? 112) ? 'danger' : 'normal';
    bar('iat-fill', display('iat-val', 'engine.iat_c', 0, temp), temp(-32 / 1.8), temp(168 / 1.8));
    bar('fuel-fill', display('fuel-val', 'vehicle.fuel_pct'), 0, 100);
    display('boost-val', 'engine.boost_kpa', 1, window.FrogdashUnits.boost);
    const boost = live('engine.boost_kpa') === null ? null : live('engine.boost_kpa') * .145037738;
    const boostPosition = boost === null ? 100 / 3 : clamp((boost + 15) / 45 * 100, 0, 100);
    $('boost-fill').style.left = `${Math.min(100 / 3, boostPosition)}%`;
    $('boost-fill').style.width = `${Math.abs(boostPosition - 100 / 3)}%`;
    $('boost-fill').style.background = boost !== null && boost < 0 ? 'var(--blue)' : 'var(--accent)';
    $('boost-state').textContent = boost === null ? qualityNames[signal('engine.boost_kpa').quality] : boost < 0 ? 'VACUUM' : 'BOOST';
    bar('batt-fill', display('batt-val', 'vehicle.battery_v', 1), 10, 16);
    bar('fuelp-fill', display('fuelp-val', 'engine.fuel_pressure_psi', 1, window.FrogdashUnits.pressure), 0, window.FrogdashUnits.pressure(100));
    bar('oilp-fill', display('oilp-val', 'engine.oil_pressure_psi', 1, window.FrogdashUnits.pressure), 0, window.FrogdashUnits.pressure(100));
    display('ego-val', 'engine.ego_correction_pct', 1, n => n - 100);
    const afr = display('afr-val', 'engine.afr', 1);
    $('afr-lambda').textContent = afr === null ? '—' : (afr / 14.7).toFixed(2);
    const target = display('afr-target', 'ecu.afr_target', 1);
    $('afr-state').textContent = afr === null ? qualityNames[signal('engine.afr').quality] : target === null ? 'Target unavailable' :
      Math.abs(afr - target) < .25 ? 'At target' : afr < target ? 'Below target' : 'Above target';
    $('afr-pointer').hidden = afr === null;
    if (afr !== null) $('afr-pointer').style.left = `${clamp((afr - 10) / 8 * 100, 0, 100)}%`;
    $('afr-target-marker').hidden = target === null;
    if (target !== null) $('afr-target-marker').style.left = `${clamp((target - 10) / 8 * 100, 0, 100)}%`;
    display('meth-state-pill', 'meth.state');
    $('meth-state-pill').dataset.state = live('meth.state') || 'UNKNOWN';
    // The tile lights up while the pump runs. Current controller firmware reports the
    // pump itself; older firmware only says it is spraying or testing.
    const tune = snapshot.meth_tune, methState = live('meth.state');
    const pumpOn = connected && (tune?.supported ? !!tune.pump_on : methState === 'SPRAYING' || (methState === 'TEST' && live('meth.duty_pct') > 0));
    const pump = pumpOn ? 'on' : connected && methState === 'SPRAYING' ? 'paused' : 'off';
    if ($('meth-cell').dataset.pump !== pump) $('meth-cell').dataset.pump = pump;
    if (pumpOn) $('meth-state-pill').textContent = methState === 'TEST' ? 'TEST · PUMP ON' : 'PUMP ON';
    else if (pump === 'paused') $('meth-state-pill').textContent = 'INJECTING · PUMP RESTING';
    display('meth-duty-val', 'meth.duty_pct');
    display('meth-tank-val', 'meth.tank_pct');
    display('meth-flow-pill', 'meth.flow');
    $('meth-flow-pill').dataset.flow = live('meth.flow') || 'UNKNOWN';
    const flags = live('meth.fault_flags');
    $('meth-faults').textContent = flags ? 'FAULT' : '';
    for (const side of ['left', 'right']) {
      const v = signal(`lighting.turn_${side}`);
      $(`turn-${side}`).dataset.on = connected && v.quality === 'live' && v.value ? 'true' : 'false';
      $(`turn-${side}`).title = `Turn signal: ${v.quality}`;
    }
    // High beam and parking brake: shown only in a car with a source for them (the wizard's
    // car signals page), so a car without them keeps its indicators as they were.
    for (const name of ['highbeam', 'parking_brake']) $(`icon-${name}`).hidden = snapshot.features?.[name] !== true;
    for (const name of ['brake', 'running', 'reverse', 'highbeam', 'parking_brake']) {
      const v = signal(`lighting.${name}`), icon = $(`icon-${name}`);
      icon.classList.toggle('on', v.quality === 'live' && v.value === true);
      icon.dataset.quality = v.quality;
      icon.title = `${name}: ${v.quality === 'live' ? v.value ? 'ON' : 'OFF' : v.quality}`;
    }
    const warnings = [];
    if (!connected) warnings.push('DATA CONNECTION LOST');
    else if (!snapshot.transport.connected) warnings.push('CAN OFFLINE');
    if (snapshot.gps?.conflict) warnings.push('GPS TRANSMITTER CONFLICT');
    if (snapshot.drive) warnings.push(...snapshot.drive.alerts.filter(a => a.active || a.latched).map(a => a.key === 'meth' && a.active ? methFaultTitle(flags) : a.title));
    else {
      if (live('knock.critical')) warnings.push('KNOCK CRITICAL');
      else if (live('knock.warning')) warnings.push('KNOCK WARNING');
      if (flags || live('meth.state') === 'FAULT') warnings.push(methFaultTitle(flags));
      if (live('engine.coolant_c') !== null && live('engine.coolant_c') >= 112) warnings.push('COOLANT HIGH');
    }
    const engineRunning = Number.isFinite(rpm) && rpm > 0;
    const bad = Object.entries(snapshot.values).filter(([key, v]) => {
      if (key.startsWith('race.') || v.quality !== 'fault') return false;
      // The water/meth controller's and the engine sensor module's need a running engine before they
      // raise the generic banner. Keep their actual fault quality in diagnostics.
      // Missing ECU MAP is separate: the Pi already gates that fault on GPS motion.
      const missingMap = key === 'engine.boost_kpa' && (flags & 2);
      const waterMethSensor = v.source_id === 0x300 || v.source_id === 0x303 || v.source_id === 0x313;
      return !waterMethSensor || missingMap || engineRunning;
    }).map(([key]) => sensorName(key));
    // Which sensor: the banner names them (two at most, then how many more), so there is
    // something to look for under Sensors > Signals.
    if (bad.length) warnings.push('SENSOR FAULT: ' + [...new Set(bad)].slice(0, 2).join(', ') + (new Set(bad).size > 2 ? ` +${new Set(bad).size - 2}` : ''));
    $('warn-banner').hidden = warnings.length === 0;
    $('warn-banner').textContent = warnings.join(' · ');
    renderControls();
    if ($('diagnostics').open) renderDiagnostics();
    window.frogdashRendered = (window.frogdashRendered || 0) + 1;
    if (window.frogdashFirstFrameMs === undefined) window.frogdashFirstFrameMs = performance.now();   // For the reports
    updateUnits();
    window.FrogdashInstruments?.render(snapshot, connected);
  }

  function updateUnits() {
    const u = window.FrogdashUnits;
    document.querySelector('.speed-readout .unit').textContent = u.speedUnit;
    for (const [selector, unit, scales] of [
      ['.boost-gauge', u.metric ? 'kPa' : 'psi', [-15,0,15,30].map(u.pressure)],
      ['[data-signal="engine.coolant_c"]', u.metric ? '\u00b0C' : '\u00b0F', [u.temperature((100-32)/1.8),u.temperature((250-32)/1.8)]],
      ['[data-signal="engine.iat_c"]', u.metric ? '\u00b0C' : '\u00b0F', [u.temperature(-32/1.8),u.temperature(168/1.8)]],
      ['[data-signal="engine.oil_pressure_psi"]', u.metric ? 'kPa' : 'psi', [0,u.pressure(100)]],
      ['[data-signal="engine.fuel_pressure_psi"]', u.metric ? 'kPa' : 'psi', [0,u.pressure(100)]]
    ]) { const card = document.querySelector(selector); card.querySelector('.unit').textContent = unit; [...card.querySelectorAll('.scale-labels span')].forEach((n,i) => n.textContent = Math.round(scales[i])); }
  }
  // No speed: say why, right where the speed would be, and what the dash is trying.
  const SPEED_PROBLEMS = {
    'no-gpsd': 'GPS SERVICE NOT RUNNING', silent: 'GPS RECEIVER NOT FOUND', deaf: 'NO SATELLITES HEARD',
    weak: 'GPS SIGNAL TOO WEAK', searching: 'FINDING POSITION', starting: 'GPS STARTING',
    jammed: 'GPS INTERFERENCE', antenna: 'GPS ANTENNA FAULT'};
  function renderSpeedProblem(gpsState) {
    const gps = snapshot.gps, missing = connected && live('vehicle.speed_kph') === null;
    let title = '', detail = '', trying = '';
    if (missing && snapshot.mode !== 'demo') {
      title = gps ? SPEED_PROBLEMS[gpsState] || 'NO GPS SPEED' : 'NO SPEED SOURCE';
      detail = gps ? gps.diagnosis?.text || '' : 'No speed on the CAN bus (0x203), and the USB GPS is not enabled (--gpsd)';
      const recovery = gps?.recovery;
      if (recovery?.trying) trying = `Trying: ${recovery.trying.text} (step ${recovery.trying.step} of ${recovery.trying.steps})`;
      else if (recovery?.helper === 'missing' && recovery.kind === 'silent') trying ='Automatic recovery needs the GPS helper: see Sensors > System check';
      else if (recovery?.exhausted) trying = gps.diagnosis?.fix || '';
      else if (recovery?.kind && recovery.next_in_s !== null) trying = `Next try in ${recovery.next_in_s} s`;
    }
    for (const box of document.querySelectorAll('.speed-problem')) {
      if (box.hidden !== !title) box.hidden = !title;
      const [head, body, foot] = box.children;
      if (head.textContent !== title) head.textContent = title;
      if (body.textContent !== detail) body.textContent = detail;
      if (foot.textContent !== trying) foot.textContent = trying;
      box.closest('.speed, [data-speed-card]')?.classList.toggle('has-speed-problem', !!title);
    }
  }
  // engine.oil_pressure_psi -> OIL PRESSURE
  function sensorName(key) {
    return key.split('.').pop().replace(/_(psi|kpa|c|f|pct|v|ms)$/, '').replace(/_/g, ' ').toUpperCase();
  }
  function renderDiagnostics() {
    const notFitted = snapshot.analog?.not_fitted || [];
    $('not-fitted').hidden = notFitted.length === 0;
    $('not-fitted-list').textContent = notFitted.map(k => sensorName(k).toLowerCase()).join(', ');
    $('module-health').textContent = $('source-health').textContent + ` · ${snapshot.transport.received || 0} received · ${snapshot.transport.malformed || 0} malformed`;
    const filter = $('signal-filter').value.toLowerCase().trim();
    $('signals').replaceChildren(...Object.keys(snapshot.values).filter(key => key.toLowerCase().includes(filter)).sort().map(key => {
      const v = signal(key), row = document.createElement('tr');
      row.dataset.quality = v.quality;
      const reading = typeof v.value === 'number' ? Number(v.value.toFixed(3)) : v.value;
      for (const text of [key, reading ?? '—', qualityNames[v.quality], v.source || (v.source_id == null ? '—' : `0x${v.source_id.toString(16).toUpperCase()}`)]) {
        const cell = document.createElement('td'); cell.textContent = text; row.append(cell);
      }
      return row;
    }));
    $('fault-history').textContent = snapshot.events.slice(-15).map(e => `${new Date(e.timestamp_ms).toLocaleTimeString()} 0x${e.id.toString(16).toUpperCase()} ${JSON.stringify(e.values)}`).join('\n') || 'No events received';
  }
  function disconnect() {
    connected = false;
    if (commands.size) {
      $('command-result').textContent = 'Connection lost; command outcome unknown. Check live telemetry after reconnect.';
      $('command-result').dataset.status = 'unknown';
    }
    for (const timer of commands.values()) clearTimeout(timer);
    commands.clear(); testRequested = false;
    render();
  }
  // The screens this car has (the system profile, sysconfig.ui_features): a button tagged
  // data-feature="map" is hidden while the map is off. No features (the preview, an older
  // service) shows everything. The profile's units are this display's until it picks its own.
  let featuresShown = '';
  function applyFeatures(features) {
    const key = JSON.stringify(features || null);
    if (key === featuresShown) return;
    featuresShown = key;
    document.querySelectorAll('[data-feature]').forEach(node => { node.hidden = !!features && features[node.dataset.feature] === false; });
    if (features?.units && localStorage.getItem('frogdash.units.v1') === null) window.FrogdashUnits?.set(features.units);
  }
  function connect() {
    ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/state`);
    ws.onmessage = event => {
      try {
        const next = JSON.parse(event.data);
        if (next.type === 'command_result') {
          clearTimeout(commands.get(next.request_id)); commands.delete(next.request_id);
          $('command-result').textContent = `${next.status.toUpperCase()}: ${next.message}`;
          $('command-result').dataset.status = next.status;
          renderControls();
          return;
        }
        if (next.type !== 'state' || !next.values || !next.transport) return;
        // The preview's simulated speed is smooth already, and its readings carry no time of their own.
        const speed = next.values['vehicle.speed_kph'];
        if (speed && next.mode !== 'demo') next.values['vehicle.speed_kph'] = smoothSpeed(speed, speed.timestamp_ms ?? next.timestamp_ms);
        snapshot = next; connected = true; lastMessage = performance.now(); retry = 250;
        applyFeatures(next.features);
        render();
      } catch { ws.close(); }
    };
    ws.onerror = () => ws.close();
    ws.onclose = () => { disconnect(); setTimeout(connect, retry); retry = Math.min(retry * 2, 5000); };
  }
  let logsPending = false;
  async function loadLogs() {
    if (logsPending) return;
    if (snapshot.mode === 'demo' || !snapshot.recording?.enabled) { $('log-files').replaceChildren(); return; }
    logsPending = true;
    try {
      const response = await fetch('/logs', {signal: AbortSignal.timeout(3000)});
      if (!response.ok) throw new Error('Could not list logs');
      const listing = await response.json();
      $('log-files').replaceChildren(...listing.files.map(file => {
        const item = document.createElement('li');
        const name = document.createElement(file.active ? 'span' : 'a');
        name.textContent = file.name;
        if (!file.active) { name.href = `/logs/${encodeURIComponent(file.name)}`; name.download = file.name; }
        const size = document.createElement('span');
        size.textContent = `${(file.bytes / 1048576).toFixed(1)} MiB${file.active ? ' · Recording — available after rotation' : ''}`;
        item.append(name, size); return item;
      }));
      if (!listing.files.length) $('log-files').textContent = 'No saved logs yet.';
    } catch { $('log-files').textContent = 'Log list unavailable. Try Refresh files.'; }
    finally { logsPending = false; }
  }
  $('refresh-logs').onclick = loadLogs;
  // A sensor taken out for good: forget which inputs are fitted (fitted.py). It is learnt
  // again from the next drive; until then a working sensor's faults show as "not fitted".
  $('forget-sensors').onclick = async () => {
    const response = await fetch('/sensors/forget', {method: 'POST'}).catch(() => null);
    $('forget-sensors').textContent = response?.ok ? 'Forgotten: learnt again as they read' : 'Not done: no connection';
  };
  $('diagnostics-launch').onclick = () => { $('diagnostics').showModal(); renderDiagnostics(); loadLogs(); };
  $('diagnostics-close').onclick = () => $('diagnostics').close();
  $('signal-filter').addEventListener('input', renderDiagnostics);
  // Name the water/meth fault instead of a bare "fault" (bits from the controller firmware).
  function methFaultTitle(flags) {
    return flags & 1 ? 'WATER/METH OFF: TANK LEVEL SENSOR LOW' : flags & 2 ? 'WATER/METH OFF: NO MANIFOLD PRESSURE'
      : flags & 8 ? 'WATER/METH: OVERBOOST EMERGENCY' : flags & 16 ? 'WATER/METH OFF: INVALID SETTING' : 'WATER/METH FAULT';
  }
  window.FrogdashMethFault = methFaultTitle;
  function renderControls() {
    const controls = snapshot.controls || {reasons: {}};
    $('control-connection').textContent = !connected ? 'Disconnected — controls unavailable' :
      snapshot.mode === 'demo' ? 'DEMO — simulated controls, no vehicle connection' : snapshot.mode === 'replay' ? 'REPLAY — controls unavailable' : !snapshot.transport.connected ? 'CAN offline — controls unavailable' : 'Connected to vehicle controllers';
    for (const button of document.querySelectorAll('[data-action]')) {
      const action = button.dataset.action;
      const disarm = action === 'meth.arm' && button.dataset.value === '0';
      const benchOff = action === 'meth.bench' && button.dataset.value === '0';
      const stop = disarm || benchOff || action === 'meth.stop';
      const reason = controls.reasons[disarm ? 'meth.disarm' : benchOff ? 'meth.bench_off' : action];
      button.disabled = !connected || snapshot.mode === 'replay' || !!reason || (!stop && commands.size > 0);
      button.title = reason || '';
    }
    const text = key => live(key) ?? '—';
    const linePsi = live('meth.line_psi');
    $('meth-live-summary').textContent = `${text('meth.state')} · Pump ${text('meth.duty_pct')}% · Tank ${text('meth.tank_pct')}% · Flow ${text('meth.flow')}` +
      (linePsi === null ? '' : ` · Line ${pressureText(linePsi)}`);
    renderMethBoard(linePsi, controls);
    $('meth-control-reason').textContent = controls.reasons['meth.arm'] ||
      (controls.meth_remembered ? 'Stays armed: the dash arms the controller again after every start, until you press Disarm.' : 'Ready for commands. Live state updates from the module.');
    $('test-control-reason').textContent = controls.test_active ? 'Pump test active — stops automatically after 3 seconds.' :
      controls.reasons['meth.test'] || 'Test ready. Closing this panel or losing the connection stops the test.';
    const knockEnabled = live('knock.enabled');
    $('knock-live-summary').textContent = controls.knock_built_out
      ? "Off in the controller's firmware for now · injection does not depend on it"
      : `${knockEnabled === null ? 'No live status' : knockEnabled ? 'Enabled' : 'Disabled'} · Offset ${text('knock.config.threshold_offset')} · Multiplier ${text('knock.config.multiplier')}`;
    renderInterior();
    $('lighting-live-summary').textContent = `Applied brightness ${text('lighting.brightness')} / 255 · Left ${text('lighting.left_state')} · Right ${text('lighting.right_state')}`;
    const result = JSON.stringify(controls.last_result || null);
    if (result !== lastControlResult && controls.last_result) {
      lastControlResult = result;
      $('command-result').textContent = `${controls.last_result.status.toUpperCase()}: ${controls.last_result.message}`;
      $('command-result').dataset.status = controls.last_result.status;
    }
  }
  function pressureText(psi) {
    const u = window.FrogdashUnits;
    return u?.metric ? `${Math.round(u.pressure(psi))} kPa` : `${Math.round(psi)} psi`;
  }
  // The water/meth PCB's own readings and checks (can_protocol.h extension 11): the card
  // shows only while it sends them, so the prototype controller's page is as it was.
  function renderMethBoard(linePsi, controls) {
    const volts = live('meth.supply_v');
    $('meth-board-card').hidden = $('meth-bench-card').hidden = volts === null;
    $('panel-meth').dataset.board = volts === null ? '' : 'yes';   // Four cards side by side (style.css)
    if (volts === null) return;
    const amps = live('meth.pump_amps'), keyon = live('meth.keyon'), flow = live('meth.board_flow_ml_min');
    const rows = {
      'meth-board-psi': linePsi === null ? 'No sensor reading' : pressureText(linePsi),
      'meth-board-amps': amps === null ? '—' : `${amps.toFixed(1)} A`,
      'meth-board-flow': flow === null ? 'Not known' : `${Math.round(flow)} ml/min`,
      'meth-board-volts': `${volts.toFixed(1)} V${volts < 6 ? ' · no 12 V (USB only)' : ''}`,
      'meth-board-valve': live('meth.valve_open') ? 'Open' : 'Shut',
      'meth-board-keyon': {PASSED: 'Passed', NO_PRESSURE: 'FAILED: no line pressure', RUNNING: 'Running now',
                           NOT_RUN: 'Not run (needs 12 V and a line sensor, engine off)'}[keyon] || '—',
      'meth-board-hold': live('meth.line_leak') ? 'LEAKS: loses pressure after a stop (valve or fitting)' : 'OK',
      'meth-board-trend': live('meth.current_high') ? 'HIGH: well over its usual (filter or nozzle clogging?)'
        : live('meth.current_low') ? 'LOW: well under its usual (worn pump or air in the line?)' : 'OK',
      'meth-board-codes': live('meth.codes_text') ?? '—',
    };
    for (const [id, content] of Object.entries(rows)) if ($(id).textContent !== content) $(id).textContent = content;
    $('meth-bench-reason').textContent = live('meth.bench')
      ? (live('meth.priming') ? 'Priming: pump and valve on until the line pressure holds (10 s at most).' : 'Bench test on: it switches off by itself after 30 s.')
      : controls.reasons['meth.bench'] || 'Disarmed and parked: switch the valve and the pump on one at a time to check them.';
  }
  function sendCommand(action, value) {
    if (!connected || ws.readyState !== WebSocket.OPEN) return;
    const request_id = `${Date.now()}-${++commandSeq}`;
    const message = {type: 'command', request_id, action};
    if (value !== undefined) message.value = value;
    commands.set(request_id, setTimeout(() => {
      commands.delete(request_id);
      $('command-result').textContent = 'No response — outcome unknown. Check live telemetry before trying again.';
      $('command-result').dataset.status = 'unknown';
      renderControls();
    }, 3000));
    if (action === 'meth.test') testRequested = true;
    if (action === 'meth.stop' || (action === 'meth.arm' && value === 0)) testRequested = false;
    $('command-result').textContent = 'Sending command; waiting for controller…';
    $('command-result').dataset.status = 'pending';
    ws.send(JSON.stringify(message)); renderControls();
  }
  window.FrogdashControls = {send: sendCommand};
  // The kiosk's watchdog (tools/launch_kiosk.py) restarts the browser if the gauges stop
  // drawing: they say so here, from the start, whatever else has loaded.
  const kioskToken = new URLSearchParams(location.search).get('kiosk');
  let lastBeat = 0, lastBeatRender = 0;
  function heartbeat(now) {
    if (/^[0-9a-f]{32}$/.test(kioskToken) && now - lastBeat > 2000 && window.frogdashRendered !== lastBeatRender) {
      lastBeat = now; lastBeatRender = window.frogdashRendered;
      fetch('/ui/heartbeat/' + kioskToken, {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: window.frogdashDisplayInfo ? JSON.stringify({display: window.frogdashDisplayInfo()}) : undefined,
        signal: AbortSignal.timeout(3000)}).catch(() => {});
    }
    requestAnimationFrame(heartbeat);
  }
  requestAnimationFrame(heartbeat);
  // Every command button, also those the screens loaded after the gauges make (later.js):
  // one handler for the page, not one per button found at start.
  document.addEventListener('click', event => {
    const button = event.target.closest?.('[data-action]');
    if (!button || button.disabled || button.dataset.compute !== undefined) return;   // compute: its owner sends
    let value;
    if (button.dataset.input) {
      const input = $(button.dataset.input);
      if (!input.reportValidity() || input.value === '') return;
      value = Number(input.value);
      if (button.dataset.scale) value = Math.round(value * Number(button.dataset.scale));
    } else if (button.dataset.value !== undefined) value = Number(button.dataset.value);
    sendCommand(button.dataset.action, value);
  });
  // Interior LEDs on the sensor gateway (0x502): zone 0 both, 1 upper, 2 lower.
  // Every button applies at once with the current lights / brightness / colour selection.
  const interior = {zone: 0, level: 50, color: '#ffb46b', seeded: false};
  function interiorSend(percent) {
    const reason = (snapshot.controls?.reasons || {})['interior.light'];
    if (reason) { $('interior-live-summary').textContent = reason; return; }
    const rgb = parseInt(interior.color.slice(1), 16);
    sendCommand('interior.light', interior.zone * 2 ** 32 + rgb * 256 + Math.round(percent * 2.55));
  }
  for (const button of document.querySelectorAll('[data-interior-zone]')) button.onclick = () => { interior.zone = Number(button.dataset.interiorZone); renderInterior(); };
  for (const button of document.querySelectorAll('[data-interior-level]')) button.onclick = () => { interior.level = Number(button.dataset.interiorLevel); interiorSend(interior.level); renderInterior(); };
  for (const swatch of document.querySelectorAll('[data-interior-color]')) swatch.onclick = () => { interior.color = swatch.dataset.interiorColor; $('interior-color').value = interior.color; interiorSend(interior.level); renderInterior(); };
  $('interior-color').addEventListener('change', () => { interior.color = $('interior-color').value; interiorSend(interior.level); renderInterior(); });
  document.querySelector('[data-interior-on]').onclick = () => interiorSend(interior.level);
  document.querySelector('[data-interior-off]').onclick = () => interiorSend(0);
  function renderInterior() {
    const zones = [['upper', 'Upper'], ['lower', 'Lower']].map(([key, name]) => {
      const level = live(`interior.${key}.brightness`), color = live(`interior.${key}.color`);
      const strip = $(`interior-strip-${key}`), on = !!level;
      strip.dataset.state = level === null ? 'unknown' : on ? 'on' : 'off';
      strip.style.setProperty('--glow', on ? color : 'transparent');
      strip.style.setProperty('--level', on ? Math.max(.25, level / 255) : 0);
      strip.querySelector('b').textContent = level === null ? 'no signal' : on ? `${Math.round(level / 2.55)}%` : 'off';
      // Start from what the lights are actually doing, once.
      if (!interior.seeded && on && color) { interior.color = color; interior.level = [10, 25, 50, 75, 100].reduce((best, v) => Math.abs(v - level / 2.55) < Math.abs(best - level / 2.55) ? v : best, 50); interior.seeded = true; $('interior-color').value = color; }
      return level === null ? `${name}: no signal` : on ? `${name}: on · ${Math.round(level / 2.55)}%` : `${name}: off`;
    });
    $('interior-zones').textContent = zones.join('   ');
    for (const button of document.querySelectorAll('[data-interior-zone]')) button.setAttribute('aria-pressed', String(Number(button.dataset.interiorZone) === interior.zone));
    for (const button of document.querySelectorAll('[data-interior-level]')) button.setAttribute('aria-pressed', String(Number(button.dataset.interiorLevel) === interior.level));
    for (const swatch of document.querySelectorAll('[data-interior-color]')) swatch.setAttribute('aria-pressed', String(swatch.dataset.interiorColor === interior.color));
    const reason = (snapshot.controls?.reasons || {})['interior.light'];
    $('interior-live-summary').textContent = reason || 'Interior lights';
  }
  function stopLocalTest() {
    if (testRequested) sendCommand('meth.stop');
    testRequested = false;
  }
  function selectControlTab(name) {
    if (name !== 'meth') stopLocalTest();
    for (const button of document.querySelectorAll('[data-tab]')) {
      const active = button.dataset.tab === name;
      button.setAttribute('aria-selected', String(active)); button.tabIndex = active ? 0 : -1;
      $(`panel-${button.dataset.tab}`).hidden = !active;
    }
    document.querySelector('.control-panels').scrollTop = 0;
    if (name === 'wifi') { loadWifi(); if (snapshot.mode !== 'demo') netPoll(); }
  }
  // Internet: join a Wi-Fi network through the Pi's Wi-Fi helper (Controls > Wi-Fi).
  let netTimer = null, netShown = '';
  function netRender(s) {
    const where = s.connected ? `Connected to ${s.connected}${s.address ? ` · ${s.address}` : ''} · internet ${s.internet ? 'OK' : 'not reachable'}` : 'Not connected';
    $('net-status').textContent = s.pending ? 'Working…' : `${s.message || ''} · ${where}`;
    const list = JSON.stringify((s.networks || []).map(n => [n.ssid, n.signal, n.saved, n.connected]));
    if (list !== netShown && !$('net-ssid').classList.contains('wheel-editing')) {
      netShown = list;
      const chosen = $('net-ssid').value;
      $('net-ssid').replaceChildren(...(s.networks?.length ? s.networks : [{ssid: '', none: true}]).map(n => {
        const option = document.createElement('option'); option.value = n.ssid;
        option.textContent = n.none ? 'No networks found: press Scan' : `${n.ssid} · ${n.signal}%${n.connected ? ' · connected' : n.saved ? ' · saved' : ''}${n.secure ? '' : ' · open'}`;
        return option;
      }));
      if ([...$('net-ssid').options].some(o => o.value === chosen)) $('net-ssid').value = chosen;
    }
  }
  async function netPoll() {
    try {
      const s = await (await fetch('/wifi-client', {cache: 'no-store'})).json();
      netRender(s);
      if (!s.pending) { clearInterval(netTimer); netTimer = null; }
    } catch { $('net-status').textContent = 'Wi-Fi setup is not available here'; clearInterval(netTimer); netTimer = null; }
  }
  async function netSend(body) {
    if (snapshot.mode === 'demo') { $('net-status').textContent = 'Preview only: no Wi-Fi changes are made'; return; }
    $('net-status').textContent = 'Working…';
    try {
      const response = await fetch('/wifi-client', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
      if (!response.ok) throw new Error(await response.text());
      clearInterval(netTimer); netTimer = setInterval(netPoll, 1500);
    } catch (error) { $('net-status').textContent = error.message || 'Wi-Fi setup is not available here'; }
  }
  $('net-scan').onclick = () => netSend({action: 'scan'});
  $('net-disconnect').onclick = () => netSend({action: 'disconnect'});
  $('net-connect').onclick = () => {
    if (!$('net-ssid').value) { $('net-status').textContent = 'Scan and choose a network first'; return; }
    netSend({action: 'connect', ssid: $('net-ssid').value, password: $('net-password').value});
    $('net-password').value = '';
  };
  let wifiBusy = false, demoWifi = false;
  function renderWifi(status) {
    const demo = snapshot.mode === 'demo';
    $('wifi-summary').textContent = demo ? `DEMO · Hotspot ${status.enabled ? 'on' : 'off'}` : status.enabled ? `Hotspot on · ${Math.ceil(status.remaining_seconds / 60)} minutes remaining` : 'Hotspot off';
    $('wifi-ssid').textContent = status.ssid || '—';
    $('wifi-password').textContent = status.enabled ? status.password || '—' : '—';
    $('wifi-url').textContent = status.enabled ? status.url || '—' : '—';
    $('wifi-code').textContent = status.enabled ? status.access_code || '—' : '—';
    $('wifi-feedback').textContent = status.error || (demo ? 'Preview only — no Wi-Fi network is created.' : status.shares_camera ? 'Hotspot on. The cameras are off until it is switched off: they share one Wi-Fi adapter.' : status.configured ? 'Ready. Access switches off automatically after 20 minutes.' : 'The phone hotspot is not set up yet. Press Update now in Dash management: the dash sets it up itself.');
    $('wifi-on').disabled = wifiBusy || !status.configured || status.enabled;
    $('wifi-off').disabled = wifiBusy || !status.configured || !status.enabled;
  }
  async function loadWifi(enabled) {
    if (wifiBusy) return;
    if (snapshot.mode === 'demo') {
      if (enabled !== undefined) demoWifi = enabled;
      renderWifi({configured: true, enabled: demoWifi, ssid: 'Frogdash (preview)', password: 'Preview only', url: 'Available on the Pi', access_code: '12345678'});
      return;
    }
    wifiBusy = true; $('wifi-on').disabled = $('wifi-off').disabled = true;
    if (enabled !== undefined) $('wifi-feedback').textContent = 'Updating hotspot…';
    try {
      const options = enabled === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled})};
      const response = await fetch('/connectivity', {...options, signal: AbortSignal.timeout(28000)});
      if (!response.ok) throw new Error('Could not update Wi-Fi. Check the Pi hotspot service.');
      const status = await response.json(); wifiBusy = false; renderWifi(status);
    } catch (error) { wifiBusy = false; renderWifi({configured: false, enabled: false, error: error.message}); }
  }
  $('wifi-on').onclick = () => loadWifi(true);
  $('wifi-off').onclick = () => loadWifi(false);
  setInterval(() => { if ($('controls-dialog').open && !$('panel-wifi').hidden) loadWifi(); }, 3000);
  for (const tab of document.querySelectorAll('[data-tab]')) {
    tab.onclick = () => selectControlTab(tab.dataset.tab);
    tab.onkeydown = event => {
      const tabs = [...document.querySelectorAll('[data-tab]')];
      let index = tabs.indexOf(tab);
      if (event.key === 'ArrowDown') index = (index + 1) % tabs.length;
      else if (event.key === 'ArrowUp') index = (index + tabs.length - 1) % tabs.length;
      else if (event.key === 'Home') index = 0;
      else if (event.key === 'End') index = tabs.length - 1;
      else return;
      event.preventDefault(); selectControlTab(tabs[index].dataset.tab); tabs[index].focus();
    };
  }
  $('controls-launch').onclick = () => { $('controls-dialog').showModal(); renderControls(); };
  $('meth-cell').onclick = () => { selectControlTab('meth'); $('controls-launch').click(); };
  $('controls-close').onclick = () => $('controls-dialog').close();
  $('controls-dialog').addEventListener('close', stopLocalTest);
  document.addEventListener('visibilitychange', () => { if (document.hidden) stopLocalTest(); });
  window.addEventListener('pagehide', stopLocalTest);
  $('knock-launch').onclick = () => window.FrogdashKnock.open('live');
  $('knock-close').onclick = () => $('knock-overlay').close();
  document.addEventListener('keydown', event => {
    if (event.target.matches('input, textarea, select')) return;
    if (document.querySelector('dialog[open]')) return;
    if (event.key.toLowerCase() === 'm') $('controls-launch').click();
    if (event.key.toLowerCase() === 'k') $('knock-launch').click();
  });
  setInterval(() => {
    const date = new Date();
    $('clock-time').textContent = date.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', hour12: true});
    $('clock-tz').textContent = new Intl.DateTimeFormat('en-US', {timeZoneName: 'short'}).formatToParts(date).find(p => p.type === 'timeZoneName')?.value || '';
    if (connected && performance.now() - lastMessage > 1500) { disconnect(); ws.close(); }
  }, 250);
  // Plain-language CAN check: one row per expected message, grouped by module.
  function renderCanCheck(check) {
    const labels = {ok: 'OK', fault: 'FAULT', rejected: 'REJECTED', stopped: 'STOPPED', missing: 'MISSING'};
    $('can-check-summary').textContent = `${check.received} frames received · ${check.malformed} rejected` + (check.other_ids.length ? ` · other IDs seen: ${check.other_ids.join(' ')}` : '');
    $('can-check').replaceChildren(...check.rows.map(row => {
      const item = document.createElement('div'); item.className = 'can-check-row'; item.dataset.status = row.status;
      const head = document.createElement('div'); head.className = 'can-check-head';
      const badge = document.createElement('b'); badge.textContent = labels[row.status] || row.status;
      const name = document.createElement('strong'); name.textContent = `${row.module} ${row.id}`;
      const what = document.createElement('span'); what.textContent = `${row.purpose} · ${row.summary}` + (row.rate_hz ? ` · ${row.rate_hz} Hz` : '');
      head.append(badge, name, what); item.append(head);
      for (const note of row.notes) { const p = document.createElement('p'); p.textContent = note; item.append(p); }
      if (row.data) { const raw = document.createElement('code'); raw.textContent = `Last data: ${row.data.replace(/(..)/g, '$1 ').trim()}`; item.append(raw); }
      return item;
    }));
  }
  // System check: one pass/warn/fail line per subsystem, with the fix for anything not OK.
  async function runSelfTest() {
    if (snapshot.mode === 'demo') { $('selftest-summary').textContent = 'The system check needs the Pi; the preview has no hardware.'; return; }
    $('selftest-summary').textContent = 'Checking…';
    try {
      const check = await (await fetch('/selftest', {cache: 'no-store', signal: AbortSignal.timeout(5000)})).json();
      const labels = {ok: 'PASS', warn: 'CHECK', fail: 'FAIL', skip: 'SKIPPED'}, c = check.counts;
      $('selftest-summary').textContent = `${c.fail ? `${c.fail} failed` : 'Nothing failed'} · ${c.warn} to check · ${c.ok} passed · ${c.skip} skipped · ${new Date(check.time_ms).toLocaleTimeString()}`;
      const order = {fail: 0, warn: 1, ok: 2, skip: 3};
      $('selftest').replaceChildren(...[...check.lines].sort((a, b) => order[a.status] - order[b.status]).map(item => {
        const row = document.createElement('div'); row.className = 'can-check-row';
        row.dataset.status = {ok: 'ok', warn: 'stopped', fail: 'fault', skip: 'skip'}[item.status];
        const head = document.createElement('div'); head.className = 'can-check-head';
        const badge = document.createElement('b'); badge.textContent = labels[item.status];
        const name = document.createElement('strong'); name.textContent = `${item.group}: ${item.name}`;
        const detail = document.createElement('span'); detail.textContent = item.detail;
        head.append(badge, name, detail); row.append(head);
        if (item.fix) { const fix = document.createElement('p'); fix.textContent = `Fix: ${item.fix}`; row.append(fix); }
        return row;
      }));
    } catch { $('selftest-summary').textContent = 'System check unavailable: the dash service did not answer.'; }
  }
  $('selftest-run').onclick = runSelfTest;
  // Sensors sections.
  for (const tab of document.querySelectorAll('[data-sensor-tab]')) tab.onclick = () => {
    for (const other of document.querySelectorAll('[data-sensor-tab]')) {
      const on = other === tab;
      other.setAttribute('aria-selected', String(on)); other.tabIndex = on ? 0 : -1;
      $(`sensor-panel-${other.dataset.sensorTab}`).hidden = !on;
    }
    if (tab.dataset.sensorTab === 'logs') loadLogs();
  };
  // CAN recorder: capture raw traffic for 20 s and offer it as a candump-format file.
  let captureTimer = null;
  $('capture-run').onclick = async () => {
    if (snapshot.mode === 'demo') { $('selftest-summary').textContent = 'CAN recording needs the Pi.'; return; }
    try {
      await fetch('/can/capture', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({seconds: 20})});
      $('capture-download').hidden = true; $('capture-run').disabled = true;
      clearInterval(captureTimer);
      captureTimer = setInterval(async () => {
        const s = await (await fetch('/can/capture', {cache: 'no-store'})).json();
        $('capture-run').textContent = s.recording ? `RECORDING ${s.remaining_s} S · ${s.frames} FRAMES` : 'RECORD CAN FOR 20 S';
        if (!s.recording) { clearInterval(captureTimer); $('capture-run').disabled = false; $('capture-download').hidden = false; $('capture-download').textContent = `Download recording (${s.frames} frames)`; }
      }, 1000);
    } catch { $('selftest-summary').textContent = 'CAN recording unavailable.'; }
  };
  let rawPending = false;
  setInterval(async () => {
    if (!$('diagnostics').open || rawPending) return;
    if (snapshot.mode === 'demo') { $('raw-frames').textContent = 'Demo mode — no CAN connection.'; return; }
    rawPending = true;
    try {
      const result = await fetch('/raw', {signal: AbortSignal.timeout(1500)});
      const frames = await result.json();
      renderCanCheck(await (await fetch('/can/check', {signal: AbortSignal.timeout(1500)})).json());
      $('raw-frames').textContent = frames.map(f => `${f.extended ? 'EXT' : f.error ? 'ERR' : 'STD'} ${f.id.toString(16).toUpperCase()}#${f.data} ${f.remote ? 'RTR' : ''}`).join('\n');
    } catch { $('raw-frames').textContent = 'Raw traffic unavailable'; }
    finally { rawPending = false; }
  }, 1000);
  render(); connect();
})();
