import inspect

from cron_descriptor import CasingTypeEnum, ExpressionDescriptor
from django.core.exceptions import ValidationError
from django.utils.timezone import now

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.postgres.fields import ArrayField
from django.core.validators import EMPTY_VALUES
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import QueryDict
from django.template import Context, Template
from django.urls import reverse, NoReverseMatch, resolve, Resolver404
from django.utils.module_loading import import_string
from django.utils.translation import gettext_lazy as _, get_language

if 'auditlog' in settings.INSTALLED_APPS:
    from auditlog.models import AuditlogHistoryField

from outputs import settings as outputs_settings
from outputs.cron import schedule_export
from outputs.querysets import ExportQuerySet, SchedulerQuerySet, ExportItemQuerySet

from pragmatic.utils import dispatch_task
from pragmatic.templatetags.pragmatic_tags import filtered_values


def get_check_constraint_kwargs(condition):
    """
    Return kwargs for CheckConstraint compatible across Django versions.

    Newer Django versions use `condition=` instead of `check=`.
    We introspect the signature so this stays correct without
    hard-coding version numbers.
    """
    from django.db.models import CheckConstraint as _CheckConstraint

    params = inspect.signature(_CheckConstraint.__init__).parameters
    if 'condition' in params:
        return {'condition': condition}
    return {'check': condition}


exporters_module_mapping = outputs_settings.EXPORTERS_MODULE_MAPPING


class AbstractExport(models.Model):
    FORMAT_XLSX = 'XLSX'
    FORMAT_XML = 'XML'
    FORMAT_PDF = 'PDF'
    FORMATS = [
        (FORMAT_XLSX, 'XLSX'),
        (FORMAT_XML, 'XML'),
        (FORMAT_PDF, 'PDF'),
    ]

    CONTEXT_LIST = 'LIST'
    CONTEXT_STATISTICS = 'STATISTICS'
    CONTEXT_DETAIL = 'DETAIL'
    CONTEXTS = [
        (CONTEXT_LIST, _('list')),
        (CONTEXT_STATISTICS, _('statistics')),
        (CONTEXT_DETAIL, _('detail'))
    ]

    content_type = models.ForeignKey(ContentType, verbose_name=_('content type'), on_delete=models.CASCADE)
    format = models.CharField(_('format'), choices=FORMATS, max_length=7)
    context = models.CharField(_('context'), choices=CONTEXTS, max_length=10)
    exporter_path = models.CharField(_('exporter path'), max_length=100, blank=True, default='')
    fields = ArrayField(verbose_name=_('fields'), base_field=models.CharField(max_length=40), blank=True, null=True, default=None)
    query_string = models.TextField(_('query string'), blank=True, default='')
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name=_('creator'), on_delete=models.PROTECT, related_name="%(class)s_where_creator",
                                blank=True, null=True, default=None)
    recipients = models.ManyToManyField(get_user_model(), verbose_name=_('recipients'), related_name="%(class)s_where_recipient", blank=True)
    external_emails = ArrayField(verbose_name=_('external emails'), base_field=models.EmailField(), blank=True, default=list,
                                 help_text=_('Comma separated emails of recipients without a user account'))
    created = models.DateTimeField(_('created'), auto_now_add=True)
    modified = models.DateTimeField(_('modified'), auto_now=True)
    send_separately = models.BooleanField(_('send separately'), default=False)

    class Meta:
        abstract = True

    @property
    def model_class(self):
        return self.content_type.model_class()

    @property
    def exporter_class(self):
        try:
            return import_string(self.exporter_path)
        except (ModuleNotFoundError, ImportError) as e:
            raise ImportError(
                f"Exporter path '{self.exporter_path}' could not be imported: {e}"
            ) from e

    @property
    def exporter(self):
        constructor = self.exporter_class.__init__
        signature = inspect.signature(constructor)
        arguments = signature.parameters.keys()

        params = self.exporter_params.copy()

        for key in list(params.keys()):
            if key not in arguments and 'kwargs' not in arguments:
                params.pop(key)

        return self.exporter_class(**params)

    @property
    def exporter_params(self):
        """
        Base exporter parameters. Subclasses may extend this.
        """
        return {
            'params': self.params,
            'user': self.creator,
            'recipients': self.recipients.all(),
            'external_emails': list(self.external_emails),
            'selected_fields': self.fields,
            'send_separately': self.send_separately
        }

    @property
    def params(self):
        return QueryDict(self.query_string)

    @property
    def recipients_emails(self):
        return list(dict.fromkeys([*self.recipients.values_list('email', flat=True), *self.external_emails]))

    def get_params_display(self):
        result = ''

        try:
            filter = self.exporter.filter
            values = filtered_values(filter, self.params)

            for param, field in values.items():
                label = field['label']
                value = field['value']

                value = Template("{{ value }}").render(Context({'value': value}))  # workaround for datetime ranges
                result = f'{result}{label}: {value}\n'
        except (AttributeError, ImportError, ModuleNotFoundError):
            values = self.params

            for param, value in values.items():
                result = f'{result}{param}: {value}\n'

        return result

    def get_fields_labels(self):
        if self.fields is None:  # TODO: double check functionality
            return []

        field_labels = []
        try:
            exporter = self.exporter
        except (ImportError, ModuleNotFoundError):
            # If the exporter cannot be imported, fall back to returning the raw
            # field names instead of breaking the view.
            return list(self.fields or [])

        try:
            selectable_fields = exporter.selectable_fields()
        except AttributeError:
            selectable_fields = None

        try:
            for set in exporter.selectable_iterative_sets().values():
                selectable_fields.update(set)
        except AttributeError:
            pass

        selectable_fields_with_labels = {}
        if selectable_fields:
            for field_group in selectable_fields.values():
                for field in field_group:
                    selectable_fields_with_labels[field[0]] = field[1]

        for field in self.fields:
            field_labels.append(selectable_fields_with_labels.get(field, field))

        return field_labels


def get_export_storage():
    """The storage OUTPUTS_STORAGE names, looked up when used so that the migration does not depend on it."""
    from django.core.files.storage import storages

    return storages[outputs_settings.STORAGE]


def export_file_path(instance, filename):
    # one folder per export: the file can be told apart from the others without a guessable name
    return f'exports/{instance.pk}/{filename}'


class Export(AbstractExport):
    STATUS_PENDING = 'PENDING'
    STATUS_PROCESSING = 'PROCESSING'
    STATUS_FAILED = 'FAILED'
    STATUS_FINISHED = 'FINISHED'
    STATUSES = [
        (STATUS_PENDING, _('pending')),
        (STATUS_PROCESSING, _('processing')),
        (STATUS_FAILED, _('failed')),
        (STATUS_FINISHED, _('finished'))
    ]

    OUTPUT_TYPE_FILE = 'FILE'
    OUTPUT_TYPE_STREAM = 'STREAM'
    OUTPUT_TYPES = [
        (OUTPUT_TYPE_FILE, _('file')),
        (OUTPUT_TYPE_STREAM, _('stream')),
    ]

    status = models.CharField(_('status'), choices=STATUSES, max_length=10, default=STATUS_PENDING)
    output_type = models.CharField(_('output type'), choices=OUTPUT_TYPES, max_length=6, default=OUTPUT_TYPE_FILE)
    total = models.PositiveIntegerField(_('total items'), default=0)
    emails = ArrayField(verbose_name=_('emails'), base_field=models.EmailField(), default=list)
    url = models.URLField(_('export url'), max_length=1024, blank=True)
    file = models.FileField(_('file'), storage=get_export_storage, upload_to=export_file_path, max_length=1024,
                            blank=True)
    objects = ExportQuerySet.as_manager()

    if 'auditlog' in settings.INSTALLED_APPS:
        history = AuditlogHistoryField()

    class Meta:
        verbose_name = _('export')
        verbose_name_plural = _('exports')
        ordering = ('created',)
        default_permissions = getattr(settings, 'DEFAULT_PERMISSIONS', ('add', 'change', 'delete', 'view'))

    def can_download(self, user):
        """The creator, the recipients with an account and superusers may download the saved file."""
        if not user.is_authenticated or not user.is_active:
            return False

        return user.is_superuser or self.creator_id == user.pk or self.recipients.filter(pk=user.pk).exists()

    def get_download_url(self):
        return reverse('outputs:export_download', args=(self.pk,))

    def __str__(self):
        model = self.content_type.model_class()
        name = model._meta.verbose_name_plural if model else self.content_type.model
        return '{} #{} ({})'.format(_('Export'), self.pk, name)

    def _get_base_url(self):
        try:
            app_label = self.get_app_label()
            url = reverse(f'{app_label}:{self.content_type.model}_list')
            return url
        except NoReverseMatch:
            model = self.content_type.model_class()
            instance = model(pk=1)
            detail_url = instance.get_absolute_url()

            from urllib.parse import urlsplit
            parsed = urlsplit(detail_url)
            try:
                match = resolve(parsed.path)
                to_be_reversed = "%s:%s" % (match.namespace, match.url_name) if match.namespace else match.url_name
                list_url = to_be_reversed.replace('detail', 'list')
                return reverse(list_url)
            except (Resolver404, NoReverseMatch):
                pass

        return None

    def get_items_url(self):
        base_url = self._get_base_url()
        return f'{self._get_base_url()}?export={self.pk}' if base_url is not None else None

    def get_absolute_url(self):
        base_url = self.url if self.url else self._get_base_url()
        return f'{base_url}?{self.query_string}' if base_url is not None else None

    def get_language(self):
        try:
            return self.url.split('/')[1]
        except IndexError:
            return 'en'

    def get_app_label(self):
        if self.context in [self.CONTEXT_LIST, self.CONTEXT_DETAIL]:
            app_label = self.content_type.app_label

            if app_label == 'invoicing':  # TODO: refactor
                app_label = 'billing'
            elif app_label == 'exports':
                app_label = 'outputs'

        else:
            module = exporters_module_mapping[self.model_class._meta.label][self.context]
            app_label = module.split('.')[-2]

        return app_label

    def send_mail(self, language, filename=None):
        from outputs import jobs

        export_class_name = f'{self.__class__.__module__}.{self.__class__.__name__}'
        dispatch_task(
            jobs.mail_export_by_id,
            self.pk,
            export_class_name,
            language,
            filename,
        )

    @property
    def object_list(self):
        """
        Return queryset of actual model instances from ExportItem records.
        
        This maintains the same API contract as the old GM2M items field:
        - Old: export.items.all() returned model instances (e.g., User, Invoice objects)
        - New: export.object_list returns the same model instances
        
        The underlying storage changed (GM2M -> ExportItem), but the interface
        remains the same so existing code continues to work without changes.
        """
        # Get model class once (reuse the property that already calls content_type.model_class())
        model_class = self.model_class
        if not model_class:
            # If content_type is invalid (model was deleted), return empty list
            # Empty list works with id__in and pk__in filters (returns no results)
            return []
        
        # Early return if no export items exist
        if not self.items.exists():
            return model_class.objects.none()
        
        # Get object IDs from ExportItem records and return actual model instances
        object_ids = self.items.values_list('object_id', flat=True)
        return model_class.objects.filter(pk__in=object_ids)

    @property
    def exporter(self):
        """The exporter of this export, pinned to its items: see ``ExporterMixin.pin_to_export()``."""
        exporter = super().exporter

        if hasattr(exporter, 'pin_to_export'):
            exporter.pin_to_export(self)

        return exporter

    @property
    def exporter_params(self):
        return {
            'params': self.params,
            'queryset': self.object_list,
            'user': self.creator,
            'output_type': self.output_type,
            'recipients': self.recipients.all(),
            'selected_fields': self.fields,
            'language': self.get_language()
        }

    def update_export_items_result(self, result, detail=''):
        """
        Update all ExportItem records for this export with the given result and detail.
        
        Args:
            result: Either ExportItem.RESULT_SUCCESS or ExportItem.RESULT_FAILURE
            detail: Optional detail message (e.g., error message for failures).
                   Only updated if detail is provided (non-empty).
        
        Returns:
            int: Number of ExportItem records updated
        """
        update_kwargs = {'result': result}
        if detail:
            update_kwargs['detail'] = detail
        
        updated_count = self.items.update(**update_kwargs)
        
        if updated_count == 0:
            import logging
            logger = logging.getLogger(__name__)
            logger.warning(
                f"update_export_items_result for export {self.id} updated 0 rows. "
                f"Expected to update {self.items.count()} rows."
            )
        
        return updated_count

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)


class ExportItem(models.Model):
    RESULT_SUCCESS = 'SUCCESS'
    RESULT_FAILURE = 'FAILURE'
    RESULTS = [
        (RESULT_SUCCESS, _('success')),
        (RESULT_FAILURE, _('failure')),
    ]

    # created as BigAutoField (migration 0020), unlike the app's other models
    id = models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')
    export = models.ForeignKey(
        Export,
        verbose_name=_('export'),
        on_delete=models.CASCADE,
        related_name='items',
        related_query_name='item',
    )
    content_type = models.ForeignKey(ContentType, verbose_name=_('content type'), on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    result = models.CharField(_('result'), choices=RESULTS, max_length=7, blank=True)
    detail = models.TextField(_('detail'), blank=True, default='')
    created = models.DateTimeField(_('created'), auto_now_add=True)
    modified = models.DateTimeField(_('modified'), auto_now=True)
    objects = ExportItemQuerySet.as_manager()

    class Meta:
        verbose_name = _('export item')
        verbose_name_plural = _('export items')
        ordering = ('created',)
        default_permissions = getattr(settings, 'DEFAULT_PERMISSIONS', ('add', 'change', 'delete', 'view'))
        indexes = [
            models.Index(fields=['content_type', 'object_id']),
            models.Index(fields=['export', 'result']),
            models.Index(fields=['export', 'created']),
            models.Index(fields=['export', 'content_type', 'result', 'object_id'], name='exportitem_export_ct_res_obj'),
        ]

    def __str__(self):
        model = self.content_type.model_class()
        name = model._meta.verbose_name if model else self.content_type.model
        return '{} #{} {} ({})'.format(_('Export item'), self.pk, name, self.result)


class Scheduler(AbstractExport):
    ROUTINE_OFTEN = 'OFTEN'                 # for debug purposes
    ROUTINE_DAILY = 'DAILY'                 # every morning at 8:00
    ROUTINE_WEEKLY = 'WEEKLY'               # every monday at 8:00
    ROUTINE_MONTHLY = 'MONTHLY'             # at 1st of current month TODO: reports will be for the previous month
    ROUTINE_CUSTOM = 'CUSTOM'               # custom cron string
    ROUTINES = [
        # (ROUTINE_OFTEN, _('often')),
        (ROUTINE_DAILY, _('daily')),
        (ROUTINE_WEEKLY, _('weekly')),
        (ROUTINE_MONTHLY, _('monthly')),
        (ROUTINE_CUSTOM, _('custom'))
    ]

    ROUTINE_DESCRIPTIONS = {
        # ROUTINE_OFTEN: _('every minute'),  # 6 UTC
        ROUTINE_DAILY: _('at 8:00'),  # 6 UTC
        ROUTINE_WEEKLY: _('on Monday'),
        ROUTINE_MONTHLY: _('on the first day'),
        ROUTINE_CUSTOM: _('defined by user'),
    }

    routine = models.CharField(_('routine'), choices=ROUTINES, max_length=7)
    cron_string = models.CharField(_('cron string'), max_length=32, blank=True)
    is_active = models.BooleanField(_('active'), default=True)
    executions = ArrayField(verbose_name=_('executions'), base_field=models.DateTimeField(), blank=True, default=list)
    job_id = models.CharField('job ID', max_length=36, blank=True)
    language = models.CharField(_('language'), choices=settings.LANGUAGES, max_length=2, db_index=True, default='en')
    # TODO: filename
    objects = SchedulerQuerySet.as_manager()

    if 'auditlog' in settings.INSTALLED_APPS:
        history = AuditlogHistoryField()

    class Meta:
        verbose_name = _('scheduler')
        verbose_name_plural = _('schedulers')
        ordering = ('created',)
        default_permissions = getattr(settings, 'DEFAULT_PERMISSIONS', ('add', 'change', 'delete', 'view'))

        constraints = [
            # constraint of empty cront string for custom routine
            models.CheckConstraint(
                **get_check_constraint_kwargs(
                    # models.Q(cron_string='') ^ ~models.Q(routine='CUSTOM'),  # Added in Django 4.1 (https://docs.djangoproject.com/en/4.1/releases/4.1/#models)
                    models.Q(models.Q(cron_string='') & ~models.Q(routine='CUSTOM')) |
                    models.Q(~models.Q(cron_string='') & models.Q(routine='CUSTOM'))
                ),
                name='custom_cron_string',
            )
        ]

    def __str__(self):
        return '{} #{} ({} - {})'.format(_('Scheduler'), self.pk, self.content_type.model_class()._meta.verbose_name_plural, self.get_routine_display())

    def clean(self):
        if not((self.cron_string == '') ^ (self.routine == self.ROUTINE_CUSTOM)):
            if self.cron_string != '':
                raise ValidationError(_('Cron string has to be empty for routine %s') % self.get_routine_display())
            if self.routine == self.ROUTINE_CUSTOM:
                raise ValidationError(_('Missing cron string'))

        if self.routine == self.ROUTINE_CUSTOM:
            try:
                from croniter import croniter
                croniter(self.cron_string, now())
            except Exception as e:
                raise ValidationError(_('Invalid cron string: %s') % str(e))

        return super().clean()

    def get_absolute_url(self):
        return reverse('outputs:scheduler_detail', args=(self.pk,))

    @property
    def job(self):
        if self.job_id in EMPTY_VALUES:
            return None

        import django_rq
        from rq.exceptions import NoSuchJobError
        from rq.job import Job

        queue = django_rq.get_queue('cron')

        try:
            return Job.fetch(self.job_id, connection=queue.connection)
        except NoSuchJobError:
            return None

    @property
    def schedule_time(self):
        if not self.is_scheduled:
            return None

        import django_rq
        from pytz import timezone

        # get all scheduled jobs
        scheduler = django_rq.get_scheduler('cron')
        jobs = scheduler.get_jobs(with_times=True)

        # get scheduler job by its ID
        # job, scheduled_at = list(filter(lambda x: x[0].id == self.job_id, jobs))[0]  # this is slower because it iterates whole array
        job, scheduled_at = next(x for x in jobs if x[0].id == self.job_id)            # returns first match

        # read time from scheduler
        scheduled_at = scheduled_at.replace(tzinfo=timezone('UTC'))
        scheduled_at = scheduled_at.astimezone(timezone(settings.TIME_ZONE))
        return scheduled_at

    @property
    def is_scheduled(self):
        return self.job is not None

    @property
    def routine_description(self):
        return self.ROUTINE_DESCRIPTIONS.get(self.routine)

    @property
    def cron_description(self):
        language = get_language()

        descriptor = ExpressionDescriptor(
            expression=self.get_cron_string(),
            throw_exception_on_parse_error=False,
            casing_type=CasingTypeEnum.Sentence,
            use_24hour_time_format=True,
            locale_code='%s_%s' % (language, language.upper())
        )
        return descriptor.get_description()

    def cancel_schedule(self):
        if self.is_scheduled:
            self.job.delete()

    def schedule(self):
        # cancel previous cron job
        self.cancel_schedule()

        if self.is_active:
            # schedule cronjob for active scheduler and save its ID
            import django_rq
            scheduler = django_rq.get_scheduler('cron')

            # schedule export as cron job
            scheduler_class_name = f'{self.__class__.__module__}.{self.__class__.__name__}'

            try:
                job = scheduler.cron(
                    cron_string=self.get_cron_string(),
                    func=schedule_export,
                    args=(self.pk, scheduler_class_name),
                    timeout=settings.RQ_QUEUES['cron']['DEFAULT_TIMEOUT'],
                    use_local_timezone=True
                )
                self.job_id = job.id
            except Exception as e:
                # TODO: log
                print(e)
        else:
            # inactive scheduler doesn't have job ID
            self.job_id = ''

        self.save(update_fields=['job_id'])

    def get_cron_string(self):
        # ┌───────────── minute (0 - 59)
        # │ ┌───────────── hour (0 - 23)
        # │ │ ┌───────────── day of the month (1 - 31)
        # │ │ │ ┌───────────── month (1 - 12)
        # │ │ │ │ ┌───────────── day of the week (0 - 6) (Sunday to Saturday;
        # │ │ │ │ │                                   7 is also Sunday on some systems)
        # │ │ │ │ │
        # │ │ │ │ │
        # * * * * *

        # All times are in UTC timezone

        # if self.routine == self.ROUTINE_OFTEN:  # for debug purposes
        #     return "* * * * *"

        if self.routine == self.ROUTINE_DAILY:
            return "0 7 * * *"

        if self.routine == self.ROUTINE_WEEKLY:
            return "0 7 * * 1"

        if self.routine == self.ROUTINE_MONTHLY:
            return "0 7 1 * *"

        if self.routine == self.ROUTINE_CUSTOM:
            return self.cron_string

        raise NotImplementedError()


if 'auditlog' in settings.INSTALLED_APPS:
    from auditlog.registry import auditlog
    auditlog.register(Export, exclude_fields=['modified', 'creator'])
    auditlog.register(Scheduler, exclude_fields=['modified', 'creator', 'executions', 'job_id'])


@receiver(post_delete, sender=Export)
def delete_export_file(sender, instance, **kwargs):
    # the file must not outlive the export that says who may read it
    if instance.file:
        instance.file.delete(save=False)


from .signals import *
