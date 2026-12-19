/* Commissioning and ownership tools. Uses the production APIs; demo stays local. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id), u = window.FrogdashUnits;
  const keys = ['frogdash.appearance.v1', 'frogdash.driving.v1', 'frogdash.units.v1', 'frogdash.cluster.v1', 'frogdash.camera.v1'];
  let latest = {}, online = false, busy = false, pending = null, backlight = {};
  const simulated = {version: '1.1 preview', os: 'Simulated Raspberry Pi', maintenance: [], checks: {}, capabilities: []};
  const demo = () => latest.mode === 'demo';
  const MODULE_NAMES = {taillights: 'Taillights', comfort: 'Sensor gateway', watermeth: 'Water / meth', engine_sensors: 'Engine sensors', knock: 'Knock sensing'};
  const status = () => demo() ? simulated : latest.operations || {};
  const parked = () => online && (demo() ? latest.values?.['vehicle.speed_kph']?.quality === 'live' && latest.values['vehicle.speed_kph'].value < 1 : status().parked === true);
  const canConfigure = () => online;
  const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
  const dialog = el('dialog', null, 'workspace-dialog'); dialog.id = 'operations-dialog'; dialog.setAttribute('aria-labelledby', 'operations-title');
  dialog.innerHTML = `<header class="dialog-header"><div><span class="eyebrow">SETUP / SERVICE / SUPPORT</span><h2 id="operations-title">Dash management</h2><p id="operations-summary"></p></div><button id="demo-park" class="close-button" type="button" hidden>Park demo</button><button id="operations-close" class="close-button" type="button">Close ×</button></header>
    <div class="control-workspace"><nav class="control-tabs driver-tabs" aria-label="Management sections">
    ${[['setup','Setup checklist'],['service','Maintenance'],['backup','Backup & restore'],['display','Units & backlight'],['software','Software & power'],['support','Support & testing'],['tune','Tuning'],['terminal','Terminal']].map(([key,label]) => `<button type="button" data-ops-tab="${key}" aria-selected="false">${label}</button>`).join('')}</nav>
    <div class="driver-panels">
      <section class="driver-panel ops-panel control-section" data-ops-panel="setup"><div class="ops-columns"><div class="setting-card"><h3>1 · Check connected hardware</h3><div id="setup-hardware"></div><p class="control-note">Live presence confirms data is arriving. Verify wiring, CAN oscillator/bitrate and sensor accuracy during commissioning.</p></div><div class="setting-card"><div class="ops-wizard-box"><div><h3>Set up this dash</h3><p class="control-note">Screen, ECU, CAN board, parts and features.</p></div><button type="button" class="ops-wizard-open" data-wizard-open>Open the setup wizard</button></div><h3>2 · Complete calibration and display</h3><div id="setup-calibration"></div><p class="control-note">Problems the dash notices on the road are listed under Support &amp; testing.</p><button type="button" data-ops-go="support">What happened</button></div></div></section>
      <section class="driver-panel ops-panel control-section" data-ops-panel="service" hidden><div class="ops-columns"><form id="maintenance-form" class="setting-card ops-edit"><h3>Add a service reminder</h3><label>Service name<input id="maintenance-name" maxlength="60" required placeholder="Engine oil & filter"></label><div class="ops-fields"><label id="maintenance-distance-label">Distance · km<input id="maintenance-distance" type="number" min="0" max="100000" value="0" required></label><label>Engine hours<input id="maintenance-hours" type="number" min="0" max="10000" value="0" required></label><label>Days<input id="maintenance-days" type="number" min="0" max="3650" value="0" required></label></div><p class="control-note">Zero disables an interval. Due when any enabled interval is reached. Distance and engine hours count only while the dash receives live data; enter intervals remaining until your next service.</p><button type="submit">Add reminder</button></form><div class="setting-card ops-list" id="maintenance-list" aria-live="polite"></div></div></section>
      <section class="driver-panel ops-panel control-section" data-ops-panel="backup" hidden><div class="ops-columns"><div class="setting-card"><h3>One portable configuration file</h3><p class="control-note">Includes this display’s appearance, layouts and units, plus Pi alerts, fuel estimate settings, trip totals, economy history, race results and service records.</p><p class="control-note">Download recordings separately. Hotspot credentials and Linux configuration are not included.</p><button id="backup-download" type="button">Download backup</button><button id="profile-save" class="ops-edit" type="button">Save display profile to Pi</button><button id="profile-load" class="ops-edit" type="button">Use saved Pi display profile</button></div><div class="setting-card ops-edit"><h3>Review and restore</h3><label>Dash backup JSON<input id="backup-file" type="file" accept="application/json,.json"></label><p id="backup-review" class="control-note">Choose a file to review before replacing your settings.</p><button id="backup-restore" type="button" disabled>Restore reviewed backup</button><p class="control-note">Restore replaces counters and calibration. The display reloads. Manually entered fuel inventory must be reconfirmed afterward.</p></div></div></section>
      <section class="driver-panel ops-panel control-section" data-ops-panel="display" hidden><div class="ops-columns"><div class="setting-card ops-edit"><h3>Display units</h3><label>Road instruments<select id="units-system"><option value="us">US · MPH / °F / psi / US MPG</option><option value="metric">Metric · km/h / °C / kPa / L/100 km</option></select></label><p class="control-note">Changes gauges, trip, range and economy displays. Calibration, diagnostics and recorded channels retain their explicitly labelled engineering units.</p></div><form id="backlight-form" class="setting-card"><h3>Physical LCD backlight</h3><p id="backlight-status" class="control-note">Checking device support…</p><label>Brightness · %<input id="backlight-percent" type="number" min="10" max="100" value="80" required></label><button id="backlight-apply" type="submit" disabled>Apply to LCD</button><p class="control-note">Requires a selected, writable Linux backlight device. Day/night dimming under Drive remains a software display effect.</p></form></div></section>
      <section class="driver-panel ops-panel control-section" data-ops-panel="support" hidden><div class="ops-columns"><div class="setting-card"><h3>Support report</h3><p id="support-version" class="control-note"></p><button id="diagnostic-download" type="button">Download diagnostics</button><p class="control-note">Includes connection quality, CAN errors, GPS status, recorder and Pi health, fuel level quality. Excludes GPS coordinates, raw logs, Wi-Fi secrets and artwork.</p><div id="controller-capabilities" class="ops-capabilities"></div></div><div class="setting-card ops-list event-card"><div class="sw-head"><div><h3>What happened</h3><small id="event-summary">The dash's own record</small></div><button id="event-refresh" type="button">Refresh</button></div><p class="control-note">GPS, CAN and modules, power, alerts and restarts, as the dash noticed them. Kept 30 days on the Pi; it goes up with the report after each update.</p><ol id="event-list" class="event-list"><li class="sw-empty">Open this tab to read it.</li></ol></div></div></section>
    </div></div><footer class="command-result" id="operations-result" role="status">Connect to the dash service to save configuration.</footer>`;
  document.body.append(dialog);
  dialog.querySelector('[data-ops-panel="support"] .ops-columns').firstElementChild.insertAdjacentHTML('beforeend',
    '<div class="speaker-test"><div><span>Speaker test</span><small id="speaker-test-status">Uses the chime volume from Drive &gt; Alerts.</small></div>' +
    '<div class="speaker-test-buttons">' + [['left', 'Left'], ['right', 'Right'], ['sweep', 'Sweep'], ['chime', 'Chime']].map(([kind, label]) => `<button type="button" data-speaker-test="${kind}">${label}</button>`).join('') + '</div></div>');
  dialog.querySelectorAll('[data-speaker-test]').forEach(button => button.onclick = async () => {
    $('speaker-test-status').textContent = await window.FrogdashAudio.speakerTest(button.dataset.speakerTest);
  });
  // Software & power: the dash's own update (step by step), each module's firmware over the
  // CAN bus, and how the Pi gets its power and shuts down. Colour says how each is doing.
  dialog.querySelector('[data-ops-panel="support"]').insertAdjacentHTML('beforebegin',
    '<section class="driver-panel ops-panel control-section" data-ops-panel="software" hidden><div class="ops-columns"><div class="sw-column">' +
    '<div class="software-card" id="software-card">' +
    '<div class="sw-head"><div><span class="sw-title">Dash software</span><small id="update-version">Version unknown</small></div>' +
    '<span class="sw-net" id="update-net" data-tone="idle"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 8.5a15 15 0 0 1 20 0M5.5 12a10 10 0 0 1 13 0M9 15.5a5 5 0 0 1 6 0" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="12" cy="19" r="1.6" fill="currentColor"/></svg><span>Checking Wi-Fi…</span></span><span class="sw-pill" id="update-pill" data-tone="idle">Checking…</span></div>' +
    '<ol class="sw-steps" id="update-steps">' + [['internet', 'Internet'], ['download', 'Download'], ['restart', 'Restart &amp; check'], ['setup', 'Pi setup'], ['upload', 'Upload']]
      .map(([key, label]) => `<li data-step="${key}" data-state="todo"><i></i><span>${label}</span></li>`).join('') + '</ol>' +
    '<p class="sw-message" id="update-status">Uses a saved Wi-Fi network (home or phone hotspot) and returns to the dash cam afterwards.</p>' +
    '<div class="sw-buttons"><button type="button" id="update-run">Update now</button><button type="button" id="update-cancel" hidden>Cancel</button><button type="button" id="update-undo" disabled>Undo update</button><button type="button" id="update-check">Refresh</button><button type="button" id="update-wifi">Wi-Fi…</button></div></div>' +
    '<div class="software-card" id="power-card"><span class="sw-title">Power and shutdown</span><ul class="sw-modules sw-power" id="power-rows"></ul></div></div>' +
    '<div class="sw-column"><div class="software-card" id="modules-card"><span class="sw-title">Modules on the CAN bus</span>' +
    '<ul class="sw-modules" id="firmware-modules"><li class="sw-empty">Waiting for the dash…</li></ul>' +
    '<p class="control-note">New builds arrive with Update now. Install one with the car stopped: two presses.</p></div>' +
    '<div class="software-card" id="uploads-card"><div class="sw-head"><div><span class="sw-title">Reports to GitHub</span><small id="uploads-where">By itself whenever the Pi has internet</small></div><span class="sw-pill" id="uploads-pill" data-tone="idle">Checking…</span></div>' +
    '<div class="sw-code" id="uploads-code" hidden><strong></strong><span>On your phone open <b>github.com/login/device</b>, type this code and press Authorize.</span></div>' +
    '<p class="sw-message" id="uploads-status">What went wrong (GPS, CAN, modules, power), the diagnostics, the system log and all unsent drive recordings.</p>' +
    '<div class="sw-buttons"><button type="button" id="uploads-connect">Connect GitHub</button><button type="button" id="uploads-send" hidden>Send now</button><button type="button" id="uploads-disconnect" hidden>Disconnect</button></div></div></div></div></section>');
  // TunerStudio is a desktop program: the kiosk opens it over the dash (hardware/frogdash/tune.py).
  dialog.querySelector('[data-ops-panel="support"]').insertAdjacentHTML('afterend',
    '<section class="driver-panel ops-panel control-section" data-ops-panel="tune" hidden><div class="ops-columns">' +
    '<div class="setting-card"><h3>TunerStudio on this screen</h3><p id="tune-status" class="control-note" role="status"></p>' +
    '<button type="button" id="tune-open" disabled>Open TunerStudio</button>' +
    '<p class="control-note">TunerStudio opens over the dash. Exit it (File &gt; Exit), or hold OFF on the steering wheel, and the gauges come back.</p></div>' +
    '<div class="setting-card"><h3>What it needs</h3>' +
    '<p class="control-note">A keyboard and mouse plugged into the Pi.</p>' +
    '<p class="control-note">The USB serial cable from the Pi to the MicroSquirt. The dash keeps reading the engine over CAN at the same time.</p>' +
    '<p class="control-note">It covers the gauges while it is open, including when the car is moving.</p></div></div></section>');
  let tuneNote = '', tuneNoteUntil = 0;
  const tuneStatus = () => latest.tune || {available: false, state: 'unavailable', message: 'Only on the dash screen in the car: the kiosk starts TunerStudio'};
  function renderTune() {
    const t = tuneStatus(), open = t.state === 'running' || t.state === 'starting', missing = t.state === 'missing';
    $('tune-status').textContent = Date.now() < tuneNoteUntil ? tuneNote : t.message;
    $('tune-open').textContent = missing ? 'Install TunerStudio' : open ? 'Close TunerStudio' : 'Open TunerStudio';
    $('tune-open').disabled = !t.available && !missing;
  }
  async function tuneRequest(action) {
    try {
      const response = await fetch('/tune', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({action})});
      tuneNote = !response.ok ? await response.text() : action === 'install' ? (await response.json()).message
        : action === 'open' ? 'Starting TunerStudio… it takes a few seconds to appear' : 'Closing TunerStudio…';
    } catch { tuneNote = 'TunerStudio is not available here'; }
    tuneNoteUntil = Date.now() + 6000; renderTune();
  }
  $('tune-open').onclick = () => tuneRequest(tuneStatus().state === 'missing' ? 'install' : ['running', 'starting'].includes(tuneStatus().state) ? 'close' : 'open');
  window.FrogdashTune = {
    get available() { return tuneStatus().available; },
    // From the quick menu: show this page (for the status line) and start it.
    open() { if (!dialog.open) { $('drive-launch')?.click(); launch.click(); } tab('tune'); if (tuneStatus().state !== 'running') tuneRequest('open'); },
  };
  let updateTimer = null, undoArmed = false;
  const STEPS = ['internet', 'download', 'restart', 'setup', 'upload'];
  // Which step an update is at, from the updater's own message (tools/frogdash_update.sh).
  function updateStep(s) {
    const m = s.message || '';
    if (s.pending || /^Checking for updates|No internet|Wi-Fi/i.test(m)) return 'internet';
    if (/^Uploading/i.test(m)) return 'upload';
    if (/Pi setup/i.test(m)) return 'setup';
    if (/Restarting the dash|did not start|Going back|went back|stay(ed)? on/i.test(m)) return 'restart';
    return 'download';
  }
  const PILLS = {running: ['busy', 'Updating…'], updated: ['good', 'Updated'], current: ['good', 'Up to date'], failed: ['bad', 'Failed'], cancelled: ['warn', 'Cancelled'],
    rolledback: ['warn', 'Went back'], held: ['warn', 'Held back'], idle: ['idle', 'No update run yet']};
  function renderUpdate(s) {
    const busy = s.pending || s.state === 'running';
    const [tone, label] = s.pending ? ['busy', 'Starting…'] : PILLS[s.state] || ['idle', s.state || 'Unknown'];
    $('update-pill').dataset.tone = tone; $('update-pill').textContent = label;
    $('update-version').textContent = s.version ? `Version ${s.release ? `${s.release} (${s.version})` : s.version}${s.previous ? ` · before it ${s.previous}` : ''}` : 'Version unknown';
    $('update-status').textContent = s.pending ? 'Waiting for the update helper… (is frogdash-update.path enabled?)' : s.message;
    const at = STEPS.indexOf(updateStep(s)), finished = ['updated', 'current'].includes(s.state), broken = ['failed', 'rolledback', 'held'].includes(s.state);
    document.querySelectorAll('#update-steps li').forEach((li, i) => {
      li.dataset.state = finished ? (s.state === 'current' && li.dataset.step === 'download' ? 'skipped' : 'done')
        : busy ? (i < at ? 'done' : i === at ? 'current' : 'todo')
        : broken ? (i < at ? 'done' : i === at ? (s.state === 'failed' ? 'bad' : 'warn') : 'todo') : 'todo';
    });
    // A start-up Pi setup gives way to Update now; anything running can be cancelled.
    const setupOnly = s.state === 'running' && s.mode === 'setup';
    $('update-run').disabled = busy && !setupOnly;
    $('update-cancel').hidden = !(s.state === 'running' && !s.pending);
    $('update-cancel').disabled = s.message === 'Cancelling…';
    if (s.stalled_s) $('update-pill').dataset.tone = 'warn';
    if (s.network) renderNet(s.network);
    // Undo is offered while the version before the last update is still saved on the Pi.
    $('update-undo').disabled = busy || !s.previous;
    $('update-undo').textContent = 'Undo update'; undoArmed = false;
    return busy;
  }
  // On Wi-Fi or not, and whether it reaches the internet (GitHub), which an update needs.
  function renderNet(n) {
    const names = (n.wifi || []).map(name => name || 'Wi-Fi'), other = names.filter(name => name !== 'dashcam');
    const [tone, text] = n.internet ? ['good', `${other[0] || names[0] || 'Online'} · internet`]
      : names.length ? ['warn', `${names.join(', ')} · no internet`] : ['bad', 'No Wi-Fi'];
    $('update-net').dataset.tone = tone; $('update-net').querySelector('span').textContent = text;
    $('update-net').title = n.internet ? 'Connected: Update now can reach GitHub' : names.length ? 'On Wi-Fi without internet: Update now borrows a saved network if one is in range' : 'Not connected to any Wi-Fi network';
  }
  setInterval(() => { if (dialog.open && !document.querySelector('[data-ops-panel="software"]').hidden && !updateTimer) updatePoll(); }, 10000);
  async function updatePoll() {
    if (demo()) { renderUpdate({state: 'idle', message: 'The preview has no Pi to update: this works on the dash in the car.'}); $('update-net').querySelector('span').textContent = 'No Pi in the preview'; return; }
    try {
      const response = await fetch('/update', {cache: 'no-store'});
      if (!response.ok) { renderUpdate({state: 'idle', message: 'Updates are not available on this dash (no update helper).'}); return; }
      const busy = renderUpdate(await response.json());
      if (!busy) { clearInterval(updateTimer); updateTimer = null; }
      else if (!updateTimer) updateTimer = setInterval(updatePoll, 2000);
    } catch { $('update-status').textContent = 'Dash restarting…'; $('update-pill').dataset.tone = 'busy'; $('update-pill').textContent = 'Restarting…'; }
  }
  async function updateRequest(action, label) {
    $('update-run').disabled = $('update-undo').disabled = true;
    $('update-status').textContent = label;
    try {
      const response = await fetch('/update', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({action})});
      if (!response.ok) throw new Error();
      clearInterval(updateTimer); updateTimer = setInterval(updatePoll, 2000);
    } catch { $('update-status').textContent = 'Update is not available here'; $('update-run').disabled = false; }
  }
  // Module firmware over the CAN bus (hardware/frogdash/fwupdate.py): one row each, with
  // its own colour, builds and button. The files arrive with Update now; a module is
  // installed with the car stopped, two presses, like Undo.
  let firmwareArmed = '', firmwareTimer = null;
  const firmwareHold = {};   // A refusal stays readable for a few seconds: {name: {text, until}}
  function moduleView(m) {
    const job = m.job, restart = job.kind === 'restart';
    if (job.state === 'running') return ['busy', restart ? 'Restarting…' : `Installing ${Math.round(job.progress * 100)}%`, job.message, restart ? undefined : job.progress];
    if (job.state === 'failed') return ['bad', restart ? 'Restart failed' : 'Failed', job.message];
    if (job.state === 'done') return ['good', restart ? 'Restarted' : 'Updated', job.message];
    if (m.two_boards) return ['bad', 'Two boards', m.note];
    if (m.installed == null) return ['warn', 'Not answering', m.note];
    // A version beside a build when the Pi's file names it (the system version, VERSION).
    const named = (version, build) => version ? `${version} (build ${build})` : build;
    if (m.on_trial) return ['warn', 'On trial', `Build ${m.installed} is confirming itself`];
    if (m.new) return ['new', 'New build ready', `Running ${m.installed} · ${named(m.available_version, m.available)} is on the Pi`];
    if (m.available == null) return ['warn', 'No new file', `Running ${m.installed}. ${m.note}`];   // None downloaded, or it was refused
    return ['good', 'Up to date', m.installed_version ? `Version ${named(m.installed_version, m.installed)}` : `Build ${m.installed}`];
  }
  function moduleRow(m) {
    let row = $(`fw-row-${m.name}`);
    if (row) return row;
    row = el('li'); row.id = `fw-row-${m.name}`;
    row.innerHTML = `<div class="sw-row-main"><strong></strong><small id="fw-detail-${m.name}"></small><div class="sw-bar" hidden><i></i></div></div>` +
      `<span class="sw-pill" id="fw-state-${m.name}"></span><button type="button" id="fw-install-${m.name}" hidden></button>` +
      `<button type="button" id="fw-restart-${m.name}" class="sw-restart" hidden>Restart</button>` +
      `<button type="button" id="fw-board-${m.name}" class="sw-board" hidden></button>`;
    row.querySelector('strong').textContent = m.title.replace(/ firmware$/, '');
    row.querySelector(`#fw-install-${m.name}`).onclick = () => installFirmware(m.name);
    row.querySelector('.sw-restart').onclick = () => installFirmware(m.name, 'restart');
    row.querySelector('.sw-board').onclick = () => chooseBoard(m.name);
    $('firmware-modules').append(row);
    return row;
  }
  function renderFirmware() {
    const list = $('firmware-modules'), modules = Object.values(latest.firmware || {});
    if (demo() || !modules.length) {
      const text = demo() ? 'Modules are only on the car: none in the preview' : 'No module firmware on this dash';
      if (list.textContent !== text) list.replaceChildren(el('li', text, 'sw-empty'));
      return;
    }
    list.querySelector('.sw-empty')?.remove();
    const running = modules.some(m => m.job.state === 'running');
    for (const m of modules) {
      const row = moduleRow(m), [tone, label, detail, progress] = moduleView(m), hold = firmwareHold[m.name];
      const pill = $(`fw-state-${m.name}`), button = $(`fw-install-${m.name}`), bar = row.querySelector('.sw-bar');
      pill.dataset.tone = tone; pill.textContent = label; row.dataset.tone = tone;
      // The two-press warning stays until it is answered, for Restart as for Install.
      if (firmwareArmed !== m.name && firmwareArmed !== `${m.name}:restart`) $(`fw-detail-${m.name}`).textContent = hold && performance.now() < hold.until && m.job.state !== 'running' ? hold.text : detail;
      bar.hidden = progress === undefined;
      if (progress !== undefined) bar.firstElementChild.style.width = `${Math.round(progress * 100)}%`;
      const restarting = m.job.kind === 'restart';
      button.hidden = !(m.new || (m.job.state === 'running' && !restarting));
      button.disabled = running || !m.can_install;
      if (firmwareArmed !== m.name) button.textContent = m.job.state === 'running' ? 'Installing…' : 'Install';
      const restart = $(`fw-restart-${m.name}`);
      restart.hidden = !(m.can_restart || (m.job.state === 'running' && restarting));
      restart.disabled = running || !m.can_restart;
      if (firmwareArmed !== m.name + ':restart') restart.textContent = m.job.state === 'running' && restarting ? 'Restarting…' : 'Restart';
      // A module that comes as more than one board (the water/meth prototype or PCB): which
      // image it gets. After the image was refused, the other board's is offered here.
      const board = $(`fw-board-${m.name}`);
      board.hidden = !(m.boards && m.boards.length > 1);
      board.disabled = running;
      board.dataset.offer = m.suggest_board ? 'yes' : '';
      // Heard on the bus: the PCB's status (0x311) or the prototype's knock frame set the board by themselves.
      // Neither heard nor chosen yet: the first press says it is the one shown (chooseBoard).
      if (m.boards) board.textContent = m.suggest_board ? `Use ${m.suggest_label} image`
        : m.installed != null && !m.board_known && !m.two_boards ? `Is it the ${m.board_label}? Press for yes`
        : `Board: ${m.board_label}${m.board_detected === m.board ? ' (heard)' : ''}`;
    }
  }
  // Which board a module is: the offered one, else the next in its list. Nothing is sent to
  // the module; its Install then sends that board's image.
  async function chooseBoard(name) {
    const m = (latest.firmware || {})[name];
    if (!m || !m.boards) return;
    const keys = m.boards.map(b => b.key), unsure = m.installed != null && !m.board_known && !m.two_boards;
    const board = m.suggest_board || (unsure ? m.board : keys[(keys.indexOf(m.board) + 1) % keys.length]);
    try {
      const response = await fetch('/firmware', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({module: name, action: 'board', board})});
      if (!response.ok) firmwareHold[name] = {text: (await response.text()).slice(0, 200), until: performance.now() + 6000};
      else latest.firmware = await response.json();
    } catch { firmwareHold[name] = {text: 'The dash did not answer', until: performance.now() + 6000}; }
    renderFirmware();
  }
  // Install or restart: two presses each, like Undo, so a stray press does nothing.
  async function installFirmware(name, action = 'install') {
    const m = (latest.firmware || {})[name];
    if (!m) return;
    const key = action === 'restart' ? `${name}:restart` : name;
    if (firmwareArmed !== key) {
      if (firmwareArmed) renderFirmware();
      firmwareArmed = key;
      $(action === 'restart' ? `fw-restart-${name}` : `fw-install-${name}`).textContent = 'Press again';
      $(`fw-detail-${name}`).textContent = action === 'restart'
        ? `Stop the car first. The ${m.label.toLowerCase()} is out of action for a moment while it restarts. Press again to restart.`
        : `Stop the car first. ${m.warning} Press again to install.`;
      clearTimeout(firmwareTimer); firmwareTimer = setTimeout(() => { firmwareArmed = ''; renderFirmware(); }, 6000);
      return;
    }
    firmwareArmed = ''; clearTimeout(firmwareTimer);
    try {
      const response = await fetch('/firmware', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({module: name, action})});
      if (!response.ok) firmwareHold[name] = {text: (await response.text()).slice(0, 200), until: performance.now() + 6000};
    } catch { firmwareHold[name] = {text: 'The dash did not answer', until: performance.now() + 6000}; }
    renderFirmware();
  }
  // Ignition power and shutdown, from the PiSugar watcher (hardware/power/monitor.py) and the
  // dash's record of how it last stopped (shutdown.py).
  function renderPower() {
    const system = demo() ? {ups: {available: true, battery_percent: 86, battery_volts: 4.05, input_present: true, charging: true, auto_power_on: true},
      shutdown: {previous: {state: 'saved', ended_ms: Date.now() - 3600000}}} : latest.system || {};
    const ups = online && system.ups?.available ? system.ups : null, previous = online ? system.shutdown?.previous : undefined;
    const rows = [];
    if (!ups) rows.push(['Ignition power', 'idle', 'Not reporting', online ? 'The PiSugar watcher is not answering' : 'Not connected to the dash']);
    else if (ups.state === 'shutdown_requested') rows.push(['Ignition power', 'bad', 'Shutting down', 'The key is off: Linux is shutting down, then the battery cuts power']);
    else if (ups.state === 'waiting_for_update') rows.push(['Ignition power', 'warn', 'Key off · finishing update',
      `Shutting down once the update or recovery is done (waiting ${Math.round(ups.held_seconds || 0)} s, at most 15 min)`]);
    else if (ups.input_present === false) rows.push(['Ignition power', 'warn', ups.remaining_seconds != null ? `Off · ${Math.ceil(ups.remaining_seconds)} s` : 'On battery',
      ups.remaining_seconds != null ? `Shutting down in ${Math.ceil(ups.remaining_seconds)} s unless the key comes back on` : 'Running on the battery']);
    else if (ups.input_present === true) rows.push(['Ignition power', 'good', 'On', ups.dry_run ? 'Watching only: shutdown is switched off' : 'Shuts down by itself a few seconds after the key goes off']);
    else rows.push(['Ignition power', 'idle', 'Unknown', ups.error || 'No reading']);
    if (ups && Number.isFinite(ups.battery_percent)) {
      const pct = ups.battery_percent;
      rows.push(['Battery', pct <= 10 ? 'bad' : pct <= 25 ? 'warn' : 'good', `${Math.round(pct)}%`,
        `${Number.isFinite(ups.battery_volts) ? ups.battery_volts.toFixed(2) + ' V · ' : ''}${ups.charging ? 'charging' : 'not charging'}${ups.auto_power_on === false ? ' · does NOT start by itself on ignition' : ''}`, pct / 100]);
    }
    if (previous === undefined) rows.push(['Last shutdown', 'idle', 'Unknown', 'Not connected to the dash']);
    else if (!previous) rows.push(['Last shutdown', 'idle', 'No record yet', 'Recorded from the next time the key goes off']);
    else if (previous.state === 'saved') rows.push(['Last shutdown', 'good', 'Clean', `Logs and settings saved${Number.isFinite(previous.ended_ms) ? ' · ' + new Date(previous.ended_ms).toLocaleString() : ''}`]);
    else if (previous.state === 'save_failed') rows.push(['Last shutdown', 'bad', 'Save failed', (previous.errors || []).join(' ') || 'A storage error while saving']);
    else rows.push(['Last shutdown', 'warn', 'Not confirmed', 'Power was cut, or the dash crashed, before it finished saving']);
    $('power-rows').replaceChildren(...rows.map(([name, tone, label, detail, fraction]) => {
      const row = el('li'); row.dataset.tone = tone;
      row.innerHTML = '<div class="sw-row-main"><strong></strong><small></small><div class="sw-bar" hidden><i></i></div></div><span class="sw-pill"></span>';
      row.querySelector('strong').textContent = name; row.querySelector('small').textContent = detail;
      const pill = row.querySelector('.sw-pill'); pill.dataset.tone = tone; pill.textContent = label;
      if (fraction !== undefined) { const bar = row.querySelector('.sw-bar'); bar.hidden = false; bar.firstElementChild.style.width = `${Math.round(fraction * 100)}%`; }
      return row;
    }));
  }
  // Reports to GitHub (hardware/frogdash/github_link.py): linked once with a code typed on
  // the phone; reports and drives then upload automatically. No token is copied anywhere.
  let uploadsTimer = null, disconnectArmed = false;
  function renderUploads(s) {
    const link = s.link || {}, waiting = link.state === 'waiting';
    // Device-code tokens can expire too; the uploader renews them with the saved refresh token.
    const ends = s.configured && s.expires ? new Date(String(s.expires).replace(' UTC', 'Z').replace(' ', 'T')) : null;
    const soon = !s.renewable && ends && !isNaN(ends) && ends - Date.now() < 7 * 86400e3;
    const deadline = ends && !isNaN(ends) ? ends.toLocaleString('en-US', {month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short'}) : '';
    const expiry = s.renewable ? ' Login renews automatically when reports upload.' : deadline
      ? ` This login expires ${deadline}. ${s.via === 'device code' ? 'Disconnect and Connect GitHub once more to enable automatic renewal.' : 'Replace the token before then, or use Connect GitHub.'}` : '';
    const [tone, label] = waiting ? ['busy', 'Enter the code'] : s.configured ? (s.sending ? ['busy', 'Sending…'] : s.last?.state === 'failed' ? ['bad', 'Upload failed'] : soon ? ['warn', 'Expires soon'] : ['good', 'Connected'])
      : link.state === 'failed' || s.last?.state === 'failed' ? ['bad', 'Not connected'] : ['warn', 'Not connected'];
    $('uploads-pill').dataset.tone = tone; $('uploads-pill').textContent = label;
    $('uploads-where').textContent = s.configured ? `To ${s.repo || 'GitHub'} (branch pi-logs)${s.account ? ' · as ' + s.account : ''} · by itself whenever the Pi has internet` : 'By itself whenever the Pi has internet';
    $('uploads-code').hidden = !waiting;
    $('uploads-code').querySelector('strong').textContent = waiting ? link.code : '';
    const held = s.held ? ` ${s.held} report${s.held === 1 ? '' : 's'} waiting on the Pi${s.configured ? '' : ': they go up once connected'}.` : '';
    $('uploads-status').textContent = waiting ? `Waiting for GitHub… the code works for ${Math.max(0, Math.round((link.expires_at - Date.now() / 1000) / 60))} more minutes.`
      : link.state === 'failed' && !s.configured ? link.message + '.' + held
      : !s.configured && s.last?.state === 'failed' ? s.last.message + '.' + held   // GitHub refused the saved login: it was cleared
      : s.configured && s.sending ? 'Sending reports and drive recordings to GitHub. Larger drives can take several minutes.'
      : s.configured ? `${s.last ? 'Last: ' + s.last.message + '.' : 'Nothing sent yet.'}${held} Send now uploads reports and all unsent drive recordings together. Automatic uploads check every five minutes when the Pi has internet and no update is running.${expiry}`
      : !s.ready ? 'This dash does not have its GitHub app ID yet: it comes with an update.' + held
      : 'Press Connect GitHub (with internet), then type the code it shows on your phone. Once, and done.' + held;
    $('uploads-connect').hidden = s.configured || waiting; $('uploads-connect').disabled = !s.ready;
    $('uploads-disconnect').hidden = !s.configured; $('uploads-disconnect').textContent = 'Disconnect'; disconnectArmed = false;
    $('uploads-send').hidden = !s.configured; $('uploads-send').disabled = !!s.sending;
    clearTimeout(uploadsTimer); uploadsTimer = (waiting || s.sending) && dialog.open ? setTimeout(uploadsPoll, 3000) : null;
  }
  async function uploadsPoll(action) {
    if (demo()) { renderUploads({ready: true, configured: false, held: 0, link: {state: 'idle'}}); return; }
    try {
      const response = await fetch('/uploads', action ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({action})} : {cache: 'no-store'});
      if (!response.ok) { $('uploads-status').textContent = await response.text(); $('uploads-pill').dataset.tone = 'idle'; $('uploads-pill').textContent = 'Unavailable'; return; }
      renderUploads(await response.json());
    } catch { $('uploads-status').textContent = 'The dash did not answer'; }
  }
  $('uploads-connect').onclick = () => { $('uploads-status').textContent = 'Asking GitHub for a code…'; uploadsPoll('connect'); };
  $('uploads-send').onclick = () => { $('uploads-send').disabled = true; uploadsPoll('send'); };
  $('uploads-disconnect').onclick = () => {
    if (disconnectArmed) return uploadsPoll('disconnect');
    disconnectArmed = true; $('uploads-disconnect').textContent = 'Press again';
    $('uploads-status').textContent = 'Reports stop going to GitHub until it is connected again. Press again to confirm.';
  };
  // Wi-Fi networks live in Controls > Wi-Fi: the button takes the driver there.
  $('update-wifi').onclick = () => { dialog.close(); $('controls-launch')?.click(); $('tab-wifi')?.click(); };
  $('update-cancel').onclick = () => updateRequest('cancel', 'Cancelling…');
  $('update-check').onclick = () => { updatePoll(); uploadsPoll(); };
  $('event-refresh').onclick = () => loadEvents();
  // The software tab is read each time it opens, and follows an update while it runs.
  document.querySelector('[data-ops-tab="software"]').addEventListener('click', () => { updatePoll(); renderFirmware(); renderPower(); uploadsPoll(); });
  $('update-run').onclick = () => updateRequest('update', 'Requesting update…');
  $('update-undo').onclick = () => {
    // Two presses, so a stray button press cannot send the dash back a version.
    if (undoArmed) return updateRequest('rollback', 'Going back to the previous version…');
    undoArmed = true; $('update-undo').textContent = 'Press again';
    $('update-status').textContent = 'Undo returns to the version before the last update. Press again to confirm.';
  };
  // Terminal (optional, --terminal). With its helper installed it is a live shell as the
  // screen user (sudo works, and a prompt such as a Wi-Fi password waits for the answer);
  // without it, one command at a time as the dash's own restricted user.
  dialog.querySelector('[data-ops-panel="support"]').insertAdjacentHTML('afterend',
    '<section class="driver-panel ops-panel control-section" data-ops-panel="terminal" hidden><div class="terminal-line"><input id="terminal-command" type="text" maxlength="2000" autocomplete="off" spellcheck="false" placeholder="Command, for example: nmcli device wifi list">' +
    '<button type="button" id="terminal-run">Run</button><button type="button" id="terminal-ctrlc" hidden title="Stop what is running">Ctrl+C</button>' +
    '<label class="terminal-secret" id="terminal-secret-label" hidden><input type="checkbox" id="terminal-secret"> Hide typing</label>' +
    '<button type="button" id="terminal-clear">Clear</button><button type="button" id="terminal-restart" hidden>New session</button></div>' +
    '<p id="terminal-note" class="control-note">Checking…</p>' +
    '<pre id="terminal-output" class="terminal-output" tabindex="0"></pre></section>');
  const terminalHistory = [];
  let terminalIndex = 0, terminalLive = false, terminalSocket = null;
  const out = $('terminal-output');
  // What a terminal prints, as plain text: colour and cursor codes out, backspaces applied.
  function terminalText(text) {
    text = text.replace(/\x1b\[[0-?]*[ -\/]*[@-~]/g, '').replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, '').replace(/\x1b[()][A-Za-z0-9]/g, '')
      .replace(/\r\n/g, '\n').replace(/\r/g, '').replace(/[\x07\x00]/g, '');
    return text;
  }
  function terminalShow(text) {
    let all = out.textContent + terminalText(text);
    while (all.includes('\b')) all = all.replace(/[^\n]?\x08/, '');
    out.textContent = all.length > 200000 ? all.slice(-200000) : all;
    out.scrollTop = out.scrollHeight;
  }
  function terminalOpen() {
    if (terminalSocket && terminalSocket.readyState <= 1) return;
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/terminal/session`);
    terminalSocket = socket;
    socket.onmessage = event => terminalShow(event.data);
    socket.onclose = () => { if (terminalSocket === socket) { terminalShow('\n[session closed: press New session to start another]\n'); terminalSocket = null; } };
    setTimeout(() => $('terminal-command').focus(), 0);
  }
  function terminalSend(text) {
    if (!terminalSocket || terminalSocket.readyState !== 1) { terminalShow('\n[not connected: press New session]\n'); return; }
    terminalSocket.send(text);
  }
  async function terminalRun() {
    const input = $('terminal-command'), command = input.value, secret = $('terminal-secret').checked;
    if (terminalLive) {
      // Every line is typed into the shell, empty ones too (a prompt may want Enter).
      terminalSend(command + '\n');
      if (command.trim() && !secret) { terminalHistory.push(command); terminalIndex = terminalHistory.length; }
      input.value = '';
      if (secret) { $('terminal-secret').checked = false; input.type = 'text'; }   // A password is one line.
      return;
    }
    if (!command.trim()) return;
    terminalHistory.push(command); terminalIndex = terminalHistory.length;
    out.textContent += `$ ${command}\n`;
    input.value = ''; $('terminal-run').disabled = true;
    try {
      const response = await fetch('/terminal', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({command})});
      if (!response.ok) throw new Error(await response.text());
      const result = await response.json();
      out.textContent += result.output + (result.exit ? `[exit ${result.exit}]\n` : '') + '\n';
    } catch (error) { out.textContent += `${error.message || 'Terminal unavailable'}\n\n`; }
    $('terminal-run').disabled = false;
    out.scrollTop = out.scrollHeight;
  }
  $('terminal-run').onclick = terminalRun;
  $('terminal-ctrlc').onclick = () => { terminalSend('\x03'); $('terminal-command').focus(); };
  $('terminal-clear').onclick = () => { out.textContent = ''; };
  $('terminal-restart').onclick = () => { if (terminalSocket) { const old = terminalSocket; terminalSocket = null; old.close(); } out.textContent = ''; terminalOpen(); };
  $('terminal-secret').onchange = () => { $('terminal-command').type = $('terminal-secret').checked ? 'password' : 'text'; $('terminal-command').focus(); };
  $('terminal-command').addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); terminalRun(); }
    else if (terminalLive && event.ctrlKey && (event.key === 'c' || event.key === 'C') && !$('terminal-command').selectionEnd) { event.preventDefault(); terminalSend('\x03'); }
    else if (terminalLive && event.ctrlKey && (event.key === 'd' || event.key === 'D')) { event.preventDefault(); terminalSend('\x04'); }
    else if (terminalLive && event.key === 'Tab') { event.preventDefault(); }
    else if (event.key === 'ArrowUp' && terminalIndex > 0) { $('terminal-command').value = terminalHistory[--terminalIndex]; event.preventDefault(); }
    else if (event.key === 'ArrowDown' && terminalIndex < terminalHistory.length) { $('terminal-command').value = terminalHistory[++terminalIndex] || ''; event.preventDefault(); }
  });
  // Asked again each time the tab opens: the dash may have been restarted with --terminal since.
  async function terminalCheck() {
    if (demo()) { $('terminal-note').textContent = 'The preview has no Pi to run commands on: this works on the dash in the car.'; return; }
    try {
      const response = await fetch('/terminal', {cache: 'no-store'});
      const info = response.ok ? await response.json() : null;
      terminalLive = !!info?.sudo;
      for (const id of ['terminal-ctrlc', 'terminal-secret-label', 'terminal-restart']) $(id).hidden = !terminalLive;
      $('terminal-run').textContent = terminalLive ? 'Send' : 'Run';
      $('terminal-note').textContent = !info ? 'Terminal is off. Switching it on in the system profile (terminal) turns it on at the next Update now.'
        : terminalLive ? 'A live shell as the screen user: sudo works, and prompts (a Wi-Fi password, yes/no) wait for your answer. Tick Hide typing before entering a password. Full-screen programs like nano and top do not draw here.'
        : 'Runs as the dash service user: no sudo and not interactive. Press Update now once with --terminal set to install the helper that makes this a live shell with sudo.';
      if (terminalLive && !dialog.querySelector('[data-ops-panel="terminal"]').hidden) terminalOpen();
    } catch { $('terminal-note').textContent = 'The dash did not answer: it may be restarting. Open this tab again in a moment.'; }
  }
  terminalCheck();
  document.querySelector('[data-ops-tab="terminal"]').addEventListener('click', () => setTimeout(terminalCheck, 0));
  const launch = el('button', 'Dash management', 'close-button'); launch.id = 'operations-launch'; launch.type = 'button';
  $('drive-close').before(launch);
  function tab(key) { document.querySelectorAll('[data-ops-panel]').forEach(n => n.hidden = n.dataset.opsPanel !== key); document.querySelectorAll('[data-ops-tab]').forEach(n => n.setAttribute('aria-selected', String(n.dataset.opsTab === key))); if (key === 'support') loadEvents(); }
  // What happened: the dash's event log (hardware/frogdash/eventlog.py), newest first.
  const EVENT_SAMPLE = [[-60, 'warn', 'gps', 'GPS has a position but no speed'], [-3600, 'info', 'engine', 'Engine started'],
    [-3700, 'warn', 'module', 'water/meth silent for 1.4 s (0x300), then back: a restart of the module, or a dropout'], [-7200, 'info', 'dash', 'Dash started']];
  async function loadEvents() {
    let entries;
    if (demo()) entries = EVENT_SAMPLE.map(([ago, level, area, text]) => ({t: Date.now() / 1000 + ago, level, area, text}));
    else {
      try {
        const response = await fetch('/events?limit=80', {cache: 'no-store'});
        if (!response.ok) throw new Error(await response.text());
        entries = (await response.json()).entries || [];
      } catch (error) {
        $('event-summary').textContent = 'Not available: ' + (error.message || 'the dash did not answer').slice(0, 80);
        return;
      }
    }
    const today = new Date().toDateString();
    const shown = [...entries].reverse();
    const problems = entries.filter(e => e.level !== 'info').length;
    $('event-summary').textContent = entries.length ? `${entries.length} entries · ${problems} problem${problems === 1 ? '' : 's'}` : 'Nothing recorded yet';
    $('event-list').replaceChildren(...(shown.length ? shown.map(e => {
      const when = new Date(e.t * 1000), row = el('li');
      row.dataset.tone = e.level === 'error' ? 'bad' : e.level === 'warn' ? 'warn' : 'idle';
      row.append(el('time', (when.toDateString() === today ? '' : when.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ') + when.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})),
        el('b', e.area || ''), el('span', e.text || ''));
      return row;
    }) : [el('li', 'Nothing recorded yet.', 'sw-empty')]));
  }
  document.querySelectorAll('[data-ops-tab], [data-ops-go]').forEach(n => n.onclick = () => tab(n.dataset.opsTab || n.dataset.opsGo));
  $('operations-close').onclick = () => dialog.close();
  launch.onclick = async () => { dialog.showModal(); render(); if (!demo()) await work(async () => { const data = await api('status'); backlight = data.backlight; render(); }); };
  $('demo-park').onclick = () => window.frogdashDemo.scenario(parked() ? 'drive' : 'parked');
  function message(text) { feedback = text; $('operations-result').textContent = text; }
  async function work(fn) { if (busy) return; busy = true; try { await fn(); } catch (e) { message(e.message); } finally { busy = false; render(); } }
  async function api(action, body) { const response = await fetch('/operations/' + action, {method: body === undefined ? 'GET' : 'POST', headers: {'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(12000)}); if (!response.ok) throw new Error(await response.text()); return response.json(); }
  function preferences() { return Object.fromEntries(keys.flatMap(key => { const raw = localStorage.getItem(key); return raw ? [[key, JSON.parse(raw)]] : []; })); }
  function applyPreferences(ui) { for (const key of keys) { if (ui[key]) localStorage.setItem(key, JSON.stringify(ui[key])); else localStorage.removeItem(key); } location.reload(); }
  function download(name, data) { const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'})); const a = el('a'); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); }
  async function change(body) {
    if (!canConfigure()) throw new Error('Connect to the dash service to save configuration.');
    if (demo()) {
      if (body.check) simulated.checks[body.check] = Date.now();
      if (body.ui) simulated.ui = body.ui;
      const m = body.maintenance;
      if (m?.name && ![m.km, m.hours, m.days].some(n => n > 0)) throw new Error('Set at least one maintenance interval.');
      if (m?.name) simulated.maintenance.push({...m, id: crypto.randomUUID().replaceAll('-', ''), remaining: {km: m.km, hours: m.hours, days: m.days}, history: [], due: false});
      if (m?.delete) simulated.maintenance = simulated.maintenance.filter(i => i.id !== m.delete);
      if (m?.complete) { const item = simulated.maintenance.find(i => i.id === m.complete); item.history.push({timestamp_ms: Date.now()}); item.due = false; }
    } else latest.operations = await api('settings', body);
    message(demo() ? 'Simulated change applied; no hardware accessed.' : 'Saved on the Pi.');
  }
  $('maintenance-form').onsubmit = e => { e.preventDefault(); work(() => change({maintenance: {name: $('maintenance-name').value, km: $('maintenance-distance').valueAsNumber * (u.metric ? 1 : 1.609344), hours: $('maintenance-hours').valueAsNumber, days: $('maintenance-days').valueAsNumber}})); };
  $('units-system').value = u.metric ? 'metric' : 'us'; $('units-system').onchange = e => { u.set(e.target.value); render(); };
  $('backlight-form').onsubmit = e => { e.preventDefault(); work(async () => { await api('backlight', {percent: $('backlight-percent').valueAsNumber}); message('LCD brightness applied.'); }); };
  $('profile-save').onclick = () => work(() => change({ui: preferences()}));
  $('profile-load').onclick = () => work(async () => { const data = demo() ? simulated : await api('status'); if (!Object.keys(data.ui || {}).length) throw new Error('No display profile is saved on the Pi.'); applyPreferences(data.ui); });
  $('backup-download').onclick = () => work(async () => { const data = demo() ? {format: 'frogdash-preview-backup', version: 1, ui: preferences(), operations: simulated} : await api('backup', {ui: preferences()}); download('frogdash-backup.json', data); message(demo() ? 'Preview backup downloaded; production restore rejects simulated data.' : 'Backup downloaded.'); });
  $('backup-file').onchange = () => work(async () => { pending = null; const file = $('backup-file').files[0]; if (!file) return; if (file.size > 6000000) throw new Error('Backup exceeds 6 MB.'); const data = JSON.parse(await file.text()); if (data.format !== (demo() ? 'frogdash-preview-backup' : 'frogdash-backup') || ![1, 2].includes(data.version)) throw new Error('Unsupported backup.'); pending = data; $('backup-review').textContent = `${data.software || 'Preview'} · ${data.operations?.maintenance?.length || 0} service reminders. Restore will replace the configuration and reload this display.${!demo() && data.version === 1 ? ' Legacy Pi sender settings will be ignored.' : ''}`; });
  $('backup-restore').onclick = () => work(async () => { if (!pending || !canConfigure()) throw new Error('Connect to the dash service and choose a backup first.'); const result = demo() ? {ui: pending.ui} : await api('restore', pending); applyPreferences(result.ui); });
  $('diagnostic-download').onclick = () => work(async () => { download('frogdash-diagnostic.json', demo() ? {simulated: true, software: simulated} : await api('diagnostic')); message('Diagnostic report downloaded.'); });
  let feedback = '';
  let listSignature = '';
  function render() {
    const s = status(), canEdit = canConfigure() && !busy && !s.restore_pending;
    renderTune();
    $('operations-result').textContent = feedback || (demo() ? 'Preview configuration is editable while the gauges move. Changes are simulated.' : online ? 'Configuration ready. Changes save to the Pi; CAN telemetry is not required.' : 'Connecting to the dash service...');
    $('operations-summary').textContent = `${demo() ? 'SIMULATED · Preview editing enabled' : online ? 'Configuration available' : 'Connecting to the dash service'}${s.error ? ' · ' + s.error : ''}`;
    $('demo-park').hidden = !demo(); $('demo-park').textContent = parked() ? 'Drive demo' : 'Park demo';
    document.querySelectorAll('.ops-edit').forEach(n => { n.inert = !canEdit; n.classList.toggle('configuration-locked', !canEdit); });
    $('backup-restore').disabled = !pending || !canEdit;
    const rows = (id, entries) => $(id).replaceChildren(...entries.map(([label, value]) => { const row = el('p', null, 'ops-status-row'); row.append(el('span', label), el('b', value)); return row; }));
    if (dialog.open) {
      rows('setup-hardware', [['Platform', [s.model, s.os].filter(Boolean).join(' / ') || 'Waiting'], ['CAN', latest.transport?.connected ? 'Connected' : 'No live bus'], ['GPS', latest.values?.['vehicle.speed_kph']?.quality === 'live' ? 'Live speed' : 'No fresh fix'], ['Screen', `${screen.width} × ${screen.height} · viewport ${innerWidth} × ${innerHeight}`],
        ...Object.entries(latest.modules || {}).map(([name, quality]) => [MODULE_NAMES[name] || name, {live: 'Answering', stale: 'Gone quiet', unavailable: 'Not heard'}[quality] || quality])]);
      rows('setup-calibration', [['CAN fuel level', !online ? 'Disconnected' : latest.values?.['vehicle.fuel_pct']?.quality === 'live' ? `${latest.values['vehicle.fuel_pct'].value.toFixed(1)}%` : latest.values?.['vehicle.fuel_pct']?.quality || 'unavailable'], ['Injector estimate', latest.trip?.settings?.enabled ? 'Enabled · verify calibration' : 'Needs dead-time / bank verification'], ['Tank', latest.trip?.settings?.capacity_l ? `${u.volume(latest.trip.settings.capacity_l).toFixed(2)} ${u.volumeUnit}` : demo() ? '15.4 US gal' : 'Waiting'], ['Display units', u.metric ? 'Metric' : 'US']]);
    }
    $('maintenance-distance-label').firstChild.textContent = `Distance · ${u.distanceUnit}`;
    $('support-version').textContent = `Dash ${s.version || 'connecting'} · ${s.os || ''} · Python ${s.python || '—'}`;
    $('backlight-status').textContent = demo() ? 'Hardware only: physical LCD brightness requires a connected Pi display. Use Drive > Display modes to preview software dimming.' : backlight.writable ? `Selected: ${backlight.selected}` : `Unavailable. Detected: ${(backlight.devices || []).join(', ') || 'none'}. Select a supported device in service configuration.`;
    $('backlight-apply').disabled = !backlight.writable || busy || demo();
    $('backlight-percent').disabled = !backlight.writable || busy || demo();
    $('backlight-apply').textContent = demo() ? 'Requires Pi display' : 'Apply to LCD';
    const signature = JSON.stringify([(s.maintenance || []).map(m => ({...m, remaining: Object.fromEntries(Object.entries(m.remaining || {}).map(([k,v]) => [k, Math.round(v)]))})), s.checks, s.capabilities, canEdit, u.metric]);
    if (signature !== listSignature) {
      listSignature = signature;
      $('maintenance-list').replaceChildren(el('h3', 'Upcoming service'));
      if (!s.maintenance?.length) $('maintenance-list').append(el('p', 'No reminders yet.', 'control-note'));
      for (const item of s.maintenance || []) {
        const card = el('article', null, 'service-item'); card.append(el('h4', `${item.due ? 'DUE · ' : ''}${item.name}`));
        card.append(el('p', Object.entries(item.remaining || {}).filter(([key]) => item[key] > 0).map(([key, value]) => `${(key === 'km' ? u.distance(value) : value).toFixed(0)} ${key === 'km' ? u.distanceUnit : key} remaining`).join(' · '), 'control-note'));
        const actions = el('div', null, 'control-row'); for (const [key, label] of [['complete','Record service'],['delete','Remove']]) { const b = el('button', label); b.type = 'button'; b.disabled = !canEdit; b.onclick = () => work(() => change({maintenance: {[key]: item.id}})); actions.append(b); } card.append(actions);
        if (item.history.length) {
          card.append(el('p', 'Last service: ' + new Date(item.history.at(-1).timestamp_ms).toLocaleDateString(), 'control-note'));
          const details = el('details'); details.append(el('summary', `Service history (${item.history.length})`));
          for (const h of [...item.history].reverse()) details.append(el('p', new Date(h.timestamp_ms).toLocaleString() + (Number.isFinite(h.km) ? ` \u00b7 ${u.distance(h.km).toFixed(1)} ${u.distanceUnit} tracked \u00b7 ${h.hours.toFixed(1)} h` : ''), 'control-note'));
          card.append(details);
        }
        $('maintenance-list').append(card);
      }
      $('controller-capabilities').replaceChildren(...(s.capabilities || []).map(c => el('p', `${c.module}: ${c.command}. ${c.readback}. ${c.persistence}.`, 'control-note')));
    }
    // Local display preferences remain editable even without the backend.
    // API-backed calibration only needs the service, not stationary CAN data.
    for (const selector of ['#fuel-settings', '#alert-settings']) {
      const node = document.querySelector(selector);
      if (node) { node.inert = !canConfigure() || s.restore_pending === true; node.classList.toggle('configuration-locked', node.inert); node.title = node.inert ? 'Waiting for the dash service to accept configuration' : ''; }
    }
    $('appearance-access').textContent = demo() ? 'Preview editing enabled \u00b7 changes save on this display' : 'Saved on this display \u00b7 live changes across the dash';
  }
  tab('setup');
  window.addEventListener('frogdash-state', e => { latest = e.detail.snapshot; online = e.detail.connected; render(); renderFirmware(); renderPower(); });
})();
