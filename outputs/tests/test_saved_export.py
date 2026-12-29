"""
Tests for exporting a saved export: its items, not what its stored params select when the job runs.
"""
import django_filters
import pytest
from django.contrib.contenttypes.models import ContentType
from django.http import QueryDict

from outputs.mixins import FilterExporterMixin
from outputs.models import Export, ExportItem
from outputs.tests.models import SampleModel


class NotExportedFilter(django_filters.FilterSet):
    """A filter on the export state of the objects, like "not sent to accounting yet"."""
    not_exported = django_filters.BooleanFilter(method='filter_not_exported')

    class Meta:
        model = SampleModel
        fields = []

    def filter_not_exported(self, queryset, name, value):
        if not value:
            return queryset

        exported = ExportItem.objects.filter(content_type=ContentType.objects.get_for_model(SampleModel))
        return queryset.exclude(pk__in=exported.values('object_id'))


class NotExportedSamples(FilterExporterMixin):
    """An exporter whose path conftest does not replace by its MockExporter (it does for test paths with "Exporter")."""
    filter_class = NotExportedFilter
    queryset = SampleModel.objects.order_by('-name')
    export_format = Export.FORMAT_XLSX
    export_context = Export.CONTEXT_LIST
    filename = 'samples.txt'

    def export(self):
        self.output.write(','.join(self.get_queryset().values_list('name', flat=True)).encode())


@pytest.mark.django_db
class TestSavedExportExporter:
    @pytest.fixture
    def saved_export(self, user):
        ContentType.objects.clear_cache()
        for name in ('a', 'b', 'c'):
            SampleModel.objects.create(name=name, email=f'{name}@example.com')

        exporter = NotExportedSamples(params=QueryDict('not_exported=true'), user=user, recipients=[user])
        export = exporter.save_export()
        ExportItem.objects.filter(export=export, object_id=SampleModel.objects.get(name='c').pk).delete()
        return export

    def test_the_stored_params_no_longer_select_the_objects(self, saved_export, user):
        fresh = NotExportedSamples(params=QueryDict('not_exported=true'), user=user, recipients=[user])

        assert list(fresh.get_queryset().values_list('name', flat=True)) == ['c']

    def test_exports_the_items_of_the_export(self, saved_export):
        exporter = saved_export.exporter
        exporter.export()

        assert exporter.pinned_export == saved_export
        assert sorted(exporter.output.getvalue().split(b',')) == [b'a', b'b']

    def test_unpinned_exporter_filters(self, user):
        ContentType.objects.clear_cache()
        SampleModel.objects.create(name='a', email='a@example.com')
        exporter = NotExportedSamples(params=QueryDict('not_exported=true'), user=user, recipients=[user])

        assert exporter.pinned_export is None
        assert list(exporter.get_queryset().values_list('name', flat=True)) == ['a']
