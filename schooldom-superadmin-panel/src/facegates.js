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
  refreshFgDetail();
  loadFgRoster();
  $('#fg-detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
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
    <div class="detail-row"><span class="detail-label">${ICONS.wifi}Connects from</span><span class="detail-value mono">${escapeHtml(d.last_ip || 'Not yet')}${fgIpChanged(d) ? ' ' + fgPill('pill-gold', 'IP changed') : ''}</span></div>
    ${fgIpChanged(d) ? `<div style="font-size:11.5px;color:var(--muted);padding:6px 0 0;">Was ${escapeHtml(d.previous_ip)} until ${timeAgo(d.ip_changed_at)}. Expected if the school's internet changed; otherwise check nobody else is using this serial.</div>` : ''}
    <div class="detail-row"><span class="detail-label">${ICONS.students}Enrolled</span><span class="detail-value">${d.enrolled} (${d.synced} captured)</span></div>
    <div class="detail-row"><span class="detail-label">${ICONS.refresh}Commands waiting</span><span class="detail-value">${d.pending_commands}</span></div>
    <div class="detail-actions">
      <button class="btn btn-secondary" data-fg-action="sync">Sync clock</button>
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
  const qs = `?class=${encodeURIComponent(klass)}${only ? '&only=enrolled' : ''}`;
  try {
    const res = await API.get(`${FG_API}${fgSelectedId}/roster/${qs}`);
    const select = $('#fg-class-select');
    const keep = select.value;
    select.innerHTML = '<option value="">All classes</option>' + res.classes
      .map(c => `<option value="${escapeHtml(c.name)}">${escapeHtml(c.name || '(no class)')} (${c.count})</option>`).join('');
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
  if (!klass) return showToast('Pick a class first, or tick students and use Push selected.', true);
  fgEnrol({ class_name: klass });
});
$('#fg-enrol-selected-btn').addEventListener('click', () => {
  const ids = fgPicked();
  if (!ids.length) return showToast('Tick at least one student.', true);
  fgEnrol({ student_ids: ids });
});
$('#fg-photos-btn').addEventListener('click', async () => {
  const ids = fgPicked();
  const klass = $('#fg-class-select').value;
  const payload = ids.length ? { student_ids: ids } : (klass ? { class_name: klass } : null);
  if (!payload) return showToast('Tick students (try one first) or pick a class.', true);
  if (!confirm('Send profile pictures to the terminal for students not yet captured? Experimental: the terminal may or may not build a face from the photo. Try one student first and check the terminal.')) return;
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/push-photos/`, payload)).message);
    loadFgRoster();
  } catch (err) { handleApiError(err); }
});

$('#fg-remove-selected-btn').addEventListener('click', async () => {
  const ids = fgPicked();
  if (!ids.length) return showToast('Tick at least one student.', true);
  if (!confirm(`Remove ${ids.length} student(s) from this terminal? Their captured face / palm / finger is deleted from it.`)) return;
  try {
    showToast((await API.post(`${FG_API}${fgSelectedId}/unenroll/`, { student_ids: ids })).message);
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
    if (fgSelectedId) loadFgRoster();
    loadFaceGatesView();
  }, FG_POLL_MS);
}

function stopFaceGatePolling() {
  clearInterval(fgPollTimer);
  fgPollTimer = null;
}
