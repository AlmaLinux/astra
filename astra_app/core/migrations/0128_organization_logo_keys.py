from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import migrations

from core.models import organization_logo_upload_to


def rename_logos(apps, schema_editor) -> None:
    """Move each stored logo from its pk-derived key to the unguessable one.

    Safe to re-run: rows already on their key are skipped, the row is repointed only once the
    new object exists, and the old object is deleted last. A row whose object is missing is
    left as it is rather than failing the migration.
    """
    Organization = apps.get_model("core", "Organization")
    for organization in Organization.objects.exclude(logo="").exclude(logo__isnull=True).only("pk", "logo"):
        old_name = organization.logo.name
        new_name = organization_logo_upload_to(organization, old_name)
        if old_name == new_name:
            continue

        if default_storage.exists(old_name):
            with default_storage.open(old_name, "rb") as old_file:
                content = old_file.read()
            default_storage.delete(new_name)
            if default_storage.save(new_name, ContentFile(content)) != new_name:
                # The storage picked another name, so the row can't point at the key the app will use.
                continue
        elif not default_storage.exists(new_name):
            continue

        Organization.objects.filter(pk=organization.pk).update(logo=new_name)
        default_storage.delete(old_name)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0127_ratelimitcounter"),
    ]

    operations = [
        migrations.RunPython(rename_logos, migrations.RunPython.noop),
    ]
