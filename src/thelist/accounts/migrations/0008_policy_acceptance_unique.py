"""One policy acceptance per user and version. Earlier duplicates (a double submit) keep
the first row, which holds the earliest accepted_at."""

from django.db import migrations, models

DROP_DUPLICATES = """
DELETE FROM accounts_policyacceptance a
 USING accounts_policyacceptance b
 WHERE a.user_id = b.user_id AND a.version = b.version AND a.id > b.id
"""


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_trim_social_extra_data"),
    ]

    operations = [
        migrations.RunSQL(DROP_DUPLICATES, migrations.RunSQL.noop),
        migrations.RemoveIndex(
            model_name="policyacceptance",
            name="accounts_po_user_id_64b88c_idx",
        ),
        migrations.AddConstraint(
            model_name="policyacceptance",
            constraint=models.UniqueConstraint(
                fields=("user", "version"), name="policyacceptance_unique_user_version"
            ),
        ),
    ]
