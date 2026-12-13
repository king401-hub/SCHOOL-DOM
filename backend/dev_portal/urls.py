from django.urls import path

from . import partner_api, views

urlpatterns = [
    # The developer's own dashboard (DeveloperSessionAuthentication).
    path('signup/', views.dev_signup, name='dev-portal-signup'),
    path('signin/', views.dev_signin, name='dev-portal-signin'),
    path('password-reset/request/', views.dev_password_reset_request, name='dev-portal-password-reset-request'),
    path('password-reset/confirm/', views.dev_password_reset_confirm, name='dev-portal-password-reset-confirm'),
    path('api-keys/', views.dev_api_keys, name='dev-portal-api-keys'),
    path('api-keys/<uuid:key_id>/revoke/', views.dev_api_key_revoke, name='dev-portal-api-key-revoke'),
    path('sms-wallet/', views.dev_sms_wallet_balance, name='dev-portal-sms-wallet-balance'),
    path('sms-wallet/purchase/', views.dev_sms_wallet_purchase, name='dev-portal-sms-wallet-purchase'),
    path('sms-wallet/verify/<str:reference>/', views.dev_sms_wallet_verify, name='dev-portal-sms-wallet-verify'),

    # The outside platform's own backend (DeveloperApiKeyAuthentication).
    path('partner/device/<str:device_id>/', partner_api.partner_device_status, name='dev-portal-partner-device'),
    path('partner/devices/register/', partner_api.partner_register_device, name='dev-portal-partner-register-device'),
    path('partner/attendance/', partner_api.partner_attendance, name='dev-portal-partner-attendance'),
    path('partner/people/', partner_api.partner_push_person, name='dev-portal-partner-push-person'),
    path('partner/people/remove/', partner_api.partner_remove_person, name='dev-portal-partner-remove-person'),
]
