from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("integrations", "0012_customer_business_history")]
    operations = [
        migrations.AddField(model_name="integrationtallyinfo", name="gstin", field=models.CharField(blank=True, default="", max_length=15)),
        migrations.AddField(model_name="integrationtallyinfo", name="company_name", field=models.CharField(blank=True, default="", max_length=150)),
    ]
