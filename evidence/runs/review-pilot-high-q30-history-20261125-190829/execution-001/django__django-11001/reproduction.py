import sys
sys.path.insert(0, '')
sys.path.insert(0, 'tests')
import django
from django.conf import settings
if not settings.configured:
    settings.configure(
        DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}},
        INSTALLED_APPS=['django.contrib.contenttypes', 'django.contrib.auth', 'tests.expressions'],
        SECRET_KEY='[REDACTED:EXPORT]',
    )
django.setup()
from django.db import connection
from tests.expressions.models import Number
from django.db.models.expressions import RawSQL
with connection.schema_editor() as schema_editor:
    schema_editor.create_model(Number)
Number.objects.create(integer=10)
qs = Number.objects.distinct().order_by(RawSQL('\ncase when integer > 5\n then 2 else 1 end', []).desc())
sql, params = qs.query.sql_with_params()
assert 'then 2 else 1 end)' not in sql, "PILOT_ASSERTION_V1"
