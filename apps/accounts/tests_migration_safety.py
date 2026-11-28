import ast
import inspect
import textwrap

from django.db import connection, migrations
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase


# Every entry needs a one-line explanation of the data that cannot be restored.
DATA_IRREVERSIBLE_MIGRATIONS = {
    "accounts.0004_seed_backoffice_groups": "The previous group permission sets were not recorded.",
    "accounts.0006_remove_studentprofile_forecast_calibration_and_more": "The removed forecast_calibration column data is lost.",
    "accounts.0010_seed_smm_group": "The previous SMM permission set was not recorded.",
    "economy.0004_remove_rocket_avatar": "Deleted Rocket inventory cannot be reconstructed without the retired asset.",
    "gamification.0006_grant_streak_flame": "Granted inventory rows cannot be distinguished from later legitimate grants.",
    "gamification.0007_clear_flame_frame_description": "The prior description is not restored by design.",
    "knowledge.0007_renumber_ege_tasks_2027": "Merged task numbers cannot be split reliably.",
    "knowledge.0010_repair_ege_tasks_2027": "Replaced task links and profile data are not snapshotted.",
    "knowledge.0014_apply_approved_exam_2027": "Previous task labels and profile links were not snapshotted.",
    "planning.0004_seed_named_trajectories": "Previous trajectory values are not recorded.",
    "practice.0008_merge_backlog_and_repair_reviews": "Original duplicate statuses and survivor fields are not snapshotted.",
}


def _is_empty_reverse(function):
    if function is migrations.RunPython.noop:
        return True
    source = textwrap.dedent(inspect.getsource(function))
    node = ast.parse(source).body[0]
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body.pop(0)  # function docstring
    return not body or all(isinstance(statement, ast.Pass) for statement in body)


class MigrationReversibilityTests(TestCase):
    def test_data_migrations_have_reverse_code_and_allowlist_is_complete(self):
        loader = MigrationLoader(connection, ignore_no_migrations=True)
        missing_reverse = []
        detected_irreversible = set()

        for (app_label, migration_name), migration in loader.disk_migrations.items():
            if not migration.__module__.startswith("apps."):
                continue
            label = f"{app_label}.{migration_name}"
            for operation in migration.operations:
                if isinstance(operation, migrations.RunPython):
                    if operation.reverse_code is None:
                        missing_reverse.append(label)
                    elif _is_empty_reverse(operation.reverse_code):
                        detected_irreversible.add(label)
                elif isinstance(operation, migrations.RemoveField):
                    detected_irreversible.add(label)

        self.assertEqual([], sorted(missing_reverse), "RunPython operations need reverse_code")
        self.assertEqual(
            set(DATA_IRREVERSIBLE_MIGRATIONS),
            detected_irreversible,
            "Update DATA_IRREVERSIBLE_MIGRATIONS with a one-line reason after conscious review",
        )
