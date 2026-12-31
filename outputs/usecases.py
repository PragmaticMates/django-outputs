import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.utils import translation

from outputs import settings as outputs_settings

try:
    # older Django
    from django.utils.translation import ugettext_lazy as _
except ImportError:
    # Django >= 3
    from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)


def resolve_export_filename(exporter, filename=None):
    """
    Resolve the final filename for an export after exporter.export() has run.

    Priority:
    1. Runtime filename — if the exporter mutated its filename during export()
       (e.g. single PDF instead of a zip archive), that always wins.
    2. Custom filename — explicitly provided by the caller (e.g. from a form field).
    3. Class default — fallback when nothing else changed.
    """
    runtime_filename = exporter.get_filename()
    default_filename = getattr(exporter.__class__, 'filename', None)
    default_filename = str(default_filename) if default_filename is not None else None

    if runtime_filename != default_filename:
        return runtime_filename

    return filename or default_filename


def export_items(export, language, filename=None):
    """
    Process export items and generate export file.

    Uses database transactions to ensure data consistency.
    Updates ExportItem status based on export success/failure.
    """
    from django.db import transaction
    from outputs.models import Export, ExportItem

    logger.info(
        f"Processing export items: export_id={export.id}, "
        f"content_type={export.content_type}, total_items={export.total}"
    )

    export.status = Export.STATUS_PROCESSING
    # modified tells since when the export processes, for fail_stale_exports()
    export.save(update_fields=['status', 'modified'])

    # set language
    translation.activate(language)

    try:
        # rebuilt inside the guard: an exporter that cannot be rebuilt (e.g. an object it looks up is gone since the
        # export was saved) must fail the export, not leave it processing until fail_stale_exports() finds it
        exporter = export.exporter
        exporter.export()
        # exporter.export() may override the filename at runtime (e.g. a single
        # PDF instead of a zip archive), so resolve it here where the live
        # exporter instance is still available, then thread it downstream.
        filename = resolve_export_filename(exporter, filename)
        # FINISHED means the recipients got the export: a mail that fails
        # leaves the export FAILED instead. It is sent outside a transaction,
        # so SMTP does not hold one open.
        mail_successful_export(export, filename, exporter.get_output())
    except Exception as e:
        fail_export(export, str(e))
        raise

    # the recipients have the export now, so an error from here on must not announce it as failed
    finish_export(export)


def finish_export(export):
    """Mark the mailed export and its items finished."""
    from django.db import transaction
    from outputs.models import Export, ExportItem

    try:
        with transaction.atomic():
            export.status = Export.STATUS_FINISHED
            export.save(update_fields=['status'])
            updated_count = export.update_export_items_result(ExportItem.RESULT_SUCCESS)
            logger.info(
                f"Updated {updated_count} ExportItem records to SUCCESS for export_id={export.id}"
            )
    except Exception:
        logger.exception(f"Failed to finish the mailed export: export_id={export.id}")
        # saved without signals, so fail_stale_exports() does not announce the mailed export as failed later
        Export.objects.filter(pk=export.pk).update(status=Export.STATUS_FINISHED)
        raise


def fail_export(export, error_detail):
    """Mark the export and its items failed and notify the people of the export."""
    mark_export_failed(export, error_detail)
    notify_about_failed_export(export, error_detail)


def mark_export_failed(export, error_detail):
    """Mark the export and its items failed."""
    from django.db import transaction
    from outputs.models import Export, ExportItem

    with transaction.atomic():
        export.status = Export.STATUS_FAILED
        export.save(update_fields=['status'])
        updated_count = export.update_export_items_result(ExportItem.RESULT_FAILURE, detail=error_detail)
        logger.info(
            f"Updated {updated_count} ExportItem records to FAILURE for export_id={export.id}"
        )


def record_failed_export(exporter_class, exporter_params, error_detail):
    """
    Save a failed export of an exporter that failed before its export was saved.

    The export shows as failed in the exports list, and its creator, recipients and superusers are
    notified, as about any other failed export, instead of waiting for a mail that never comes.
    It is built from the class attributes of the exporter, as its instance may be the one that failed.
    """
    from outputs.models import Export

    recipients = list(exporter_params.get('recipients', []))
    external_emails = list(exporter_params.get('external_emails', exporter_class.external_emails))
    export = Export.objects.create(
        status=Export.STATUS_FAILED,
        content_type=ContentType.objects.get_for_model(exporter_class.get_model(), for_concrete_model=False),
        format=exporter_class.export_format,
        context=exporter_class.export_context,
        output_type=exporter_params.get('output_type', exporter_class.output_type),
        exporter_path=exporter_class.get_path(),
        creator=exporter_params.get('user'),
        url=exporter_params.get('url', exporter_class.url),
        emails=export_emails(recipients, external_emails),
        external_emails=external_emails,
    )
    export.recipients.add(*recipients)
    notify_about_failed_export(export, error_detail)
    return export


def export_emails(recipients, external_emails):
    """The emails an export goes to: those of its recipients, then its external ones, without duplicates."""
    return list(dict.fromkeys([*[recipient.email for recipient in recipients], *external_emails]))


def notify_about_failed_export(export, error_detail):
    logger.error(
        f"Export generation failed: export_id={export.id}, "
        f"creator={export.creator}, error={error_detail}",
        exc_info=True
    )

    # details
    details = '{}: {}\n'.format(_('Creator'), export.creator)
    details += '{}: {}\n\n'.format(_('Export ID'), str(export.id))
    details += '{}: {}\n'.format(_('Error'), error_detail)

    if 'whistle' in settings.INSTALLED_APPS:
        from whistle.helpers import notify

        people = Q(is_superuser=True) | Q(pk__in=export.recipients.all())

        if export.creator is not None:
            people |= Q(pk=export.creator.pk)

        notify_users = get_user_model().objects.active().filter(people).distinct()

        # notify creator, recipients and superusers about failed export
        for user in notify_users:
            notify(recipient=user, event='EXPORT_FAILED', object=export, target=export.content_type, details=details)


def mail_successful_export(export, filename=None, output_file=None):
    exporter = export.exporter

    if outputs_settings.SAVE_AS_FILE:
        # Save the export using Django's default storage
        output_filename = filename
        file_path = f'exports/{output_filename}'

        # Save the file using default storage
        file_content = ContentFile(output_file or exporter.get_output())
        saved_path = default_storage.save(file_path, file_content)
        logger.info(f"Export file saved: export_id={export.id}, saved_path={saved_path}")

        # Get the full URL if the storage backend supports it
        try:
            file_url = default_storage.url(saved_path)
        except NotImplementedError:
            file_url = saved_path
    else:
        file_url = None

    verbose_name = export.content_type.model_class()._meta.verbose_name_plural

    # get total number of exported items
    num_items = export.total

    if export.send_separately:
        logger.info(
            f"Sending export emails separately: export_id={export.id}, "
            f"recipients_count={len(export.recipients_emails)}"
        )
        for recipient in export.recipients_emails:
            message = get_message(
                exporter,
                count=num_items,
                recipient_list=[recipient],
                subject='{}: {}'.format(_('Export'), verbose_name),
                output_file=output_file,
                filename=filename,
                file_url=file_url
            )

            # send
            message.send(fail_silently=False)

    else:
        logger.info(
            f"Sending export email to all recipients: export_id={export.id}, "
            f"recipients_count={len(export.recipients_emails)}"
        )
        message = get_message(
            exporter,
            count=num_items,
            recipient_list=export.recipients_emails,
            subject='{}: {}'.format(_('Export'), verbose_name),
            output_file=output_file,
            filename=filename,
            file_url=file_url
        )
        # send
        message.send(fail_silently=False)

    logger.info(f"Export completed: export_id={export.id}, recipients={len(export.recipients_emails)}")


def get_message(exporter, count, recipient_list, subject, output_file=None, filename=None, file_url=None):
    # message body
    body = exporter.get_message_body(count, file_url)

    # message subject
    subject = exporter.get_message_subject() or subject

    # prepare message
    message = EmailMultiAlternatives(subject=subject, to=recipient_list)
    message.attach_alternative(body, "text/html")

    if count > 0 and file_url is None:
        # get the stream and set the correct mimetype
        message.attach(
            filename,
            output_file or exporter.get_output(),
            exporter.content_type
        )

    return message