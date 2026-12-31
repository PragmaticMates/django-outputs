import datetime

from django.conf import settings

EXCLUDE_EXPORTERS = getattr(settings, 'OUTPUTS_EXCLUDE_EXPORTERS', [])
EXPORTERS_MODULE_MAPPING = getattr(settings, 'OUTPUTS_EXPORTERS_MODULE_MAPPING', {})
MIGRATION_DEPENDENCIES = getattr(settings, 'OUTPUTS_MIGRATION_DEPENDENCIES', [])
RELATED_MODELS = getattr(settings, 'OUTPUTS_RELATED_MODELS', [])
NUMBER_OF_THREADS = getattr(settings, 'OUTPUTS_NUMBER_OF_THREADS', 4)
SAVE_AS_FILE = getattr(settings, 'OUTPUTS_SAVE_AS_FILE', False)
# an export processing longer failed: its job died (killed by its timeout, a deploy, out of memory) without failing it
STALE_EXPORT_TIMEOUT = getattr(settings, 'OUTPUTS_STALE_EXPORT_TIMEOUT', datetime.timedelta(hours=2))
