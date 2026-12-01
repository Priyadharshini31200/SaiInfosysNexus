from django.db import migrations, models
import django.db.models.deletion


def gstr001(apps, schema_editor):
    apps.get_model("integrations", "IntegrationProject").objects.filter(code="GSTR001").update(usage_protects_delete=False)


class Migration(migrations.Migration):
    dependencies = [("integrations", "0014_tss_verification_required")]
    operations = [
        migrations.AddField("integrationproject", "usage_protects_delete", models.BooleanField(default=True)),
        migrations.CreateModel("IntegrationTrialLedger", [
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("serial", models.CharField(db_index=True, max_length=20)),
            ("started_at", models.DateTimeField()),
            ("expires_at", models.DateTimeField()),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("project", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="trial_ledger", to="integrations.integrationproject")),
        ], options={"constraints": [models.UniqueConstraint(fields=("project", "serial"), name="uniq_int_trial_ledger")]}),
        migrations.RunPython(gstr001, migrations.RunPython.noop),
    ]
