import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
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
    from outputs.models import Export

    exporter = export.exporter
    verbose_name = export.content_type.model_class()._meta.verbose_name_plural
    subject = '{}: {}'.format(_('Export'), verbose_name)

    # get total number of exported items
    num_items = export.total

    if outputs_settings.SAVE_AS_FILE:
        output_file = output_file or exporter.get_output()

        # the file is kept with the export, in OUTPUTS_STORAGE, and handed out by outputs:export_download
        # to the people the export belongs to: the mail carries only a link that asks them to log in
        export.file.save(filename, ContentFile(output_file), save=False)
        Export.objects.filter(pk=export.pk).update(file=export.file.name)
        logger.info(f"Export file saved: export_id={export.id}, saved_path={export.file.name}")
        file_url = export.get_download_url()
    else:
        file_url = None

    # an external e-mail has no account to log in with, so it keeps getting the file attached
    user_emails = set(export.recipients.values_list('email', flat=True))

    def link_for(recipient):
        return file_url if recipient in user_emails else None

    def send(recipient_list, url):
        message = get_message(
            exporter,
            count=num_items,
            recipient_list=recipient_list,
            subject=subject,
            output_file=output_file,
            filename=filename,
            file_url=url
        )
        message.send(fail_silently=False)

    if export.send_separately:
        logger.info(
            f"Sending export emails separately: export_id={export.id}, "
            f"recipients_count={len(export.recipients_emails)}"
        )
        for recipient in export.recipients_emails:
            send([recipient], link_for(recipient))

    else:
        logger.info(
            f"Sending export email to all recipients: export_id={export.id}, "
            f"recipients_count={len(export.recipients_emails)}"
        )
        if file_url is None:
            send(export.recipients_emails, None)
        else:
            # one message for those who download the file, one for those who get it attached
            with_link = [recipient for recipient in export.recipients_emails if link_for(recipient)]
            with_attachment = [recipient for recipient in export.recipients_emails if not link_for(recipient)]

            for recipient_list, url in ((with_link, file_url), (with_attachment, None)):
                if recipient_list:
                    send(recipient_list, url)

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