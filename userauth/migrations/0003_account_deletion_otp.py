from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("userauth", "0002_phoneotp"),
    ]

    operations = [
        migrations.AlterField(
            model_name="phoneotp",
            name="purpose",
            field=models.CharField(
                choices=[
                    ("signup", "Signup"),
                    ("password_reset", "Password reset"),
                    ("account_deletion", "Account deletion"),
                ],
                max_length=20,
            ),
        ),
    ]
