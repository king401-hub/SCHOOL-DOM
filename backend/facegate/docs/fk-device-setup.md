# FK-protocol face gate: server setup

For terminals that report `fk_bin_data_lib: FKDataHS105` (first unit: dev_id
`02016C4DBD292FCC`, firmware `ALDS37_NHSTM1W16ENR v102`). Code:
`backend/facegate/fk_protocol.py`.

## How it flows

The device posts check-ins over plain HTTP to `<server-ip>:8001/`. nginx
listens on 8001 and forwards each request to Django at `/api/facegate/fk/`.
Django matches the device user ID to a student enrolled on that device, then
records the clock-in or clock-out and sends the parent SMS. This is the same
path an RFID gate tap takes.

## 1. nginx on port 8001

Two device quirks have to be handled here:

- **Underscore headers.** The device puts its routing in headers with
  underscores (`request_code`, `dev_id`, `trans_id`). By default nginx drops
  headers with underscores, and so does gunicorn. The block below turns them
  on in nginx and re-sends them under dash names. The originals are blanked
  so they don't reach gunicorn.
- **Duplicate `Content-Type`.** The device sends `Content-Type` twice. gunicorn
  rejects that with a 400 before Django runs, and logs it as
  `Invalid HTTP Header: 'CONTENT-TYPE'`. Setting the header in nginx sends
  exactly one copy. This was confirmed against the real unit on 2026-12-04.

Create `/etc/nginx/sites-available/schooldom-facegate`:

```nginx
# Per-address limits (these two lines sit outside `server`, in the http scope).
limit_req_zone $binary_remote_addr zone=fkgate:2m rate=30r/s;
limit_conn_zone $binary_remote_addr zone=fkconn:2m;

server {
    listen 8001;
    server_name _;
    underscores_in_headers on;
    client_max_body_size 2m;

    location / {
        limit_req zone=fkgate burst=60 nodelay;
        limit_req_status 429;
        limit_conn fkconn 20;
        proxy_pass http://unix:/run/schooldom.sock:/api/facegate/fk/;
        proxy_set_header Host schooldom.academy;
        proxy_set_header X-Forwarded-Host schooldom.academy;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Content-Type "application/octet-stream";
        proxy_set_header X-FK-Request-Code $http_request_code;
        proxy_set_header X-FK-Dev-Id $http_dev_id;
        proxy_set_header X-FK-Trans-Id $http_trans_id;
        proxy_set_header X-FK-Cmd-Return-Code $http_cmd_return_code;
        proxy_set_header X-FK-Blk-No $http_blk_no;
        proxy_set_header cmd_return_code "";
        proxy_set_header request_code "";
        proxy_set_header dev_id "";
        proxy_set_header trans_id "";
        proxy_set_header blk_no "";
        proxy_set_header blk_len "";
        proxy_read_timeout 60s;
    }
}
```

The two `X-FK-Cmd-Return-Code` / `X-FK-Blk-No` lines carry the device's
answer to a pushed command (OK or an error). Without them every result is
assumed OK. If the site already exists, add those lines and
`nginx -t && systemctl reload nginx`.

Link it into `sites-enabled`, then check and reload:
`ln -s ../sites-available/schooldom-facegate /etc/nginx/sites-enabled/ && nginx -t && systemctl reload nginx`.

**Access control.** Port 8001 is open to the internet; school internet
addresses change, so an IP allowlist kept dropping working terminals. Instead:

- A terminal must be registered by serial number or it gets 403 (it keeps its
  log and uploads it once registered).
- One address trying more than 5 different unregistered serials in 10 minutes
  is answered 429 - that is guessing, and a real unregistered terminal only
  ever sends its own serial.
- nginx limits each address to 30 requests a second.
- The Face Gates screen shows the address each terminal connects from and
  flags a change, so a copied serial or a moved terminal is visible.

The serial is still the only credential, so treat it like a password: anyone
who knows a registered serial could send check-ins for that school. If the
terminal's server settings offer a communication key/password, set one and
tell us so the server can require it. To remove an old allowlist rule:
`ufw delete allow from <ip> to any port 8001 proto tcp` (see `ufw status numbered`).

## 2. Register the device and enrol students

Easiest: the SchoolDom Superadmin Panel, **Face Gates** screen. Register the
terminal (serial number + school), pick a class and press **Push this class**.
Shell equivalent:

```
./venv/bin/python manage.py facegate schools
./venv/bin/python manage.py facegate register --school <schema_name> --device 02016C4DBD292FCC --label "Main gate"
./venv/bin/python manage.py facegate enroll --device 02016C4DBD292FCC --class "JSS 3"   # or --all, or --student ID ...
./venv/bin/python manage.py facegate push --device 02016C4DBD292FCC   # names enrolled before pushing existed
./venv/bin/python manage.py facegate list --device 02016C4DBD292FCC
```

Enrolling gives each student a device number and queues a `SET_USER_INFO`
command (ID + name). The terminal picks it up on its next poll, within a few
seconds, and the student becomes `on_device`.

## 3. Capture faces, palms and fingers on the device

On the terminal open User Management. Each pushed student is already in the
list under their device number, so pick them and capture a face, palm vein or
fingerprint - nothing to type. The terminal uploads `realtime_enroll_data`,
the student turns `synced`, and the panel shows what was captured.

Students already captured are never pushed again: a second `SET_USER_INFO` on
an existing user makes the firmware rebuild its user table. Names longer than
the terminal can show may be cut short on its screen.

## 3a. "Duplicate face" refusals and unknown IDs

A terminal refuses to capture a face that matches one it already holds under
another ID. Deleting a person in SchoolDom only deletes the ID SchoolDom knows
(the terminal answers `ERROR_NO_ID` when the ID was already gone), so a copy
under an ID SchoolDom has never heard of keeps blocking the capture - for
example someone removed by hand on the terminal, or enrolled there earlier.

In the panel, *Terminal users* -> **Check terminal users** asks the terminal
for the IDs it holds (`GET_USER_ID_LIST`, answered within a few seconds) and
lists any that SchoolDom does not know. **Delete ticked IDs from the terminal**
removes them, and the terminal then accepts the capture. IDs held by someone
enrolled in SchoolDom are never deleted from here; use *Remove selected* for
them. From the shell:

```
./venv/bin/python manage.py facegate scan --device <serial>
./venv/bin/python manage.py facegate users --device <serial>
./venv/bin/python manage.py facegate deleteid --device <serial> --id 7 13
```

The terminal lists only people with a captured face, palm or finger, which is
the set that can cause a duplicate. If it has none it may not answer at all.

## 3b. Photos

Profile pictures cannot be pushed to this firmware: it answers a
`SET_USER_INFO` that carries a photo with `ERROR_INVALID_PARAMTER`
(confirmed on the live unit, 2026-12-06). Faces, palms and fingers are
captured on the terminal. Copying a captured face from one terminal to another
would need `GET_ENROLL_DATA` / `SET_ENROLL_DATA`, which is not built.

## 3c. How check-in time and attendance work

1. The terminal stamps each tap with its own clock (`io_time`, local wall
   time). That is why a wrong terminal clock gives wrong attendance - the
   server now corrects it automatically (SET_TIME) when it drifts more than 10
   minutes.
2. The server reads that time as the school's local time (the school's
   timezone setting).
3. The school's **Gate Settings** (the same windows the RFID gates use)
   classify the tap by time of day: before *clock-in opens* = ignored
   (too early); inside the clock-in window = on time; after it closes and
   before *clock-out opens* = late; inside the clock-out window = clock-out;
   anything after clock-out closes = an ordinary tap, handled by the same clock in/out toggle. Defaults are
   7:30-8:30 in, 13:00-16:00 out until the school changes them.
4. The tap becomes a clock-in or clock-out on the student's attendance record
   for that date, and the parent gets the same SMS as an RFID tap (free for
   premium SchoolGate schools, otherwise from the school's SMS wallet; with an
   empty wallet the tap is not recorded).
5. The terminal resends anything not acknowledged, so a resend of the same
   time for the same person is recorded once.

**School and class times.** In the panel, Face Gates -> select a terminal ->
*Gate times*, *Whole school times* sets the school's clock-in / late /
clock-out times (the school's gate settings, shared with the RFID gates, so a
change applies there too). Below it, a class can have its own clock-in opens / late from / clock-out opens /
clock-out closes. Its students are classified on those times on face gates;
other classes and staff keep the school times. RFID gates always use the school
times. "Use school times" removes a class's custom times.

**Staff and admins.** Teachers, admins, principals, accountants and staff are
enrolled from the *Staff & admins* tab (by person, or a whole role) and get a
device number like students. Their taps use the school's windows: the first tap
of the day is a clock-in (late if after the clock-in window), a later one a
clock-out. Teachers and admins are written to the same attendance record the
RFID gates use (`TeacherAttendance`); staff with an HR profile go to HR staff
attendance. Staff get no SMS. A second tap within 3 hours of clocking in is
ignored unless the clock-out window has opened.

**Recent taps.** Every tap, including ignored ones (too early, too soon,
already clocked out, SMS wallet empty), is kept in the punch log and shown
under *Recent taps* in the panel, and in the Django admin as Face Gate Punches.

**Terminal clock.** The panel shows the school's current time next to the
terminal's own clock, and *Set time from school* sets the terminal to the
school's time zone time. The terminal's clock is checked on every poll and
corrected automatically if it drifts more than 10 minutes.

## 4. Set the device clock

Set the terminal's date, time and time zone (WAT / UTC+1). Check-ins are
stamped with the device's own clock. If the clock is more than 10 minutes off,
the server logs a warning on every poll. To check for it:
`journalctl -u schooldom | grep "clock is off"`.

## Behaviour notes

- **Unregistered device:** gets 403. The device keeps its log and re-uploads
  it after registration.
- **Unknown device user ID:** acknowledged and dropped, so one stray user
  cannot block the queue.
- **Resent check-ins:** the same time for the same person is recorded once.
- **Staff check-ins:** not counted yet. Students only, the same as the AT3003F
  path.
- **Commands:** `SET_USER_INFO`, `DELETE_USER` and `SET_TIME` are queued in
  `FaceGateCommand` (Django admin shows them) and handed over in reply to the
  terminal's poll. A drifting clock is corrected automatically (at most once an
  hour). A push the terminal never confirms within 2 minutes is marked failed;
  press **Resend names** (or `facegate push`) to retry. Command formats follow
  community notes for FK firmware and have not all been run on this unit yet -
  check the first push in the panel's roster.
- **Not built yet:** door open from the panel; requiring a communication key.
