from django.apps import AppConfig
from django.db.models.signals import post_migrate


def name_permissions(**kwargs):
    """After every database update: the permissions the app uses carry the app's own wording ("Can take new orders"),
    so the Django admin's permission list reads exactly like the owner's list in the app."""
    from django.contrib.auth.models import Permission

    from core.permissions import PERMISSIONS
    wording = {perm: label for perm, _, _, label, _, _ in PERMISSIONS}
    for row in Permission.objects.select_related('content_type').filter(content_type__app_label__in={p.split('.')[0] for p in wording}):
        label = wording.get(f'{row.content_type.app_label}.{row.codename}')
        if label and row.name != label:
            row.name = label
            row.save(update_fields=['name'])


class CoreConfig(AppConfig):
    name = 'core'
    verbose_name = 'Core (numbering, audit log)'

    def ready(self):
        post_migrate.connect(name_permissions, dispatch_uid='core.name_permissions')
