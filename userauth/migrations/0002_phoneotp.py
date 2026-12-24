from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("userauth", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="PhoneOTP",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("phone", models.CharField(max_length=10)),
                ("purpose", models.CharField(choices=[("signup", "Signup"), ("password_reset", "Password reset")], max_length=20)),
                ("otp", models.CharField(max_length=6)),
                ("created_at", models.DateTimeField(auto_now=True)),
                ("verified_at", models.DateTimeField(blank=True, null=True)),
            ],
        ),
        migrations.AddConstraint(
            model_name="phoneotp",
            constraint=models.UniqueConstraint(fields=("phone", "purpose"), name="unique_phone_otp_purpose"),
        ),
    ]
