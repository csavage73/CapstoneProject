from django.urls import path
from . import views
from billing.views import billing_history, payment_method, upgrade_pro, stripe_webhook, cancel_pro

urlpatterns = [
    path('', views.home, name='home'),
    path('signup/', views.signup_view, name='signup'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('account/delete/', views.delete_account, name='delete_account'),
    path('account/profile/', views.edit_profile, name='edit_profile'),
    path('billing/history/', billing_history, name='billing_history'),
    path('billing/payment-method/', payment_method, name='payment_method'),
    path('billing/upgrade/', upgrade_pro, name='upgrade_pro'),
    path('billing/cancel/', cancel_pro, name='cancel_pro'),
    path('billing/webhook/', stripe_webhook, name='stripe_webhook'),
]
