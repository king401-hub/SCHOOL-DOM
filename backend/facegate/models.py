"""Models for the vendor face-recognition SchoolGate terminal integration -
the "cloud solution" HTTP+JSON protocol (device registers/heartbeats with
`cmd`/`sn`, the server answers a heartbeat with a queued command instead of
a plain ack when one is pending - see facegate/views.py's module docstring
for why that needs no new infrastructure).

This repurposes an app originally built against a *different* vendor's
protocol (`deviceId`/`selectPassInfo`/`insertNoteFace`) - that device choice
turned out to be wrong and was never deployed to a real school, but the
model shapes below (and facegate/services.py's attendance-integration
logic) needed almost no change to fit the new protocol: both need a
tenant-scoped device row, a generic pending-command queue by boolean flag
(restart/shutdown/opendoor), and a way to bridge a real user's UUID to the
small numeric id (`enrollid` in this protocol, `employeeNumberId` in the
old one) these vendor protocols require.
"""
import uuid

from django.db import models


class FaceGateDevice(models.Model):
    """One row per physical terminal. `device_id` is the vendor's own
    serial number (the protocol's `sn` field), printed on the unit - it is
    also the device's ONLY credential in this protocol (see
    facegate/views.py's module docstring for why that's weak, and the
    IP-allowlist recommendation that goes with it)."""

    PROTOCOL_FK = 'fk'
    PROTOCOL_CLOUD = 'cloud'
    PROTOCOL_CHOICES = [
        (PROTOCOL_FK, 'FK (realtime_glog / receive_cmd)'),
        (PROTOCOL_CLOUD, 'Cloud solution (cmd / sn JSON)'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        'core.SchoolTenant', on_delete=models.CASCADE, related_name='facegate_devices',
    )
    device_id = models.CharField(max_length=63, unique=True)
    # Which wire protocol this unit speaks. Every unit in the field is FK;
    # the cloud handler flips it on the device's first `reg`.
    protocol = models.CharField(max_length=10, choices=PROTOCOL_CHOICES, default=PROTOCOL_FK)
    label = models.CharField(max_length=100, blank=True, default='')
    device_type = models.CharField(max_length=31, blank=True, default='')
    firmware_version = models.CharField(max_length=63, blank=True, default='')
    mac_address = models.CharField(max_length=31, blank=True, default='')
    is_active = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # Where the terminal's requests came from (nginx's X-Forwarded-For).
    # Port 8001 is open to the internet, so the serial number is the only
    # credential: we record the source address and flag changes so a
    # copied serial or a moved terminal is visible in the Face Gates screen.
    # What the terminal's own clock said on its last poll, as seconds ahead
    # (+) or behind (-) the server, and when. Shown in the panel next to the
    # school's time so a drifting terminal is obvious.
    # The user IDs the terminal said it holds (GET_USER_ID_LIST) and when. The
    # terminal only lists people with a captured biometric, which is exactly
    # who can block a new capture as a duplicate.
    terminal_user_ids = models.JSONField(default=list, blank=True)
    terminal_users_at = models.DateTimeField(null=True, blank=True)
    clock_skew_seconds = models.IntegerField(null=True, blank=True)
    clock_reported_at = models.DateTimeField(null=True, blank=True)
    last_ip = models.GenericIPAddressField(null=True, blank=True)
    previous_ip = models.GenericIPAddressField(null=True, blank=True)
    ip_changed_at = models.DateTimeField(null=True, blank=True)

    # Handed out sequentially to each new FaceGateEnrollment on this device -
    # the device's own `enrollid` field must be pure numeric, so a SchoolDom
    # user's real (UUID) id can't be sent as-is.
    next_employee_number = models.PositiveIntegerField(default=1)

    # One-shot commands delivered on the device's NEXT checklive/reg poll
    # (this protocol has no dedicated "any commands for me?" endpoint like
    # the old one's device_select_restart - the queued command is returned
    # in place of the plain heartbeat ack instead) - cleared the moment
    # they're served (pop semantics, see views.device_api's _handle_checklive).
    pending_restart = models.BooleanField(default=False)
    pending_shutdown = models.BooleanField(default=False)
    pending_opendoor = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Face Gate Device'
        verbose_name_plural = 'Face Gate Devices'
        ordering = ['tenant', 'label']

    def __str__(self):
        return f'{self.label or self.device_id} ({self.tenant_id})'

    def allocate_employee_number(self):
        """Atomically hand out the next numeric id for a new enrollment on
        this device and advance the counter - see
        FaceGateEnrollment.device_employee_number. Caller must already hold
        a row lock (select_for_update) on this device."""
        number = self.next_employee_number
        self.next_employee_number = number + 1
        self.save(update_fields=['next_employee_number', 'updated_at'])
        return number

    def allocate_lowest_free_number(self):
        """FK terminals: hand out the lowest number nobody on this device holds
        - so removing students and pushing them again gives them 1, 2, 3...
        again instead of ever-higher numbers. Returns (number, reused);
        `reused` means the number was used before, so the terminal may still
        hold someone's data under it (see fk_commands.queue_clean_slate).
        Same locking rule as allocate_employee_number."""
        taken = set(self.enrollments.values_list('device_employee_number', flat=True))
        # Never hand out a number the terminal itself reported holding (someone
        # enrolled there by hand): pushing a new person onto it, or wiping it
        # first, would overwrite or delete that person's data.
        taken |= {int(n) for n in (self.terminal_user_ids or [])}
        number = 1
        while number in taken:
            number += 1
        reused = number < self.next_employee_number
        if number >= self.next_employee_number:
            self.next_employee_number = number + 1
            self.save(update_fields=['next_employee_number', 'updated_at'])
        return number, reused


class FaceGateEnrollment(models.Model):
    """One row per (device, person) that should exist on that specific
    terminal. Created/removed by an admin action (see
    facegate.services.enroll_user_on_device); a PENDING_ADD row here is
    what views.py's _handle_checklive pushes down as a `senduser` command
    on the device's next heartbeat - never driven by querying
    StudentProfile/User directly - that keeps each device's roster
    explicit, revocable per-terminal, and lets one school run several
    gates with different rosters (e.g. a staff-only side door)."""

    STATUS_PENDING_ADD = 'pending_add'
    # FK terminals: the name/ID reached the device (SET_USER_INFO came back
    # OK) and it now waits for someone to capture a face, palm or finger on
    # the terminal itself.
    STATUS_ON_DEVICE = 'on_device'
    STATUS_SYNCED = 'synced'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_PENDING_ADD, 'Pending add'),
        (STATUS_ON_DEVICE, 'On device, awaiting capture'),
        (STATUS_SYNCED, 'Synced'),
        (STATUS_FAILED, 'Failed'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(FaceGateDevice, on_delete=models.CASCADE, related_name='enrollments')
    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='facegate_enrollments')
    device_employee_number = models.PositiveIntegerField()
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default=STATUS_PENDING_ADD)
    error_message = models.CharField(max_length=255, blank=True, default='')

    # Set the moment the device reports (via `senduser`) that someone
    # pressed a finger on ITS OWN sensor for this enrollid - a fingerprint
    # template can only be captured in person on the terminal, never pushed
    # down from the server like a face photo (see facegate/views.py's
    # _handle_senduser), so this is bookkeeping only: we deliberately never
    # store the raw template itself, only whether one exists on this
    # specific device, which is also the right call for a sensitive
    # biometric - less of it at rest, not more.
    fingerprint_enrolled_at = models.DateTimeField(null=True, blank=True)

    # Which biometrics the FK terminal reported capturing for this person
    # (comma-separated: face, palm, finger, card, password) - bookkeeping
    # only, same as above: the templates themselves are never stored.
    biometrics = models.CharField(max_length=64, blank=True, default='')

    # De-dupes a repeated check-in upload for the exact same event - the
    # vendor protocol retries a `sendlog` batch until it gets back success,
    # which must never replay as a second clock toggle. See
    # facegate.services.record_checkin.
    last_note_time = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Face Gate Enrollment'
        verbose_name_plural = 'Face Gate Enrollments'
        constraints = [
            models.UniqueConstraint(fields=['device', 'user'], name='unique_facegate_enrollment_per_device'),
            models.UniqueConstraint(
                fields=['device', 'device_employee_number'],
                name='unique_facegate_employee_number_per_device',
            ),
        ]
        indexes = [
            models.Index(fields=['device', 'status'], name='facegate_enroll_dev_stat_idx'),
        ]

    def __str__(self):
        return f'{self.user.get_full_name()} on {self.device.label or self.device.device_id} ({self.status})'


class FaceGateCommand(models.Model):
    """One server-to-device command for an FK-protocol terminal. The device
    polls with `receive_cmd`; the oldest QUEUED row is handed over in that
    reply (cmd_code + framed JSON body, trans_id = this row's pk) and the
    device answers later with `send_cmd_result` carrying the same trans_id
    and a cmd_return_code. See fk_protocol.py."""

    SET_USER_INFO = 'SET_USER_INFO'
    DELETE_USER = 'DELETE_USER'
    SET_TIME = 'SET_TIME'
    GET_USER_ID_LIST = 'GET_USER_ID_LIST'

    STATUS_QUEUED = 'queued'
    STATUS_SENT = 'sent'
    STATUS_OK = 'ok'
    STATUS_ERROR = 'error'
    STATUS_CHOICES = [
        (STATUS_QUEUED, 'Queued'),
        (STATUS_SENT, 'Sent, awaiting result'),
        (STATUS_OK, 'OK'),
        (STATUS_ERROR, 'Error'),
    ]

    id = models.BigAutoField(primary_key=True)
    device = models.ForeignKey(FaceGateDevice, on_delete=models.CASCADE, related_name='commands')
    enrollment = models.ForeignKey(
        FaceGateEnrollment, null=True, blank=True, on_delete=models.SET_NULL, related_name='commands',
    )
    cmd_code = models.CharField(max_length=31)
    params = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    return_code = models.CharField(max_length=63, blank=True, default='')
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Face Gate Command'
        verbose_name_plural = 'Face Gate Commands'
        ordering = ['id']
        indexes = [models.Index(fields=['device', 'status'], name='facegate_cmd_dev_stat_idx')]

    def __str__(self):
        return f'{self.cmd_code} #{self.pk} -> {self.device.device_id} ({self.status})'


class FaceGatePunch(models.Model):
    """Every tap a terminal reported, with how it was classified and what came
    of it. This is the audit trail behind the attendance records: it keeps
    taps that were ignored (too early, too soon after clocking in, wallet
    empty) as well as the ones that became a clock-in or clock-out, for
    students and staff alike."""

    PERSON_STUDENT = 'student'
    PERSON_STAFF = 'staff'

    id = models.BigAutoField(primary_key=True)
    device = models.ForeignKey(FaceGateDevice, on_delete=models.CASCADE, related_name='punches')
    enrollment = models.ForeignKey(
        FaceGateEnrollment, null=True, blank=True, on_delete=models.SET_NULL, related_name='punches',
    )
    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='facegate_punches')
    person_type = models.CharField(max_length=10, default=PERSON_STUDENT)
    occurred_at = models.DateTimeField()
    # too_early / early / late / clockout / other - the window it fell in.
    window = models.CharField(max_length=12, blank=True, default='')
    # clock_in / clock_out / none
    action = models.CharField(max_length=10, blank=True, default='none')
    # recorded, or why not: too_early, too_soon, already_out, wallet_empty, rejected
    outcome = models.CharField(max_length=20, default='recorded')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Face Gate Punch'
        verbose_name_plural = 'Face Gate Punches'
        ordering = ['-occurred_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['device', 'user', 'occurred_at'], name='unique_facegate_punch'),
        ]
        indexes = [models.Index(fields=['device', '-occurred_at'], name='facegate_punch_dev_time_idx')]

    def __str__(self):
        return f'{self.user_id} {self.occurred_at:%Y-%m-%d %H:%M} {self.action}/{self.outcome}'


class FaceGatePartner(models.Model):
    """One outside, non-SchoolDom school-management platform that is allowed
    to read attendance from specific devices via facegate.partner_api.
    Created only by SchoolDom staff (see fleet_views.fleet_partners) - a
    school never creates one of these, it only connects to an existing one
    (see FaceGatePartnerConnection)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    contact_email = models.EmailField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Face Gate Partner'
        verbose_name_plural = 'Face Gate Partners'
        ordering = ['name']

    def __str__(self):
        return self.name


class FaceGatePartnerConnection(models.Model):
    """Grants one FaceGatePartner read access to one device's status and
    attendance (facegate.partner_api), and is what "cutting the connection"
    revokes. `auth_token` is this connection's only credential - same
    plain-token, blank-to-revoke pattern as device_fleet.Device.auth_token
    (see device_fleet/views.py's _device_from_token and its revoke path).

    `device` is a plain FK, not unique at the DB level: at most one active
    connection per device is enforced in facegate.services
    (connect_partner_to_device), the same way FaceGateDevice's own
    allocate_lowest_free_number already expects its caller to hold a row
    lock rather than leaning on a DB constraint."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    partner = models.ForeignKey(FaceGatePartner, on_delete=models.CASCADE, related_name='connections')
    device = models.ForeignKey(FaceGateDevice, on_delete=models.CASCADE, related_name='partner_connections')
    auth_token = models.CharField(max_length=64, blank=True, default='', db_index=True)
    is_active = models.BooleanField(default=True)
    connected_at = models.DateTimeField(auto_now_add=True)
    connected_by = models.ForeignKey(
        'users.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    disconnected_at = models.DateTimeField(null=True, blank=True)
    disconnected_by = models.ForeignKey(
        'users.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )

    class Meta:
        verbose_name = 'Face Gate Partner Connection'
        verbose_name_plural = 'Face Gate Partner Connections'
        ordering = ['-connected_at']
        indexes = [
            models.Index(fields=['device', 'is_active'], name='facegate_conn_dev_active_idx'),
        ]

    def __str__(self):
        return f'{self.partner.name} <-> {self.device.label or self.device.device_id} ({"active" if self.is_active else "disconnected"})'


class ClassGateWindow(models.Model):
    """Custom clock-in / late / clock-out times for one class, used instead of
    the school's gate settings for that class's students on face gates.
    RFID gates are unaffected. Same four boundaries as the school settings:
    clock-in opens (early_start), clock-in closes and late begins
    (early_end), clock-out opens (clockout_start), clock-out closes
    (clockout_end)."""

    id = models.BigAutoField(primary_key=True)
    tenant = models.ForeignKey('core.SchoolTenant', on_delete=models.CASCADE, related_name='facegate_class_windows')
    class_ref = models.ForeignKey('academic.Class', on_delete=models.CASCADE, related_name='facegate_windows')
    early_start = models.TimeField()
    early_end = models.TimeField()
    clockout_start = models.TimeField()
    clockout_end = models.TimeField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Class Gate Window'
        verbose_name_plural = 'Class Gate Windows'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'class_ref'], name='unique_facegate_window_per_class'),
        ]

    def __str__(self):
        return f'{self.class_ref_id} {self.early_start:%H:%M}-{self.early_end:%H:%M} / {self.clockout_start:%H:%M}-{self.clockout_end:%H:%M}'
