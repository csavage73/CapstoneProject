from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy
from . import views
from billing.views import billing_history, payment_method, upgrade_pro, stripe_webhook, cancel_pro

urlpatterns = [
    path('', views.home, name='home'),
    path('signup/', views.signup_view, name='signup'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('account/delete/', views.delete_account, name='delete_account'),
    path('account/profile/', views.edit_profile, name='edit_profile'),
    # Password reset: Django's built-in views, just pointed at our own templates.
    path('password-reset/', auth_views.PasswordResetView.as_view(
        template_name='core/password_reset_form.html',
        email_template_name='core/password_reset_email.html',
        subject_template_name='core/password_reset_subject.txt',
        success_url=reverse_lazy('password_reset_done'),
    ), name='password_reset'),
    path('password-reset/done/', auth_views.PasswordResetDoneView.as_view(
        template_name='core/password_reset_done.html',
    ), name='password_reset_done'),
    path('password-reset/confirm/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='core/password_reset_confirm.html',
        success_url=reverse_lazy('password_reset_complete'),
    ), name='password_reset_confirm'),
    path('password-reset/complete/', auth_views.PasswordResetCompleteView.as_view(
        template_name='core/password_reset_complete.html',
    ), name='password_reset_complete'),
    path('billing/history/', billing_history, name='billing_history'),
    path('billing/payment-method/', payment_method, name='payment_method'),
    path('billing/upgrade/', upgrade_pro, name='upgrade_pro'),
    path('billing/cancel/', cancel_pro, name='cancel_pro'),
    path('billing/webhook/', stripe_webhook, name='stripe_webhook'),
]
