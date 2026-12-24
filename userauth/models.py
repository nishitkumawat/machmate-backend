from django.db import models

class Users(models.Model):
    user_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=255)
    phone = models.CharField(max_length=20)
    password = models.CharField(max_length=255)
    role = models.CharField(max_length=50)
    created_at = models.DateTimeField()
    plan = models.CharField(max_length=50, null=True, blank=True)
    subscription_start_date = models.DateField(null=True, blank=True)
    subscription_end_date = models.DateField(null=True, blank=True)
    remaining_credits = models.IntegerField(null=True, blank=True)
    razorpay_subscription_id = models.CharField(max_length=255, null=True, blank=True)
    razorpay_customer_id = models.CharField(max_length=255, null=True, blank=True)
    referral_code = models.CharField(max_length=50, null=True, blank=True)
    referred_by = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        managed = False      # VERY IMPORTANT
        db_table = 'users'   # EXACT table name

    def __str__(self):
        return self.name

class EmailOTP(models.Model):
    email = models.EmailField(unique=True)
    otp = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now=True)


class PhoneOTP(models.Model):
    PURPOSE_SIGNUP = "signup"
    PURPOSE_PASSWORD_RESET = "password_reset"
    PURPOSE_ACCOUNT_DELETION = "account_deletion"
    PURPOSE_CHOICES = [
        (PURPOSE_SIGNUP, "Signup"),
        (PURPOSE_PASSWORD_RESET, "Password reset"),
        (PURPOSE_ACCOUNT_DELETION, "Account deletion"),
    ]

    phone = models.CharField(max_length=10)
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    otp = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("phone", "purpose"), name="unique_phone_otp_purpose")
        ]
