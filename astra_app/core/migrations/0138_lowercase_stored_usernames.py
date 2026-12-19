from django.db import migrations
from django.db.models.functions import Lower, Trim

# Every column the next migration constrains to lowercase.
_USERNAME_COLUMNS = (
    ("AccountDeletionRequest", "username"),
    ("AccountInvitation", "invited_by_username"),
    ("AccountInvitation", "dismissed_by_username"),
    ("AccountInvitation", "accepted_username"),
    ("AccountInvitationSend", "sent_by_username"),
    ("Candidate", "freeipa_username"),
    ("Candidate", "nominated_by"),
    ("ElectionRoll", "freeipa_username"),
    ("FreeIPAPermissionGrant", "principal_name"),
    ("Membership", "target_username"),
    ("MembershipLog", "actor_username"),
    ("MembershipLog", "target_username"),
    ("MembershipLog", "old_representative"),
    ("MembershipLog", "new_representative"),
    ("MembershipRequest", "requested_username"),
    ("MembershipRequest", "decided_by_username"),
    ("Note", "username"),
    ("Organization", "representative"),
    ("VotingCredential", "freeipa_username"),
)


def lowercase_usernames(apps, schema_editor) -> None:
    """Fix up rows stored before names were canonicalised, so the CHECK constraints can be added.

    Two rows that differ only by case collide on their unique constraints once lowercased; the
    migration then fails with that integrity error rather than picking a winner, and the
    duplicates must be merged by hand.
    """
    for model_name, column in _USERNAME_COLUMNS:
        model = apps.get_model("core", model_name)
        model.objects.update(**{column: Lower(Trim(column))})


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0137_membershiplog_expired_action'),
    ]

    operations = [
        migrations.RunPython(lowercase_usernames, migrations.RunPython.noop),
    ]
