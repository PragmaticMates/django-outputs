# Processing: Jobs, Usecases, Cron, Signal tasks

This page documents the four modules that form the async processing pipeline.

```
View / Scheduler
      │  dispatch_task(execute_export, exporter path, serialized params, language)
      ▼
 execute_export()          ← jobs.py  (RQ task on "exports" queue)
      │  saves Export + ExportItem rows
      │  calls Export.send_mail()
      │
      ▼
 mail_export_by_id()       ← jobs.py  (RQ task on "exports" queue)
      │
      ▼
 export_items()            ← usecases.py  (generates file, updates status)
      │
      ├─ success → mail_successful_export()   ← usecases.py
      └─ failure → notify_about_failed_export() ← usecases.py
```

Scheduled exports follow the same pipeline but enter via `schedule_export()` in `cron.py` instead of a view.

---

## Jobs (`outputs/jobs.py`)

Contains the RQ tasks that drive async export processing. Both are wrapped by
`pragmatic.utils.get_task_decorator("exports")` and started with
`pragmatic.utils.dispatch_task()`, which queues them (or runs them inline,
depending on django-pragmatic's settings).

### `execute_export(exporter_class, exporter_params, language)`

Entry point of every export, from a view (`ConfirmExportMixin.export()`) or
the cron runner (`schedule_export()`). It runs in the worker, so the request
returns at once, however many items the export snapshots.

The caller does not pass ORM objects, only what can be queued:

- `exporter_class`: the exporter's dotted path (`exporter_class.get_path()`);
  a class is accepted too.
- `exporter_params`: the exporter's keyword arguments after
  `outputs.utils.serialize_exporter_params()`, which turns `user` into
  `user_id`, `recipients` into `recipient_ids`, and a `queryset` into
  `queryset_ids` and `queryset_model`.

Steps:

1. `deserialize_exporter_params()` rebuilds the user, recipients and queryset;
   the exporter is instantiated with them.
2. `exporter.save_export()` persists the `Export` and `ExportItem` records,
   in one transaction: an export is saved with all its items or not at all.
3. `export.send_mail(language, filename)` queues `mail_export_by_id`.

Errors are logged and re-raised, so RQ marks the job as failed. Before that the
job makes sure the export shows as failed and its people learn about it,
instead of waiting for an email that never comes:

- when the exporter or `save_export()` failed, there is no export yet:
  `record_failed_export()` saves a `FAILED` one from the exporter's class
  attributes and params, and notifies about it;
- when queueing `mail_export_by_id` failed, `fail_export()` fails the saved
  export (unless it already failed, as when the task ran inline).

```python
from django.utils import translation
from pragmatic.utils import dispatch_task
from outputs.jobs import execute_export
from outputs.utils import serialize_exporter_params

dispatch_task(
    execute_export,
    MyExporter.get_path(),
    serialize_exporter_params({'user': request.user, 'recipients': [request.user], 'params': {}}),
    language=translation.get_language(),
)
```

> **Changed in 4.0:** `execute_export()` used to be a plain function in
> `outputs.usecases` taking an exporter instance. Code importing it from there
> fails with `ImportError`; dispatch `outputs.jobs.execute_export` as above.

### `mail_export_by_id(export_id, export_class_name, language, filename=None)`

An RQ task enqueued on the **`exports`** queue. Called by `Export.send_mail()` after the `Export` record has been persisted.

Steps:

1. Resolves the export class from `export_class_name` using `import_string`, then fetches the `Export` by `export_id`.
2. Delegates to `export_items()` in `usecases.py`, which marks the export `PROCESSING`, activates the requested `language`, generates the file and sends the email.

Any exception is logged with full traceback and re-raised so RQ marks the job as failed. When the export class
can no longer be imported (e.g. a deploy renamed it while the job waited in the queue), the export is loaded as the
base `Export` and failed with `fail_export()`.

The task decorator is obtained via `pragmatic.utils.get_task_decorator("exports")`, which wraps the function as an RQ job bound to the `exports` queue.

---

## Usecases (`outputs/usecases.py`)

Plain functions containing the core business logic, called by the jobs; nothing in this module is queue-specific.

### `export_items(export, language, filename=None)`

Core processing function called inside the RQ worker.

1. Sets `export.status = PROCESSING`, saving `modified` with it: it tells since when the export processes, for
   `fail_stale_exports()`.
2. Activates `language` for i18n.
3. Instantiates the exporter from `export.exporter` (inside the guard of step 4, so an exporter that cannot be rebuilt fails the export too) and sets `exporter.items = export.object_list` so the exporter operates on the exact same rows that were snapshotted at export creation time.
4. Runs `exporter.export()` and `mail_successful_export()`, outside a transaction, so that SMTP does not hold one open.
   If either fails, calls `fail_export()` and re-raises.
5. Calls `finish_export()`, which sets `export.status = FINISHED` and bulk-updates all `ExportItem` rows to
   `RESULT_SUCCESS` in one transaction.

`FINISHED` therefore means the recipients got the export: the export stays `PROCESSING` while the email is sent, and a failed email never saves `FINISHED`. Handlers of the status change (e.g. a `post_save` signal on `Export`) can rely on that.

Once the email is sent, the export is never announced as failed. If `finish_export()` fails (e.g. a `post_save` handler
raises), it logs the error, saves `FINISHED` without signals, so that `fail_stale_exports()` does not fail it later,
and re-raises.

### `fail_export(export, error_detail)`

Calls `mark_export_failed()`, which sets `export.status = FAILED` and bulk-updates all `ExportItem` rows to
`RESULT_FAILURE` (storing `error_detail`) in one transaction, then calls `notify_about_failed_export()`.

### `record_failed_export(exporter_class, exporter_params, error_detail)`

Saves a `FAILED` export for an exporter that failed before its export was saved, built from the class attributes of
the exporter (its instance may be what failed) and the `user`, `recipients`, `external_emails`, `url` and
`output_type` of its params, and calls `notify_about_failed_export()`.

### `notify_about_failed_export(export, error_detail)`

Called by `fail_export()` and `record_failed_export()`.

- Logs the failure at `ERROR` level with full traceback.
- If `django-whistle` is installed, sends an `EXPORT_FAILED` in-app notification to the creator (when the export has one), all recipients, and all active superusers.

### `mail_successful_export(export, filename=None, output_file=None)`

Sends the completed export file to recipients.

- If `OUTPUTS_SAVE_AS_FILE = True`: saves the file to `Export.file` (`exports/<export id>/<filename>` in the `OUTPUTS_STORAGE` storage) and passes the URL of `outputs:export_download` to `get_message()` instead of attaching the file. That view asks the visitor to log in and hands the file only to the creator, the recipients with an account and superusers; anybody else gets a 404. External e-mails have no account to log in with, so they still get the file attached, in a message of their own. Deleting the export deletes its file.
- If `export.send_separately = True`: sends one email per recipient address.
- Otherwise: sends a single email to all recipients at once (with a saved file: one to the users, one to the external e-mails).
- The file is **not attached** when `total == 0` (empty export) or when a `file_url` is available (storage mode).

### `get_message(exporter, count, recipient_list, subject, output_file=None, filename=None, file_url=None)`

Constructs an `EmailMultiAlternatives` message.

- Body is produced by `exporter.get_message_body(count, file_url)`.
- Subject is overridden by `exporter.get_message_subject()` if it returns a non-`None` value.
- The export file is attached (using `exporter.content_type` as MIME type) only when `count > 0` and no `file_url` is present.

---

## Cron (`outputs/cron.py`)

### `schedule_export(scheduler_id, scheduler_class_name)`

The function registered with `rq-scheduler` as a recurring cron job. It is stored in Redis by `Scheduler.schedule()` and invoked automatically on the configured schedule.

Steps:

1. Resolves `scheduler_class_name` via `import_string` and fetches the `Scheduler` by `scheduler_id`. Passing the class name (rather than a hard-coded import path) allows the `Scheduler` model to be subclassed in the host application.
2. Dispatches `execute_export` with the scheduler's exporter path, its serialized `exporter_params` and `scheduler.language`; the job saves a new `Export` record and queues the mail job.
3. Appends the current UTC datetime to `scheduler.executions` and saves only that field.

### `fail_stale_exports()`

Fails, and notifies about, every export processing longer than `OUTPUTS_STALE_EXPORT_TIMEOUT`. Their job died without
failing them, killed by its timeout, a deploy or lack of memory, so they would stay `PROCESSING` for ever and their
people would wait for an email that never comes. Pending exports are left alone: an export exported right away (e.g.
a download) is saved pending and no job ever processes it.

Each export is locked and checked again right before it is failed, so an export that finished meanwhile is left
alone, and two overlapping runs do not notify about the same export twice. An error with one export is logged, and the
run goes on with the others.

The host application schedules it, e.g. every 15 minutes with `rq-scheduler`:

```python
import django_rq

django_rq.get_scheduler('cron').cron('*/15 * * * *', func='outputs.cron.fail_stale_exports', queue_name='cron')
```

Keep `OUTPUTS_STALE_EXPORT_TIMEOUT` above the job timeout of the `exports` queue, so that only dead jobs count as
stale. On the first run it fails, and notifies about, every export left processing so far.

---

## Signal tasks (`outputs/signal_tasks.py`)

Small functions used as deferred tasks by signal handlers. They run outside the request/save transaction, either via `django-rq` or invoked directly after a signal fires.

### `notify_about_executed_export(export)`

Called 1 minute after a new `Export` is created (scheduled via `rq-scheduler` in the `export_executed_post_save` signal handler). Requires `django-whistle`.

Sends an `EXPORT_EXECUTED` in-app notification to all active superusers who are neither the creator nor a recipient of the export.

### `schedule_scheduler(scheduler)`

Called after a `Scheduler` is saved with changed scheduling fields (triggered by the `reschedule_scheduler` signal). Calls `scheduler.schedule()`, which cancels any existing cron job in Redis and registers a new one with the current settings.
