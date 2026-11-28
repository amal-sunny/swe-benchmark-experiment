import django
from django.conf import settings
if not settings.configured:
    settings.configure(
        DATABASES={
            "default": {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": ":memory:",
            }
        },
        INSTALLED_APPS=["django.contrib.contenttypes"]
    )
django.setup()

from django.db import connection, models
from django.db.models.expressions import RawSQL

class Item(models.Model):
    status = models.CharField(max_length=20)
    class Meta:
        app_label = "test_app"

with connection.schema_editor() as schema_editor:
    schema_editor.create_model(Item)

qs = Item.objects.distinct().order_by(
    RawSQL("\n        case when status = \x27a\x27\n             then 2 else 1 end", []).desc()
)

compiler = qs.query.get_compiler(connection=connection)
compiler.pre_sql_setup()
order_by = compiler.get_order_by()
extra_select = compiler.get_extra_select(order_by, compiler.select)
observed = extra_select[0][1][0]
assert not observed.strip().startswith("then"), "PILOT_ASSERTION_V1"
