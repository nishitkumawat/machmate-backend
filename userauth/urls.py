from django.urls import path
from . import views

urlpatterns = [
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("me/", views.me_view, name="me"),  # 👈
    
    path('profile/', views.get_user_profile, name='get_profile'),
    path('profile/update/', views.update_user_profile, name='update_profile'),
    path('profile/change-password/', views.change_password, name='change_password'),
    path('account-deletion/send-otp/', views.send_account_deletion_otp, name='send_account_deletion_otp'),
    path('account-deletion/', views.delete_account, name='delete_account'),

    path('send-email-otp/', views.send_email_otp, name='send_email_otp'),
    path('verify-email-otp/', views.verify_email_otp, name='verify_email_otp'),
    path('send-phone-otp/', views.send_phone_otp, name='send_phone_otp'),
    path('verify-phone-otp/', views.verify_phone_otp, name='verify_phone_otp'),
    path("reset-password/", views.reset_password, name="reset_password"),
    
    path("forgot-send-phone-otp/", views.forgot_send_phone_otp),
    path("forgot-verify-phone-otp/", views.forgot_verify_phone_otp),

]
