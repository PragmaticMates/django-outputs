import logging

from django.utils.module_loading import import_string
from pragmatic.utils import get_task_decorator

from outputs.usecases import export_items, fail_export, record_failed_export
from outputs.utils import deserialize_exporter_params

logger = logging.getLogger(__name__)

task = get_task_decorator("exports")


@task
def execute_export(exporter_class, exporter_params, language):
    # Reconstruct ORM objects from safe primitives (user_id -> user, etc.)
    exporter_params = deserialize_exporter_params(exporter_params)
    if isinstance(exporter_class, str):
        exporter_class = import_string(exporter_class)

    export = None
    try:
        # init exporter and save export to DB
        exporter = exporter_class(**exporter_params)
        export = exporter.save_export()
        logger.info(f"Export created: export_id={export.id}, total_items={export.total}")

        # send mail with export to recipients
        export.send_mail(language, exporter_params.get('filename', None))
    except Exception as e:
        from outputs.models import Export
        logger.error(f"Failed to execute export: exporter_class={exporter_class}, error={str(e)}", exc_info=True)
        # nobody would learn the export failed: its people would wait for a mail that never comes
        try:
            if export is None:
                record_failed_export(exporter_class, exporter_params, str(e))
            else:
                # without a task queue send_mail() runs the export right away, and export_items() fails it itself
                export.refresh_from_db(fields=['status'])
                if export.status != Export.STATUS_FAILED:
                    fail_export(export, str(e))
        except Exception:
            logger.exception(f"Failed to record the failed export: exporter_class={exporter_class}")
        raise


@task
def mail_export_by_id(export_id, export_class_name, language, filename=None):
    try:
        try:
            export_class = import_string(export_class_name)
        except ImportError as e:
            # the export class is gone (e.g. renamed by a deploy) while the job waited in the queue,
            # the export itself is still there as the base model
            from outputs.models import Export
            fail_export(Export.objects.get(id=export_id), f"Export class {export_class_name} could not be imported: {e}")
            raise

        export = export_class.objects.get(id=export_id)

        # mail export, which marks the export processing and activates the language itself
        export_items(export, language, filename)
    except Exception as e:
        logger.error(f"Failed to mail export by ID: export_id={export_id}, error={str(e)}", exc_info=True)
        raise
