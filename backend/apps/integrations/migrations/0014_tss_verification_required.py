from django.db import migrations, models


def gstr001_no_tss(apps, schema_editor):
    apps.get_model("integrations", "IntegrationProject").objects.filter(code="GSTR001").update(tss_verification_required=False)


class Migration(migrations.Migration):
    dependencies = [("integrations", "0013_tallyinfo_gstin_company")]
    operations = [
        migrations.AddField("integrationproject", "tss_verification_required", models.BooleanField(default=True)),
        migrations.AlterField("integrationtallyinfo", "tss_active", models.BooleanField(blank=True, default=None, null=True)),
        migrations.RunPython(gstr001_no_tss, migrations.RunPython.noop),
    ]
