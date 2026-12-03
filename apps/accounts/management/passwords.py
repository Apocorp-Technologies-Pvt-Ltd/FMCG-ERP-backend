# apps/accounts/management/passwords.py — the password step shared by the login commands: asked twice, hidden while
# typed (so it never lands in the terminal's history), and checked by the same rules as the app.
import getpass
import os
import sys

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def need_up_to_date_database():
    """A clear message instead of a database error when `manage.py migrate` has not been run after an update."""
    executor = MigrationExecutor(connection)
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise CommandError('The database is not up to date yet. Run this first:  python manage.py migrate')


def ask_password(env_name, user=None):
    """The password from the variable `env_name` (for one-off server tasks), else typed twice in the terminal."""
    password = os.environ.get(env_name)
    if not password:
        if not sys.stdin.isatty():
            raise CommandError(f'Run this in a terminal (it asks for the password), or set {env_name}.')
        password = getpass.getpass('Password (hidden while you type): ')
        if not password:
            raise CommandError('No password typed. Nothing was changed.')
        if getpass.getpass('Password again: ') != password:
            raise CommandError('The two passwords are different. Nothing was changed.')
    try:
        validate_password(password, user)
    except ValidationError as exc:
        raise CommandError('Password not accepted: ' + ' '.join(exc.messages)) from exc
    return password
