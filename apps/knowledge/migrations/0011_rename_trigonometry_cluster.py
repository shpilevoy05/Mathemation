"""Rename the trigonometry cluster for the 2027 task numbering."""

from django.db import migrations


OLD_TITLE = "Тригонометрия (задание 13)"
NEW_TITLE = "Тригонометрия (задание 14)"


def _rename(apps, schema_editor, *, source: str, target: str) -> None:
    TopicCluster = apps.get_model("knowledge", "TopicCluster")
    clusters = TopicCluster.objects.using(schema_editor.connection.alias)
    if clusters.filter(title=target).exists():
        return
    cluster = clusters.filter(title=source).first()
    if cluster is not None:
        clusters.filter(pk=cluster.pk).update(title=target)


def forward(apps, schema_editor):
    _rename(apps, schema_editor, source=OLD_TITLE, target=NEW_TITLE)


def backward(apps, schema_editor):
    _rename(apps, schema_editor, source=NEW_TITLE, target=OLD_TITLE)


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0010_repair_ege_tasks_2027"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
