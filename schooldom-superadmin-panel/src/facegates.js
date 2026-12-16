// Face Gates view: fleet of face / palm-vein / fingerprint terminals.
// Same shape as the POS fleet (register -> assign to a school -> monitor),
// plus the Enrol Students checklist, which works like the Assign Card
// wizard: pick students, they are pushed to the terminal, and each row
// turns green as the person is captured on it. Plain DOM, no build step;
// relies on the helpers in app.js ($, API, ICONS, showToast, ...).

const FG_API = '/api/facegate/fleet/devices/';
const FG_POLL_MS = 4000;

const FG_STATUS = {
  pending_add: ['pill-muted', 'Sending to terminal'],
  on_device: ['pill-gold', 'Capture on terminal'],
  synced: ['pill-green', 'Captured'],
  failed: ['pill-red', 'Failed'],
};
const FG_KIND = { face: 'Face', palm: 'Palm', finger: 'Finger', card: 'Card', password: 'PIN' };

let fgDevices = [];
let fgFilter = 'all';
let fgSelectedId = null;
let fgRoster = [];
let fgPollTimer = null;
let fgModalMode = 'register'; // or 'edit'
let fgPeople = 'students'; // or 'staff'
let fgTimesSchoolId = null;

function fgPill(cls, text) { return `<span class="pill ${cls}">${text}</span>`; }

function fgStatusPill(d) {
  if (!d.is_active) return fgPill('pill-muted', 'Deactivated');
  if (d.is_online) return `<span class="pill pill-green"><span class="pill-dot pulse" style="background:var(--green)"></span>Online</span>`;
  return `<span class="pill pill-red"><span class="pill-dot" style="background:var(--coral)"></span>Offline</span>`;
}

// ---------------------------------------------------------------- List

async function loadFaceGatesView(filterKey) {
  if (filterKey) fgFilter = filterKey;
  if (!$('#fg-table-body').children.length) $('#fg-table-body').innerHTML = skeletonRows(4, 7);
  try {
    const res = await API.get(FG_API + (fgFilter !== 'all' ? `?filter=${fgFilter}` : ''));
    fgDevices = res.data;
    renderFgStats(res.stats);
    renderFgFilters();
    renderFgTable();
    if (fgSelectedId) refreshFgDetail();
    startFaceGatePolling();
  } catch (err) {
    handleApiError(err);
  }
}

function renderFgStats(stats) {
  $('#fg-icon-total').innerHTML = ICONS.face;
  $('#fg-icon-online').innerHTML = ICONS.wifi;
  $('#fg-icon-awaiting').innerHTML = ICONS.clock;
  $('#fg-icon-failed').innerHTML = ICONS.alertTriangle;
  countUp($('#fg-stat-total'), stats.total);
  countUp($('#fg-stat-online'), stats.online);
  countUp($('#fg-stat-awaiting'), stats.awaiting_capture);
  countUp($('#fg-stat-failed'), stats.failed);
}

function renderFgFilters() {
  const filters = ['all', 'online', 'offline', 'inactive', 'needs_attention'];
  $('#fg-filter-bar').innerHTML = filters.map(f => `
    <button class="filter-chip ${f === fgFilter ? 'active' : ''}" data-fg-filter="${f}">
      ${f.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())}
    </button>`).join('');
  $all('[data-fg-filter]').forEach(b => b.addEventListener('click', () => loadFaceGatesView(b.dataset.fgFilter)));
}

function renderFgTable() {
  const search = ($('#fg-search').value || '').trim().toLowerCase();
  const rows = fgDevices.filter(d => !search
    || d.device_id.toLowerCase().includes(search)
    || (d.label || '').toLowerCase().includes(search)
    || (d.school_name || '').toLowerCase().includes(search));
  const body = $('#fg-table-body');
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="7" style="padding:0;"><div class="empty-state">
      <div class="empty-state-icon">${ICONS.face}</div>
      <div class="empty-state-title">No face gates ${fgDevices.length ? 'match' : 'registered yet'}</div>
      <div class="empty-state-desc">Register a terminal by its serial number to start enrolling students on it.</div>
    </div></td></tr>`;
    return;
  }
  body.innerHTML = rows.map(d => `
    <tr class="device-row ${d.id === fgSelectedId ? 'selected' : ''}" data-fg-id="${d.id}">
      <td><div class="cell-with-icon"><span class="table-row-icon">${ICONS.face}</span>
        <div><div class="dev-name">${escapeHtml(d.label || d.device_id)}</div>
        ${d.label ? `<div class="dev-name-sub mono">${escapeHtml(d.device_id)}</div>` : ''}</div></div></td>
      <td>${escapeHtml(d.school_name)}</td>
      <td>${fgStatusPill(d)}</td>
      <td>${d.synced} / ${d.enrolled}</td>
      <td>${d.awaiting_capture ? fgPill('pill-gold', d.awaiting_capture) : '<span style="color:var(--muted)">&mdash;</span>'}
          ${d.failed ? fgPill('pill-red', d.failed + ' failed') : ''}</td>
      <td style="color:var(--muted);font-size:12px;">${timeAgo(d.last_seen_at)}</td>
      <td><span class="card-link">Manage${ICONS.chevronRight}</span></td>
    </tr>`).join('');
  $all('[data-fg-id]').forEach(r => r.addEventListener('click', () => selectFaceGate(r.dataset.fgId)));
}

$('#fg-search').addEventListener('input', debounce(renderFgTable, 200));

// ---------------------------------------------------------------- Detail

function selectFaceGate(id) {
  fgSelectedId = id;
  $('#fg-only-enrolled').checked = false;
  $('#fg-detail').style.display = 'block';
  renderFgTable();
  fgPeople = 'students';
  $all('[data-fg-people]').forEach(b => b.classList.toggle('active', b.dataset.fgPeople === 'students'));
  refreshFgDetail();
  loadFgRoster();
  loadFgPunches();
  loadFgTimes(true);
  loadFgTermUsers();
  $('#fg-detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// How far the terminal's own clock is from the school's time, as last reported.
function fgClockText(d) {
  if (d.clock_skew_seconds === null || d.clock_skew_seconds === undefined) return '<span style="color:var(--muted)">Not reported yet</span>';
  const secs = Math.abs(d.clock_skew_seconds);
  if (secs < 90) return fgPill('pill-green', 'In sync');
  const text = secs >= 3600 ? `${(secs / 3600).toFixed(1)} h` : `${Math.round(secs / 60)} min`;
  return fgPill('pill-red', `${text} ${d.clock_skew_seconds > 0 ? 'fast' : 'slow'}`);
}

// An address change in the last 7 days is worth a look.
function fgIpChanged(d) {
  return !!(d.ip_changed_at && d.previous_ip && Date.now() - new Date(d.ip_changed_at).getTime() < 7 * 86400000);
}

function currentFg() { return fgDevices.find(d => d.id === fgSelectedId); }

function refreshFgDetail() {
  const d = currentFg();
  if (!d) { $('#fg-detail').style.display = 'none'; return; }
  $('#fg-detail-title').textContent = d.label || d.device_id;
  $('#fg-detail-body').innerHTML = `
    <div class="detail-row"><span class="detail-label">${ICONS.devices}Serial</span><span class="detail-value mono">${escapeHtml(d.device_id)}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.checkCircle}Status</span><span class="detail-value">${fgStatusPill(d)}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.school}School</span><span class="detail-value">${escapeHtml(d.school_name)}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.laptop}Firmware</span><span class="detail-value">${escapeHtml(d.firmware_version || 'Not reported')}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.clock}Last seen</span><span class="detail-value">${timeAgo(d.last_seen_at)}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.clock}School time</span><span class="detail-value">${escapeHtml(d.school_time.slice(11))} <span style="color:var(--muted);font-size:11px;">${escapeHtml(d.school_timezone)}</span></span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.clock}Terminal clock</span><span class="detail-value">${fgClockText(d)}</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.wifi}Connects from</span><span class="detail-value mono">${escapeHtml(d.last_ip || 'Not yet')}${fgIpChanged(d) ? ' ' + fgPill('pill-gold', 'IP changed') : ''}</span></div>
    ${fgIpChanged(d) ? `<div style="font-size:11.5px;color:var(--muted);padding:6px 0 0;">Was ${escapeHtml(d.previous_ip)} until ${timeAgo(d.ip_changed_at)}. Expected if the school's internet changed; otherwise check nobody else is using this serial.</div>` : ''}
    <div class="detail-row"><span class="detail-label">${ICONS.students}Enrolled</span><span class="detail-value">${d.enrolled} (${d.synced} captured)</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.refresh}Commands waiting</span><span class="detail-value">${d.pending_commands}</span></div>
    <div class="detail-actions">
      <button class="btn btn-secondary" data-fg-action="sync">Set time from school</button>
      <button class="btn btn-secondary" data-fg-action="push">Resend names</button>
      <button class="btn btn-secondary" data-fg-action="edit">Rename / Move</button>
      ${d.is_active
        ? '<button class="btn btn-secondary" data-fg-action="deactivate">Deactivate</button>'
        : '<button class="btn btn-secondary" data-fg-action="activate">Reactivate</button><button class="btn btn-danger" data-fg-action="delete">Delete</button>'}
    </div>`;
  $all('[data-fg-action]').forEach(b => b.addEventListener('click', () => fgAction(b.dataset.fgAction)));
}

$('#fg-detail-close').innerHTML = ICONS.x;
$('#fg-detail-close').addEventListener('click', () => {
  fgSelectedId = null;
  $('#fg-detail').style.display = 'none';
  renderFgTable();
});

async function fgAction(action) {
  const d = currentFg();
  if (!d) return;
  try {
    if (action === 'edit') return openFgModal('edit', d);
    if (action === 'delete') {
      if (!confirm('Delete this terminal and its enrolment list? It will have to be registered again.')) return;
      await API.post(`${FG_API}${d.id}/delete/`, {});
      fgSelectedId = null;
      $('#fg-detail').style.display = 'none';
      showToast('Face gate deleted.');
    } else if (action === 'sync') {
      showToast((await API.post(`${FG_API}${d.id}/sync-time/`, {})).message);
    } else if (action === 'push') {
      showToast((await API.post(`${FG_API}${d.id}/push-pending/`, {})).message);
    } else if (action === 'deactivate') {
      if (!confirm('Deactivate this terminal? It will stop being accepted until reactivated; it keeps its check-ins and uploads them later.')) return;
      await API.post(`${FG_API}${d.id}/update/`, { is_active: false });
    } else if (action === 'activate') {
      await API.post(`${FG_API}${d.id}/update/`, { is_active: true });
    }
    loadFaceGatesView();
    loadFgRoster();
  } catch (err) {
    handleApiError(err);
  }
}

// ---------------------------------------------------------------- Roster / enrol

async function loadFgRoster() {
  if (!fgSelectedId) return;
  const klass = $('#fg-class-select').value;
  const only = $('#fg-only-enrolled').checked ? 'enrolled' : '';
  const qs = `?class=${encodeURIComponent(klass)}${only ? '&only=enrolled' : ''}${fgPeople === 'staff' ? '&people=staff' : ''}`;
  try {
    const res = await API.get(`${FG_API}${fgSelectedId}/roster/${qs}`);
    const select = $('#fg-class-select');
    const keep = select.value;
    select.innerHTML = `<option value="">${fgPeople === 'staff' ? 'All staff' : 'All classes'}</option>` + res.classes
      .map(c => `<option value="${escapeHtml(c.name)}">${escapeHtml(c.label || c.name || '(no class)')} (${c.count})</option>`).join('');
    select.value = keep;
    fgRoster = res.students;
    renderFgRoster();
  } catch (err) {
    handleApiError(err);
  }
}

function renderFgRoster() {
  const next = fgRoster.find(s => s.status === 'on_device');
  $('#fg-next-banner').innerHTML = next ? `
    <div style="background:var(--gold-soft);border-radius:var(--radius-sm);padding:12px 16px;margin-bottom:12px;display:flex;align-items:center;gap:14px;">
      <div style="font-size:30px;font-weight:800;color:var(--gold);min-width:56px;text-align:center;">${next.device_number}</div>
      <div style="font-size:13px;"><strong>Next to capture: ${escapeHtml(next.name)}</strong>${next.class_name ? ' &middot; ' + escapeHtml(next.class_name) : ''}<br>
      <span style="color:var(--muted);">On the terminal open User Management, pick ID ${next.device_number}, and enrol their face, palm or finger.</span></div>
    </div>` : '';
  const body = $('#fg-roster-body');
  if (!fgRoster.length) {
    body.innerHTML = '<tr><td colspan="6" style="padding:18px;text-align:center;color:var(--muted);">No students to show.</td></tr>';
    return;
  }
  const checked = new Set($all('.fg-pick:checked').map(c => c.value));
  body.innerHTML = fgRoster.map(s => {
    const st = s.status ? FG_STATUS[s.status] : null;
    const captured = s.biometrics.map(k => FG_KIND[k] || k).join(', ');
    return `<tr>
      <td><input type="checkbox" class="fg-pick" value="${s.id}" ${checked.has(s.id) ? 'checked' : ''} /></td>
      <td class="mono">${s.device_number ?? '&mdash;'}</td>
      <td><div style="font-weight:700;">${escapeHtml(s.name)}</div><div class="mono">${escapeHtml(s.student_id)}</div></td>
      <td>${escapeHtml(s.class_name || '')}</td>
      <td>${st ? fgPill(st[0], st[1]) : '<span style="color:var(--muted);font-size:12px;">Not on terminal</span>'}
          ${s.error ? `<div style="font-size:11px;color:var(--coral);">${escapeHtml(s.error)}</div>` : ''}</td>
      <td style="font-size:12px;">${captured || '&mdash;'}</td>
    </tr>`;
  }).join('');
}

function fgPicked() { return $all('.fg-pick:checked').map(c => c.value); }

// Payload keys differ by tab: students are picked by profile id, staff by user id.
function fgPayload(ids) { return fgPeople === 'staff' ? { staff_ids: ids } : { student_ids: ids }; }

$all('[data-fg-people]').forEach(btn => btn.addEventListener('click', () => {
  fgPeople = btn.dataset.fgPeople;
  $all('[data-fg-people]').forEach(b => b.classList.toggle('active', b === btn));
  $('#fg-class-select').value = '';
  $('#fg-select-all').checked = false;
  loadFgRoster();
}));

$('#fg-class-select').addEventListener('change', loadFgRoster);
$('#fg-only-enrolled').addEventListener('change', loadFgRoster);
$('#fg-select-all').addEventListener('change', e => $all('.fg-pick').forEach(c => { c.checked = e.target.checked; }));

async function fgEnrol(payload) {
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/enroll/`, payload)).message);
    loadFgRoster();
    loadFaceGatesView();
  } catch (err) { handleApiError(err); }
}

$('#fg-enrol-class-btn').addEventListener('click', () => {
  const klass = $('#fg-class-select').value;
  if (!klass) return showToast('Pick a class or role first, or tick people and use Push selected.', true);
  fgEnrol(fgPeople === 'staff' ? { staff_role: klass } : { class_name: klass });
});
$('#fg-enrol-selected-btn').addEventListener('click', () => {
  const ids = fgPicked();
  if (!ids.length) return showToast('Tick at least one person.', true);
  fgEnrol(fgPayload(ids));
});
$('#fg-cancel-pending-btn').addEventListener('click', async () => {
  const ids = fgPicked();
  const waiting = fgRoster.filter(r => r.status === 'pending_add').length;
  if (!waiting) return showToast('Nothing is waiting to be sent.', true);
  const scope = ids.length ? 'the ticked people who are still waiting' : `all ${waiting} waiting`;
  if (!confirm(`Cancel ${scope}? Anyone already on the terminal is left alone - use Remove selected for them.`)) return;
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/cancel-pending/`, ids.length ? fgPayload(ids) : {})).message);
    loadFgRoster();
    loadFaceGatesView();
  } catch (err) { handleApiError(err); }
});

$('#fg-remove-selected-btn').addEventListener('click', async () => {
  const ids = fgPicked();
  if (!ids.length) return showToast('Tick at least one person.', true);
  if (!confirm(`Remove ${ids.length} ${ids.length === 1 ? 'person' : 'people'} from this terminal? Their captured face / palm / finger is deleted from it.`)) return;
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/unenroll/`, fgPayload(ids))).message);
    loadFgRoster();
    loadFaceGatesView();
  } catch (err) { handleApiError(err); }
});

// ---------------------------------------------------------------- Register / edit modal

$('#fg-modal-close').innerHTML = ICONS.x;

async function openFgModal(mode, device) {
  fgModalMode = mode;
  try {
    if (!schoolsCache.length) schoolsCache = (await API.get('/api/device-fleet/schools/')).data;
  } catch (err) { return handleApiError(err); }
  $('#fg-modal-title').textContent = mode === 'edit' ? 'Rename / Move Face Gate' : 'Register Face Gate';
  $('#fg-modal-serial-wrap').style.display = mode === 'edit' ? 'none' : 'block';
  $('#fg-modal-serial').value = '';
  $('#fg-modal-label').value = device ? device.label : '';
  $('#fg-modal-school').innerHTML = schoolsCache
    .map(s => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join('');
  if (device) $('#fg-modal-school').value = device.school_id;
  $('#fg-modal-error').style.display = 'none';
  $('#fg-modal').classList.add('active');
}

function closeFgModal() { $('#fg-modal').classList.remove('active'); }
$('#fg-register-btn').addEventListener('click', () => openFgModal('register'));
$('#fg-modal-close').addEventListener('click', closeFgModal);
$('#fg-modal-cancel').addEventListener('click', closeFgModal);

$('#fg-modal-confirm').addEventListener('click', async () => {
  const label = $('#fg-modal-label').value.trim();
  const schoolId = $('#fg-modal-school').value;
  try {
    if (fgModalMode === 'edit') {
      await API.post(`${FG_API}${fgSelectedId}/update/`, { label, school_id: schoolId });
      showToast('Face gate updated.');
    } else {
      const serial = $('#fg-modal-serial').value.trim();
      const res = await API.post(`${FG_API}register/`, { device_id: serial, school_id: schoolId, label });
      showToast(res.created ? 'Face gate registered. Its clock syncs on the first poll.' : 'Face gate already registered - reactivated.');
    }
    closeFgModal();
    loadFaceGatesView();
  } catch (err) {
    const box = $('#fg-modal-error');
    box.textContent = err.message;
    box.style.display = 'block';
  }
});

// ---------------------------------------------------------------- Live refresh

function startFaceGatePolling() {
  if (fgPollTimer) return;
  fgPollTimer = setInterval(() => {
    if ($('#view-facegates').style.display === 'none') return stopFaceGatePolling();
    if (fgSelectedId) { loadFgRoster(); loadFgPunches(); }
    loadFaceGatesView();
  }, FG_POLL_MS);
}

function stopFaceGatePolling() {
  clearInterval(fgPollTimer);
  fgPollTimer = null;
}


// ---------------------------------------------------------------- Recent taps

const FG_OUTCOME = {
  recorded: ['pill-green', 'Recorded'], too_early: ['pill-muted', 'Too early'], too_soon: ['pill-muted', 'Too soon after clock-in'],
  already_out: ['pill-muted', 'Already clocked out'], wallet_empty: ['pill-red', 'SMS wallet empty'], rejected: ['pill-red', 'Rejected'],
};
const FG_WINDOW = { early: 'Clock-in', late: 'Late', clockout: 'Clock-out', other: 'After clock-out', too_early: 'Before clock-in' };

async function loadFgPunches() {
  if (!fgSelectedId) return;
  try {
    const res = await API.get(`${FG_API}${fgSelectedId}/punches/`);
    $('#fg-punch-sub').textContent = res.punches.length ? `Last ${res.punches.length}` : '';
    $('#fg-punch-body').innerHTML = res.punches.length ? res.punches.map(p => {
      const out = FG_OUTCOME[p.outcome] || ['pill-muted', p.outcome];
      const result = p.outcome === 'recorded' ? p.action_label : out[1];
      return `<tr>
        <td class="mono">${escapeHtml(p.time)}</td>
        <td>${escapeHtml(p.name)}${p.person_type === 'staff' ? ' ' + fgPill('pill-blue', 'Staff') : ''}</td>
        <td>${escapeHtml(FG_WINDOW[p.window] || p.window || '')}</td>
        <td>${fgPill(out[0], escapeHtml(result))}</td></tr>`;
    }).join('') : '<tr><td colspan="4" style="padding:18px;text-align:center;color:var(--muted);">No taps yet.</td></tr>';
  } catch (err) { /* a missed refresh just retries on the next tick */ }
}

// ---------------------------------------------------------------- Class gate times

async function loadFgTimes(force) {
  const d = currentFg();
  if (!d) return;
  if (!force && fgTimesSchoolId === d.school_id && $('#fg-times-body').children.length) return;
  fgTimesSchoolId = d.school_id;
  try {
    const res = await API.get(`/api/facegate/fleet/schools/${d.school_id}/gate-times/`);
    const s = res.school;
    const input = (cls, val, ph) => `<input class="text-input fg-time ${cls}" type="time" value="${val || ''}" placeholder="${ph}" style="width:112px;padding:7px 8px;" />`;
    $('#fg-times-body').innerHTML = `
      <div style="padding:14px 20px;border-bottom:1px solid var(--border);">
        <div style="font-weight:700;font-size:13px;margin-bottom:2px;">Whole school times</div>
        <div style="font-size:12px;color:var(--muted);margin-bottom:10px;">Used by every class without its own times, and by staff and admins. These are the school's gate settings, so the RFID gates use them too.</div>
        <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;" id="fg-school-times">
          <label style="font-size:11.5px;color:var(--muted);">Clock-in opens<br>${input('s-early_start', s.early_start, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Late from<br>${input('s-early_end', s.early_end, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Clock-out opens<br>${input('s-clockout_start', s.clockout_start, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Clock-out closes<br>${input('s-clockout_end', s.clockout_end, '')}</label>
        </div>
        <div style="display:flex;align-items:center;gap:8px;margin-top:14px;">
          <input type="checkbox" id="fg-shift2-toggle" ${s.shift2 ? 'checked' : ''} style="width:15px;height:15px;" />
          <label for="fg-shift2-toggle" style="font-weight:700;font-size:13px;">Shift 2</label>
          <span style="font-size:12px;color:var(--muted);">For a school running a second cohort through the face gate at a different time of day. Face gates only - RFID gates always use the times above.</span>
        </div>
        <div style="display:${s.shift2 ? 'flex' : 'none'};gap:12px;flex-wrap:wrap;align-items:flex-end;margin-top:10px;" id="fg-school-shift2-times">
          <label style="font-size:11.5px;color:var(--muted);">Clock-in opens<br>${input('s-shift2_early_start', s.shift2?.early_start, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Late from<br>${input('s-shift2_early_end', s.shift2?.early_end, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Clock-out opens<br>${input('s-shift2_clockout_start', s.shift2?.clockout_start, '')}</label>
          <label style="font-size:11.5px;color:var(--muted);">Clock-out closes<br>${input('s-shift2_clockout_end', s.shift2?.clockout_end, '')}</label>
        </div>
        <div style="margin-top:12px;">
          <button class="btn btn-primary" id="fg-school-times-save" style="padding:9px 16px;font-size:12.5px;">Save school times</button>
        </div>
      </div>
      <table><thead><tr><th>Class</th><th>Clock-in opens</th><th>Late from</th><th>Clock-out opens</th><th>Clock-out closes</th><th></th></tr></thead>
      <tbody>${res.classes.map(c => `
        <tr data-fg-class="${c.id}">
          <td style="font-weight:700;">${escapeHtml(c.name)} ${c.custom ? fgPill('pill-blue', 'Custom') : ''}</td>
          <td>${input('t-early_start', c.custom?.early_start, s.early_start)}</td>
          <td>${input('t-early_end', c.custom?.early_end, s.early_end)}</td>
          <td>${input('t-clockout_start', c.custom?.clockout_start, s.clockout_start)}</td>
          <td>${input('t-clockout_end', c.custom?.clockout_end, s.clockout_end)}</td>
          <td style="white-space:nowrap;">
            <span class="card-link" data-fg-time-save="${c.id}">Save</span>
            ${c.custom ? `&nbsp;&nbsp;<span class="card-link" style="color:var(--coral);" data-fg-time-reset="${c.id}">Use school times</span>` : ''}
          </td>
        </tr>`).join('') || '<tr><td colspan="6" style="padding:18px;text-align:center;color:var(--muted);">This school has no classes yet.</td></tr>'}
      </tbody></table>`;
    $('#fg-school-times-save').addEventListener('click', saveFgSchoolTimes);
    $('#fg-shift2-toggle').addEventListener('change', e => {
      $('#fg-school-shift2-times').style.display = e.target.checked ? 'flex' : 'none';
    });
    $all('[data-fg-time-save]').forEach(l => l.addEventListener('click', () => saveFgTimes(l.dataset.fgTimeSave)));
    $all('[data-fg-time-reset]').forEach(l => l.addEventListener('click', () => saveFgTimes(l.dataset.fgTimeReset, true)));
  } catch (err) { handleApiError(err); }
}

async function saveFgTimes(classId, reset) {
  const d = currentFg();
  if (!d) return;
  const row = document.querySelector(`[data-fg-class="${classId}"]`);
  const body = { class_id: Number(classId) };
  if (reset) body.reset = true;
  else ['early_start', 'early_end', 'clockout_start', 'clockout_end'].forEach(f => {
    const el = row.querySelector('.t-' + f);
    body[f] = el.value || el.placeholder;  // an untouched box keeps the school time shown in it
  });
  try {
    showToast((await API.post(`/api/facegate/fleet/schools/${d.school_id}/gate-times/set/`, body)).message);
    loadFgTimes(true);
  } catch (err) { handleApiError(err); }
}

async function saveFgSchoolTimes() {
  const d = currentFg();
  if (!d) return;
  const body = {};
  ['early_start', 'early_end', 'clockout_start', 'clockout_end'].forEach(f => {
    body[f] = document.querySelector('#fg-school-times .s-' + f).value;
  });
  if ($('#fg-shift2-toggle').checked) {
    ['early_start', 'early_end', 'clockout_start', 'clockout_end'].forEach(f => {
      body['shift2_' + f] = document.querySelector('#fg-school-shift2-times .s-shift2_' + f).value;
    });
  }
  try {
    showToast((await API.post(`/api/facegate/fleet/schools/${d.school_id}/gate-times/school/`, body)).message);
    loadFgTimes(true);
  } catch (err) { handleApiError(err); }
}


// ---------------------------------------------------------------- Terminal users

let fgScanTimer = null;

function stopFgScanWait() { clearInterval(fgScanTimer); fgScanTimer = null; $('#fg-scan-btn').disabled = false; $('#fg-scan-btn').textContent = 'Check terminal users'; }

async function loadFgTermUsers() {
  if (!fgSelectedId) return null;
  try {
    const res = await API.get(`${FG_API}${fgSelectedId}/terminal-users/`);
    const body = $('#fg-termusers-body');
    if (!res.scanned_at) {
      body.innerHTML = '<span style="color:var(--muted);font-size:12.5px;">Press "Check terminal users" to ask the terminal for its list.</span>';
      return res;
    }
    const when = new Date(res.scanned_at).toLocaleString();
    const unknown = res.unknown.length ? `
      <div style="background:var(--coral-soft);border-radius:var(--radius-sm);padding:12px 16px;margin-bottom:12px;">
        <div style="font-weight:700;font-size:13px;color:var(--coral);margin-bottom:6px;">${res.unknown.length} ID(s) on the terminal that SchoolDom doesn't know</div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;">${res.unknown.map(u =>
          `<label style="font-size:13px;display:flex;align-items:center;gap:5px;"><input type="checkbox" class="fg-stray" value="${u.id}" /> ID ${u.id}</label>`).join('')}</div>
        <button class="btn btn-danger" id="fg-delete-ids-btn" style="padding:8px 14px;font-size:12.5px;">Delete ticked IDs from the terminal</button>
        <span style="font-size:11.5px;color:var(--muted);margin-left:8px;">Nothing is ticked for you. Ticked IDs lose their faces, palms and fingers on the terminal.</span>
      </div>` : `<div style="font-size:13px;color:var(--green);margin-bottom:10px;">No unknown IDs on the terminal.</div>`;
    const missing = res.missing.length ? `
      <div style="font-size:12.5px;color:var(--gold);margin-bottom:8px;">Marked captured here but not on the terminal: ${res.missing.map(m => escapeHtml(m.name) + ' (ID ' + m.id + ')').join(', ')}. Capture them again.</div>` : '';
    body.innerHTML = `${unknown}${missing}
      <div style="font-size:12px;color:var(--muted);">${res.known.length} of SchoolDom's people have a capture on the terminal. Checked ${escapeHtml(when)}. Only people with a captured face, palm or finger are listed.</div>`;
    const del = $('#fg-delete-ids-btn');
    if (del) del.addEventListener('click', deleteFgStrays);
    return res;
  } catch (err) { handleApiError(err); return null; }
}

$('#fg-scan-btn').addEventListener('click', async () => {
  if (!fgSelectedId) return;
  const before = (await loadFgTermUsers())?.scanned_at || null;
  try {
    await API.post(`${FG_API}${fgSelectedId}/scan-users/`, {});
  } catch (err) { return handleApiError(err); }
  $('#fg-scan-btn').disabled = true;
  $('#fg-scan-btn').textContent = 'Waiting for the terminal...';
  let tries = 0;
  fgScanTimer = setInterval(async () => {
    tries += 1;
    const res = await loadFgTermUsers();
    if (res && res.scanned_at && res.scanned_at !== before) { stopFgScanWait(); showToast('Terminal list updated.'); }
    else if (tries >= 20) { stopFgScanWait(); showToast('The terminal did not answer. It may be offline, or have no captured users.', true); }
  }, 3000);
});

async function deleteFgStrays() {
  const ids = $all('.fg-stray:checked').map(c => Number(c.value));
  if (!ids.length) return showToast('Tick at least one ID.', true);
  if (!confirm(`Delete ${ids.length} ID(s) from the terminal? Their captured faces, palms and fingers are removed.`)) return;
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/delete-ids/`, { ids })).message);
    loadFgTermUsers();
  } catch (err) { handleApiError(err); }
}
