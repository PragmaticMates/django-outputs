import logging

from django.utils.module_loading import import_string
from django.utils.timezone import now

from outputs import settings as outputs_settings
from outputs.jobs import execute_export
from outputs.usecases import fail_export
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

    timeout = outputs_settings.STALE_EXPORT_TIMEOUT
    stale_exports = Export.objects.filter(status=Export.STATUS_PROCESSING, modified__lt=now() - timeout)

    for export in stale_exports:
        logger.warning(f"Failing stale export: export_id={export.id}, processing since={export.modified}")
        fail_export(export, f"The export did not finish within {timeout}.")
