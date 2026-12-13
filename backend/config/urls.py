"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static as static_urlpatterns
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.templatetags.static import static
from django.urls import include, path
from django.views.generic import RedirectView
from django.views.generic import TemplateView
from django.views.decorators.csrf import csrf_exempt
from apps.auth.views import LoginView, LogoutView, RegisterView, school_superadmin_dashboard
from config.control_panel import control_panel
from finance.views import receipt_page_short, receipt_pdf_short
from apps.app.views import AppDownloadView, admin_app_download_version, download_admin_app, download_android_apk, download_student_cbt_app, download_student_cbt_win7_app, download_student_cbt_win7_student_app, redirect_student_cbt, student_cbt_app_version, student_cbt_win7_app_version, student_cbt_win7_student_app_version
from rest_framework_simplejwt.views import TokenObtainPairView
from users.token_views import FriendlyTokenRefreshView
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView


urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url=static('img/schooldom-favicon.jpeg'), permanent=True)),
    # Auto-generated OpenAPI schema (drf_spectacular) - the raw spec, plus
    # two browsable UIs built from it. See SPECTACULAR_SETTINGS in
    # config/settings.py for what's configured.
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),
    # The .pdf route must come first: <str:short_code> would otherwise swallow "abc.pdf".
    path('r/<str:short_code>.pdf', receipt_pdf_short, name='receipt_pdf_short'),
    path('r/<str:short_code>', receipt_page_short, name='receipt_page_short'),
    path('admin/', admin.site.urls),
    path('control-panel/', control_panel.urls),
    path('api/auth/', include('users.urls')),
    path('api/finance/', include('finance.urls')),
    path('api/collections/', include('fee_collections.urls')),
    path('api/hr/', include('hr.urls')),
    path('api/request-queue/', include('request_queue.urls')),
    path('api/inventory/', include('inventory.urls')),
    path('api/alumni/', include('alumni.urls')),
    path('api/attendance/', include('attendance.urls')),
    path('api/rfid/', include('rfid_attendance.urls')),
    path('api/attendance-analytics/', include('attendance_analytics.urls')),
    path('api/facegate/', include('facegate.urls')),
    path('api/dev-portal/', include('dev_portal.urls')),
    path('api/device-fleet/', include('device_fleet.urls')),
    path('api/app/license/', include('licensing.urls')),
    path('api/app/', include('users.app_urls')),
    path('api/quizzes/', include('quizzes.urls')),
    path('api/exams/', include('exams.urls')),
    path('api/ai/', include('ai_chat.urls')),
    path('api/secretary/', include('ai_secretary.urls')),
    path('api/mail-inbox/', include('mail_inbox.urls')),
    path('login/', csrf_exempt(LoginView.as_view()), name='login'),
    path('api/login/', LoginView.as_view(), name='api_login'),
    path('api/token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', FriendlyTokenRefreshView.as_view(), name='token_refresh'),
    path('register/', RegisterView.as_view(), name='register'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('school-superadmin/', school_superadmin_dashboard, name='school_superadmin_dashboard'),
    path(
        'password-reset/',
        auth_views.PasswordResetView.as_view(
            template_name='registration/password_reset_form.html',
            email_template_name='registration/password_reset_email.html',
            subject_template_name='registration/password_reset_subject.txt',
            success_url='/password-reset/done/',
        ),
        name='password_reset',
    ),
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(template_name='registration/password_reset_done.html'),
        name='password_reset_done',
    ),
    path(
        'reset/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='registration/password_reset_confirm.html',
            success_url='/reset/done/',
        ),
        name='password_reset_confirm',
    ),
    path(
        'reset/done/',
        auth_views.PasswordResetCompleteView.as_view(template_name='registration/password_reset_complete.html'),
        name='password_reset_complete',
    ),
    path('school/settings/', TemplateView.as_view(template_name='school/settings.html'), name='school_settings'),
    path('app/download/', AppDownloadView.as_view(), name='app_download'),
    path('app/download/admin/', download_admin_app, name='admin_app_download'),
    path('app/download/admin/version/', admin_app_download_version, name='admin_app_download_version'),
    path('app/download/apk/', download_android_apk, name='app_apk_download'),
    path('app/download/student-cbt/', download_student_cbt_app, name='student_cbt_app_download'),
    path('app/download/student-cbt/version/', student_cbt_app_version, name='student_cbt_app_version'),
    path('app/download/student-cbt/win7/', download_student_cbt_win7_app, name='student_cbt_win7_app_download'),
    path('app/download/student-cbt/win7/version/', student_cbt_win7_app_version, name='student_cbt_win7_app_version'),
    path('app/download/student-cbt/win7/student/', download_student_cbt_win7_student_app, name='student_cbt_win7_student_app_download'),
    path('app/download/student-cbt/win7/student/version/', student_cbt_win7_student_app_version, name='student_cbt_win7_student_app_version'),
    path('student-cbt/', redirect_student_cbt, name='student_cbt_redirect'),
    path("super-admin/", include("superadmin_dashboard.urls")),
]

# Serve uploaded media files in development.
if settings.DEBUG:
    urlpatterns += static_urlpatterns(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
