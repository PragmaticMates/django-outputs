import logging

from django.utils.module_loading import import_string
from django.utils.timezone import now

from outputs import settings as outputs_settings
from outputs.jobs import execute_export
from outputs.usecases import mark_export_failed, notify_about_failed_export
from outputs.utils import serialize_exporter_params
from pragmatic.utils import dispatch_task

logger = logging.getLogger(__name__)


def schedule_export(scheduler_id, scheduler_class_name):
    # get scheduler by its identifier
    scheduler_class = import_string(scheduler_class_name)
    scheduler = scheduler_class.objects.get(pk=scheduler_id)

    # serialize params and dispatch export job in background
    dispatch_task(
        execute_export,
        scheduler.exporter_class.get_path(),
        serialize_exporter_params(scheduler.exporter_params),
        language=scheduler.language,
    )

    # update list of execution datetimes
    scheduler.executions.append(now())
    scheduler.save(update_fields=['executions'])


def fail_stale_exports():
    """
    Fail the exports processing longer than OUTPUTS_STALE_EXPORT_TIMEOUT.

    Their job died without failing them (killed by its timeout, a deploy or lack of memory), so they would stay
    processing for ever and their people would wait for a mail that never comes.
    """
    from outputs.models import Export

    stale_export_ids = list(stale_exports(Export.objects.all()).order_by('id').values_list('id', flat=True))

    for export_id in stale_export_ids:
        try:
            fail_stale_export(export_id)
        except Exception:
            # the other stale exports still get failed in this run
            logger.exception(f"Failed to fail stale export: export_id={export_id}")


def fail_stale_export(export_id):
    """Fail the export unless it finished or was failed since it was found stale."""
    from django.db import transaction
    from outputs.models import Export

    timeout = outputs_settings.STALE_EXPORT_TIMEOUT
    with transaction.atomic():
        # locked and checked again, so an export that finished meanwhile is not failed, and
        # an overlapping run does not fail and announce the same export twice
        export = stale_exports(Export.objects.select_for_update()).filter(id=export_id).first()
        if export is None:
            return
        logger.warning(f"Failing stale export: export_id={export.id}, processing since={export.modified}")
        error_detail = f"The export did not finish within {timeout}."
        mark_export_failed(export, error_detail)
    notify_about_failed_export(export, error_detail)


def stale_exports(exports):
    """The exports processing longer than OUTPUTS_STALE_EXPORT_TIMEOUT."""
    from outputs.models import Export

    return exports.filter(status=Export.STATUS_PROCESSING, modified__lt=now() - outputs_settings.STALE_EXPORT_TIMEOUT)
