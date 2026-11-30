from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("integrations", "0010_shared_email_policy")]
    operations = [
        migrations.AddField(model_name="integrationcustomer", name="deleted_at",
                            field=models.DateTimeField(blank=True, db_index=True, null=True)),
    ]
