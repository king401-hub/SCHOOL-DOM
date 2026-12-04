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
server {
    listen 8001;
    server_name _;
    underscores_in_headers on;
    client_max_body_size 2m;

    location / {
        proxy_pass http://unix:/run/schooldom.sock:/api/facegate/fk/;
        proxy_set_header Host schooldom.academy;
        proxy_set_header X-Forwarded-Host schooldom.academy;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Content-Type "application/octet-stream";
        proxy_set_header X-FK-Request-Code $http_request_code;
        proxy_set_header X-FK-Dev-Id $http_dev_id;
        proxy_set_header X-FK-Trans-Id $http_trans_id;
        proxy_set_header request_code "";
        proxy_set_header dev_id "";
        proxy_set_header trans_id "";
        proxy_set_header blk_no "";
        proxy_set_header blk_len "";
        proxy_read_timeout 60s;
    }
}
```

Link it into `sites-enabled`, then check and reload:
`ln -s ../sites-available/schooldom-facegate /etc/nginx/sites-enabled/ && nginx -t && systemctl reload nginx`.

Keep the firewall rule that lets only the school's public IP reach port 8001
(`ufw allow from <school-ip> to any port 8001 proto tcp`). The device ID is
the only credential this protocol sends.

## 2. Register the device and allocate device numbers

```
./venv/bin/python manage.py facegate schools
./venv/bin/python manage.py facegate register --school <schema_name> --device 02016C4DBD292FCC --label "Main gate"
./venv/bin/python manage.py facegate enroll --device 02016C4DBD292FCC --class "JSS 1"   # or --all, or --student ID ...
./venv/bin/python manage.py facegate list --device 02016C4DBD292FCC
```

The `enroll` command does not push faces to the device. It gives each student
a device number.

## 3. Enrol faces on the device

On the terminal, add a user whose user ID is the student's device number from
`facegate list`, and capture the face. The device then uploads
`realtime_enroll_data`, and the student's status in `facegate list` changes
from `pending_add` to `synced`.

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
- **Not built yet:** server-to-device commands (set time, push users, open
  door). Polls are answered `ERROR_NO_CMD` until the command format has been
  captured from the hardware.
