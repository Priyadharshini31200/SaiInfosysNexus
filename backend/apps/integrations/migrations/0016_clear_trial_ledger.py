from django.db import migrations


def clear(apps, schema_editor):
    # Admin delete now resets the trial; drop windows recorded by earlier deletes so re-registered serials get a fresh trial.
    apps.get_model("integrations", "IntegrationTrialLedger").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("integrations", "0015_trial_ledger_usage_delete")]
    operations = [migrations.RunPython(clear, migrations.RunPython.noop)]
