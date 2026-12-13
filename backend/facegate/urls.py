from django.urls import path

from . import fk_protocol, fleet_views, partner_api, views

urlpatterns = [
    # Device-facing - one URL, commands multiplexed by the JSON body's
    # `cmd`/`ret` field (the "cloud solution" protocol's actual wire shape -
    # see views.device_api).
    path('device_api/', views.device_api, name='facegate-device-api'),
    # FK-protocol terminals (realtime_glog / receive_cmd, binary-framed
    # JSON) - reached through nginx on the device port, see fk_protocol.py.
    path('fk/', fk_protocol.fk_device_api, name='facegate-fk-device-api'),

    # Outside-platform partner API (another company's backend, bearer-token
    # authenticated - see partner_api.py's module docstring). Read-only.
    path('partner/device/', partner_api.partner_device_status, name='facegate-partner-device'),
    path('partner/attendance/', partner_api.partner_attendance, name='facegate-partner-attendance'),

    # Admin-facing (SchoolDom's own convention, authenticated).
    path('admin/devices', views.admin_list_devices, name='facegate-admin-list-devices'),
    path('admin/devices/register', views.admin_register_device, name='facegate-admin-register-device'),
    path('admin/devices/<uuid:device_pk>/enrollments', views.admin_list_enrollments, name='facegate-admin-list-enrollments'),
    path('admin/devices/<uuid:device_pk>/enroll', views.admin_bulk_enroll, name='facegate-admin-bulk-enroll'),
    path('admin/devices/<uuid:device_pk>/unenroll', views.admin_bulk_unenroll, name='facegate-admin-bulk-unenroll'),
    path('admin/devices/<uuid:device_pk>/opendoor', views.admin_queue_opendoor, name='facegate-admin-opendoor'),
    path('admin/devices/<uuid:device_pk>/restart', views.admin_queue_restart, name='facegate-admin-restart'),
    path('admin/partners', views.admin_list_partners, name='facegate-admin-list-partners'),
    path('admin/devices/<uuid:device_pk>/partner-connection', views.admin_partner_connection, name='facegate-admin-partner-connection'),
    path('admin/devices/<uuid:device_pk>/partner-connect', views.admin_partner_connect, name='facegate-admin-partner-connect'),
    path('admin/devices/<uuid:device_pk>/partner-disconnect', views.admin_partner_disconnect, name='facegate-admin-partner-disconnect'),

    # Superadmin fleet (SchoolDom Superadmin Panel -> Face Gates).
    path('fleet/devices/', fleet_views.fleet_devices, name='facegate-fleet-devices'),
    path('fleet/devices/register/', fleet_views.fleet_register, name='facegate-fleet-register'),
    path('fleet/devices/<uuid:device_pk>/', fleet_views.fleet_device_detail, name='facegate-fleet-detail'),
    path('fleet/devices/<uuid:device_pk>/update/', fleet_views.fleet_update, name='facegate-fleet-update'),
    path('fleet/devices/<uuid:device_pk>/sync-time/', fleet_views.fleet_sync_time, name='facegate-fleet-sync-time'),
    path('fleet/devices/<uuid:device_pk>/delete/', fleet_views.fleet_delete, name='facegate-fleet-delete'),
    path('fleet/devices/<uuid:device_pk>/roster/', fleet_views.fleet_roster, name='facegate-fleet-roster'),
    path('fleet/devices/<uuid:device_pk>/enroll/', fleet_views.fleet_enroll, name='facegate-fleet-enroll'),
    path('fleet/devices/<uuid:device_pk>/unenroll/', fleet_views.fleet_unenroll, name='facegate-fleet-unenroll'),
    path('fleet/devices/<uuid:device_pk>/push-pending/', fleet_views.fleet_push_pending, name='facegate-fleet-push-pending'),
    path('fleet/devices/<uuid:device_pk>/cancel-pending/', fleet_views.fleet_cancel_pending, name='facegate-fleet-cancel-pending'),
    path('fleet/devices/<uuid:device_pk>/scan-users/', fleet_views.fleet_scan_users, name='facegate-fleet-scan-users'),
    path('fleet/devices/<uuid:device_pk>/terminal-users/', fleet_views.fleet_terminal_users, name='facegate-fleet-terminal-users'),
    path('fleet/devices/<uuid:device_pk>/delete-ids/', fleet_views.fleet_delete_ids, name='facegate-fleet-delete-ids'),
    path('fleet/devices/<uuid:device_pk>/punches/', fleet_views.fleet_punches, name='facegate-fleet-punches'),
    path('fleet/partners/', fleet_views.fleet_partners, name='facegate-fleet-partners'),
    path('fleet/partners/create/', fleet_views.fleet_partner_create, name='facegate-fleet-partner-create'),
    path('fleet/devices/<uuid:device_pk>/partner-connect/', fleet_views.fleet_partner_connect, name='facegate-fleet-partner-connect'),
    path('fleet/devices/<uuid:device_pk>/partner-disconnect/', fleet_views.fleet_partner_disconnect, name='facegate-fleet-partner-disconnect'),
    path('fleet/schools/<int:school_id>/gate-times/', fleet_views.fleet_gate_times, name='facegate-fleet-gate-times'),
    path('fleet/schools/<int:school_id>/gate-times/set/', fleet_views.fleet_gate_times_set, name='facegate-fleet-gate-times-set'),
    path('fleet/schools/<int:school_id>/gate-times/school/', fleet_views.fleet_gate_times_school, name='facegate-fleet-gate-times-school'),
]
