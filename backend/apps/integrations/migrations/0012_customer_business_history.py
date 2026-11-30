from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("integrations", "0011_customer_soft_delete")]
    operations = [
        migrations.AddField(model_name="integrationcustomer", name="has_business_history", field=models.BooleanField(default=False)),
    ]
