"""
Tests for cron functions.
"""
import datetime
from unittest.mock import patch

import pytest
from django.utils.timezone import now

from outputs.models import Export, Scheduler
from outputs.cron import fail_stale_exports, schedule_export
from outputs.jobs import execute_export


class TestScheduleExport:
    """Tests for schedule_export function."""

    def test_schedule_export_uses_dispatch_task(self, scheduler, mock_rq_queue):
        """schedule_export must use dispatch_task, not execute_export.delay."""
        with patch('outputs.cron.import_string') as mock_import, \
             patch('outputs.cron.dispatch_task') as mock_dispatch, \
             patch('outputs.cron.serialize_exporter_params', return_value={}) as mock_serialize:
            mock_import.return_value = Scheduler

            schedule_export(scheduler.pk, 'outputs.models.Scheduler')

        mock_dispatch.assert_called_once()
        # First arg must be the execute_export job function
        assert mock_dispatch.call_args[0][0] is execute_export
        assert mock_dispatch.call_args[0][1] == scheduler.exporter_class.get_path()

    def test_schedule_export_serializes_exporter_params(self, scheduler, mock_rq_queue):
        """schedule_export must call serialize_exporter_params before dispatching."""
        # Snapshot exporter_params before calling schedule_export so we compare against
        # the same dict/QuerySet instances that were passed to serialize_exporter_params.
        expected_params = scheduler.exporter_params

        with patch('outputs.cron.import_string') as mock_import, \
             patch('outputs.cron.dispatch_task'), \
             patch('outputs.cron.serialize_exporter_params', return_value={}) as mock_serialize:
            mock_import.return_value = Scheduler

            schedule_export(scheduler.pk, 'outputs.models.Scheduler')

        mock_serialize.assert_called_once()
        actual_params = mock_serialize.call_args[0][0]
        # Compare field by field to avoid QuerySet identity issues
        assert actual_params['user'] == expected_params['user']
        assert list(actual_params['recipients']) == list(expected_params['recipients'])
        assert actual_params['selected_fields'] == expected_params['selected_fields']
        assert actual_params.get('send_separately') == expected_params.get('send_separately')

    def test_schedule_export_passes_language(self, scheduler, mock_rq_queue):
        """Language from the scheduler is forwarded as a kwarg to dispatch_task."""
        with patch('outputs.cron.import_string') as mock_import, \
             patch('outputs.cron.dispatch_task') as mock_dispatch, \
             patch('outputs.cron.serialize_exporter_params', return_value={}):
            mock_import.return_value = Scheduler

            schedule_export(scheduler.pk, 'outputs.models.Scheduler')

        call_kwargs = mock_dispatch.call_args[1]
        assert call_kwargs.get('language') == scheduler.language

    def test_schedule_export_updates_executions(self, scheduler, mock_rq_queue):
        """Executions list is appended to after dispatching."""
        initial_count = len(scheduler.executions)

        with patch('outputs.cron.import_string') as mock_import, \
             patch('outputs.cron.dispatch_task'), \
             patch('outputs.cron.serialize_exporter_params', return_value={}):
            mock_import.return_value = Scheduler

            schedule_export(scheduler.pk, 'outputs.models.Scheduler')

        scheduler.refresh_from_db()
        assert len(scheduler.executions) == initial_count + 1


class TestFailStaleExports:

    @pytest.fixture(autouse=True)
    def notify_failed(self):
        with patch('outputs.cron.notify_about_failed_export') as notify_failed:
            yield notify_failed

    @pytest.fixture
    def stale_exports(self, export):
        exports = [export]
        for _ in range(2):
            copy = Export.objects.get(pk=export.pk)
            copy.pk = None
            copy.save()
            exports.append(copy)
        Export.objects.filter(pk__in=[e.pk for e in exports]).update(
            status=Export.STATUS_PROCESSING, modified=now() - datetime.timedelta(hours=3))
        return exports

    @pytest.mark.parametrize('status, hours_ago, expected_status', [
        (Export.STATUS_PROCESSING, 3, Export.STATUS_FAILED),
        (Export.STATUS_PROCESSING, 1, Export.STATUS_PROCESSING),
        # pending exports include those exported right away (e.g. a download), which no job ever processes
        (Export.STATUS_PENDING, 3, Export.STATUS_PENDING),
        (Export.STATUS_FINISHED, 3, Export.STATUS_FINISHED),
    ])
    def test_fail_stale_exports_fails_only_exports_processing_longer_than_timeout(
            self, export, notify_failed, status, hours_ago, expected_status):
        Export.objects.filter(pk=export.pk).update(status=status, modified=now() - datetime.timedelta(hours=hours_ago))

        with patch('outputs.cron.outputs_settings.STALE_EXPORT_TIMEOUT', datetime.timedelta(hours=2)):
            fail_stale_exports()

        export.refresh_from_db()
        assert export.status == expected_status
        assert notify_failed.called == (expected_status == Export.STATUS_FAILED)

    def test_fail_stale_exports_when_one_fails_still_fails_the_others(self, stale_exports, notify_failed):
        notify_failed.side_effect = [ConnectionError('whistle down'), None, None]

        fail_stale_exports()

        assert [Export.objects.get(pk=e.pk).status for e in stale_exports] == [Export.STATUS_FAILED] * 3
        assert notify_failed.call_count == 3

    def test_fail_stale_exports_skips_an_export_finished_meanwhile(self, stale_exports, notify_failed):
        finished = stale_exports[1]

        def finish_another_export(export, error_detail):
            Export.objects.filter(pk=finished.pk).update(status=Export.STATUS_FINISHED)

        notify_failed.side_effect = finish_another_export

        fail_stale_exports()

        assert [Export.objects.get(pk=e.pk).status for e in stale_exports] == [
            Export.STATUS_FAILED, Export.STATUS_FINISHED, Export.STATUS_FAILED]
        assert [c.args[0].pk for c in notify_failed.call_args_list] == [stale_exports[0].pk, stale_exports[2].pk]
