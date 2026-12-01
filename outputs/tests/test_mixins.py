"""
Tests for mixins.
"""
from types import SimpleNamespace

import pytest
from unittest.mock import Mock, PropertyMock, patch
from django.http import QueryDict

from outputs.mixins import (
    ExportFieldsPermissionsMixin, ConfirmExportMixin, SelectExportMixin,
    FilterExporterMixin, ExporterMixin, ExcelExporterMixin
)
from outputs.models import Export
from outputs.tests.models import SampleModel, SampleRelatedModel


class TestExportFieldsPermissionsMixin:
    """Tests for ExportFieldsPermissionsMixin."""

    def test_load_export_fields_permissions_string(self):
        """Test loading from string."""
        mixin = ExportFieldsPermissionsMixin()
        permissions = '{"exporter.path": ["field1", "field2"]}'
        result = mixin.load_export_fields_permissions(permissions)
        assert isinstance(result, list)
        assert len(result) == 1
        assert isinstance(result[0], dict)

    def test_load_export_fields_permissions_list(self):
        """Test loading from list."""
        mixin = ExportFieldsPermissionsMixin()
        permissions = ['{"exporter.path": ["field1"]}', '{"exporter.path": ["field2"]}']
        result = mixin.load_export_fields_permissions(permissions)
        assert isinstance(result, list)
        assert len(result) == 2

    def test_load_export_fields_permissions_dict(self):
        """Test loading from dict."""
        mixin = ExportFieldsPermissionsMixin()
        permissions = {"exporter.path": ["field1", "field2"]}
        with pytest.raises(TypeError):
            mixin.load_export_fields_permissions(permissions)

    def test_combine_export_fields_permissions(self):
        """Test combining permissions."""
        mixin = ExportFieldsPermissionsMixin()
        permissions = [
            {"exporter1": ["field1", "field2"]},
            {"exporter1": ["field3"], "exporter2": ["field4"]}
        ]
        result = mixin.combine_export_fields_permissions(permissions)
        assert "exporter1" in result
        assert "exporter2" in result
        assert "field1" in result["exporter1"]
        assert "field3" in result["exporter1"]

    def test_substract_export_fields_permissions(self):
        """Test subtracting permissions."""
        mixin = ExportFieldsPermissionsMixin()
        first = {"exporter1": ["field1", "field2", "field3"]}
        second = {"exporter1": ["field2"]}
        result = mixin.substract_export_fields_permissions(first, second)
        assert "exporter1" in result
        assert "field1" in result["exporter1"]
        assert "field2" not in result["exporter1"]

    def test_substract_export_fields_permissions_all_removed(self):
        """Test subtracting when all fields are removed."""
        mixin = ExportFieldsPermissionsMixin()
        first = {"exporter1": ["field1", "field2"]}
        second = {"exporter1": ["field1", "field2"]}
        result = mixin.substract_export_fields_permissions(first, second)
        assert "exporter1" not in result


class TestConfirmExportMixin:
    """Tests for ConfirmExportMixin."""

    def test_confirm_export_mixin_get_initial(self):
        """Test initial data."""
        class Base:
            def get_initial(self):
                return {}

        class DummyMixin(ConfirmExportMixin, Base):
            pass

        mixin = DummyMixin()
        mixin.request = Mock()
        mixin.request.user = Mock()
        mixin.exporter_class = Mock()
        mixin.exporter_class.filename = 'test.xlsx'
        
        initial = mixin.get_initial()
        assert 'recipients' in initial
        assert 'filename' in initial

    def test_confirm_export_mixin_get_exporter(self):
        """Test exporter creation."""
        class Base:
            def get_initial(self):
                return {}

        class DummyMixin(ConfirmExportMixin, Base):
            pass

        mixin = DummyMixin()
        mixin.request = Mock()
        mixin.request.user = Mock()
        mixin.request.GET = QueryDict('back_url=/test/')
        mixin.back_url = '/test/'
        mixin.exporter_class = Mock()
        mixin.recipients = []
        mixin.filename = 'test.xlsx'
        
        exporter = mixin.get_exporter()
        assert exporter is not None

    def test_confirm_export_mixin_get_objects_count(self):
        """Test object count."""
        mixin = ConfirmExportMixin()
        mixin.get_exporter = Mock(return_value=Mock(
            get_queryset=Mock(return_value=Mock(count=Mock(return_value=10)))
        ))
        
        count = mixin.get_objects_count()
        assert count == 10

    def test_confirm_export_mixin_export(self):
        """Test that export() uses dispatch_task with serialized params."""
        mixin = ConfirmExportMixin()
        mixin.exporter_class = Mock()
        mixin.exporter_class.get_path.return_value = 'outputs.tests.MockExporter'
        params = {'user': None, 'recipients': [], 'filename': 'out.xlsx'}

        with patch('outputs.mixins.dispatch_task') as mock_dispatch, \
             patch('outputs.mixins.serialize_exporter_params', return_value={'user_id': None, 'recipient_ids': []}) as mock_serialize, \
             patch('outputs.mixins.translation') as mock_translation, \
             patch.object(type(mixin), 'exporter_params', new_callable=PropertyMock, return_value=params):
            mock_translation.get_language.return_value = 'en'
            mixin.export()

        mock_serialize.assert_called_once_with(params)
        mock_dispatch.assert_called_once()
        # First positional arg to dispatch_task must be execute_export (the job function)
        from outputs.jobs import execute_export
        assert mock_dispatch.call_args[0][0] is execute_export
        assert mock_dispatch.call_args[0][1] == 'outputs.tests.MockExporter'

    def test_confirm_export_mixin_form_valid(self):
        """Test form validation."""
        mixin = ConfirmExportMixin()
        mixin.request = Mock()
        mixin.export = Mock()
        mixin.get_success_url = Mock(return_value='/success/')
        
        form = Mock()
        form.cleaned_data = {
            'recipients': [Mock()],
            'filename': 'test.xlsx'
        }
        
        with patch('outputs.mixins.super') as mock_super:
            mock_super.return_value.form_valid.return_value = Mock()
            result = mixin.form_valid(form)
            assert mixin.export.called


class TestSelectExportMixin:
    """Tests for SelectExportMixin."""

    def test_select_export_mixin_get_permitted_fields(self):
        """Test permitted fields."""
        mixin = SelectExportMixin()
        mixin.request = Mock()
        mixin.request.user = Mock()
        mixin.request.user.is_active = True
        mixin.request.user.is_superuser = True
        mixin.request.user.export_fields_permissions = None
        mixin.request.user.groups = Mock()
        mixin.request.user.groups.exclude.return_value.values_list.return_value = []
        mixin.exporter_class = Mock()
        mixin.exporter_class.get_path = Mock(return_value='exporter.path')
        
        fields = mixin.get_permitted_fields()
        # Superuser should get all fields (True)
        assert fields is True or isinstance(fields, list)

    def test_select_export_mixin_get_form_kwargs(self):
        """Test form kwargs."""
        class Base:
            def get_form_kwargs(self):
                return {}

        class DummyMixin(SelectExportMixin, Base):
            pass

        mixin = DummyMixin()
        mixin.request = Mock()
        mixin.request.user = Mock()
        mixin.request.user.is_active = True
        mixin.request.user.is_superuser = False
        mixin.request.user.export_fields_permissions = None
        mixin.request.user.groups = Mock()
        mixin.request.user.groups.exclude.return_value.values_list.return_value = []
        mixin.exporter_class = Mock()
        mixin.exporter_class.selectable_fields = Mock(return_value={'group1': [('field1', 'Field 1')]})
        mixin.exporter_class.selectable_iterative_sets = Mock(return_value={})
        
        kwargs = mixin.get_form_kwargs()
        assert 'selectable_fields' in kwargs
        assert 'permitted_fields' in kwargs


class TestFilterExporterMixin:
    """Tests for FilterExporterMixin."""

    def test_filter_exporter_mixin_get_filter(self):
        """Test filter creation."""
        class Base:
            def __init__(self, **kwargs):
                pass

        class DummyMixin(FilterExporterMixin, Base):
            pass

        DummyMixin.filter_class = Mock(return_value=Mock())
        mixin = DummyMixin(
            params={},
            queryset=SampleModel.objects.all(),
            user=None,
            recipients=[],
        )
        mixin.get_whole_queryset = Mock(return_value=SampleModel.objects.all())

        filter_obj = mixin.get_filter()
        assert filter_obj is not None

    def test_filter_exporter_mixin_accepts_queryset_and_filter_class_via_kwargs(self):
        """Test that queryset and filter_class can be overridden via kwargs."""
        class Base:
            def __init__(self, **kwargs):
                pass

        class DummyMixin(FilterExporterMixin, Base):
            queryset = None
            filter_class = None

        custom_queryset = SampleModel.objects.all()
        custom_filter_class = Mock(return_value=Mock())

        mixin = DummyMixin(
            params={},
            queryset=custom_queryset,
            filter_class=custom_filter_class,
            user=None,
            recipients=[],
        )

        assert mixin.queryset is custom_queryset
        assert mixin.filter_class is custom_filter_class
        assert mixin.filter is not None
        custom_filter_class.assert_called_once_with({}, queryset=custom_queryset)

    def test_filter_exporter_mixin_get_queryset(self):
        """Test queryset filtering."""
        class Base:
            def __init__(self, **kwargs):
                pass

        class DummyMixin(FilterExporterMixin, Base):
            pass

        DummyMixin.filter_class = Mock(return_value=Mock())
        mixin = DummyMixin(
            params={},
            queryset=SampleModel.objects.all(),
            user=None,
            recipients=[],
        )
        mixin.filter = Mock()
        mixin.filter.qs = SampleModel.objects.all()
        mixin.items = None
        
        qs = mixin.get_queryset()
        assert qs is not None

    def test_filter_exporter_mixin_get_queryset_with_items(self):
        """Test queryset filtering with items."""
        class Base:
            def __init__(self, **kwargs):
                pass

        class DummyMixin(FilterExporterMixin, Base):
            pass

        DummyMixin.filter_class = Mock(return_value=Mock())
        mixin = DummyMixin(
            params={},
            queryset=SampleModel.objects.all(),
            user=None,
            recipients=[],
        )
        mixin.filter = Mock()
        mixin.filter.queryset = SampleModel.objects.all()
        mixin.items = [1, 2, 3]
        
        qs = mixin.get_queryset()
        assert qs is not None

    def test_filter_exporter_mixin_get_message_body(self):
        """Test message body."""
        class Base:
            def __init__(self, **kwargs):
                pass

        class DummyMixin(FilterExporterMixin, Base):
            pass

        DummyMixin.filter_class = Mock(return_value=Mock())
        mixin = DummyMixin(
            params={},
            queryset=SampleModel.objects.all(),
            user=None,
            recipients=[],
        )
        mixin.filter = Mock()
        # Avoid loading the real template with custom tags
        with patch('outputs.mixins.loader.get_template') as mock_get_template:
            mock_get_template.return_value.render.return_value = 'Test body'
            body = mixin.get_message_body(count=10)
            assert body == 'Test body'


class TestExporterMixin:
    """Tests for ExporterMixin."""

    def test_exporter_mixin_get_path(self):
        """Test exporter path."""
        class TestExporter(ExporterMixin):
            pass
        
        path = TestExporter.get_path()
        assert isinstance(path, str)
        assert 'TestExporter' in path

    def test_exporter_mixin_get_description(self):
        """Test description when explicitly set."""
        class TestExporter(ExporterMixin):
            description = 'Test description'
        
        desc = TestExporter.get_description()
        assert desc == 'Test description'

    def test_exporter_mixin_get_description_generic(self):
        """Test generic description generation when description is not set."""
        class TestExporter(ExporterMixin):
            queryset = SampleModel.objects.all()
            export_format = Export.FORMAT_XLSX
            export_context = Export.CONTEXT_LIST
        
        desc = TestExporter.get_description()
        # Should generate a generic label: TestExporter (SampleModel, XLSX, LIST)
        assert desc.startswith('TestExporter (')
        assert 'SampleModel' in desc
        assert Export.FORMAT_XLSX in desc
        assert Export.CONTEXT_LIST in desc
        assert desc.endswith(')')

    def test_exporter_mixin_get_description_generic_model_attr(self):
        """Test generic description generation when only model is defined."""
        class TestExporter(ExporterMixin):
            model = SampleModel
            export_format = Export.FORMAT_XLSX
            export_context = Export.CONTEXT_LIST

        desc = TestExporter.get_description()
        # Should generate a generic label using the model attribute
        assert desc.startswith('TestExporter (')
        assert 'SampleModel' in desc
        assert Export.FORMAT_XLSX in desc
        assert Export.CONTEXT_LIST in desc
        assert desc.endswith(')')

    def test_exporter_mixin_get_description_generic_no_model(self):
        """Test generic description when model cannot be determined."""
        class TestExporter(ExporterMixin):
            export_format = Export.FORMAT_XLSX
            export_context = Export.CONTEXT_LIST
            # No queryset or model attribute
        
        desc = TestExporter.get_description()
        # Should generate: TestExporter (UnknownModel, XLSX, LIST)
        assert desc.startswith('TestExporter (')
        assert 'UnknownModel' in desc
        assert Export.FORMAT_XLSX in desc
        assert Export.CONTEXT_LIST in desc
        assert desc.endswith(')')

    def test_exporter_mixin_get_filename(self):
        """Test filename."""
        exporter = ExporterMixin(user=None, recipients=[])
        exporter.filename = 'test.xlsx'
        
        filename = exporter.get_filename()
        assert filename == 'test.xlsx'

    def test_exporter_mixin_get_filename_raises_error(self):
        """Test filename raises error when not set."""
        exporter = ExporterMixin(user=None, recipients=[])
        exporter.filename = None
        
        with pytest.raises(ValueError):
            exporter.get_filename()

    def test_exporter_mixin_get_output(self):
        """Test output retrieval."""
        exporter = ExporterMixin(user=None, recipients=[])
        exporter.output.write(b'test content')
        
        output = exporter.get_output()
        assert output == b'test content'

    def test_exporter_mixin_export_to_response(self):
        """Test export to response."""
        exporter = ExporterMixin(user=None, recipients=[])
        exporter.filename = 'test.xlsx'
        exporter.content_type = 'application/octet-stream'
        exporter.export = Mock()
        exporter.get_output = Mock(return_value=b'test content')
        
        response = exporter.export_to_response()
        assert response.status_code == 200
        assert b'test content' in response.content

    def test_exporter_mixin_save_export(self, user):
        """Test saving export."""
        from django.http import QueryDict
        from django.contrib.contenttypes.models import ContentType
        exporter = ExporterMixin(user=user, recipients=[user])
        exporter.queryset = SampleModel.objects.all()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        exporter.params = QueryDict('')
        exporter.selected_fields = None
        exporter.url = '/test/'
        
        # Add get_queryset method that ExporterMixin.save_export() expects
        def get_queryset():
            return exporter.queryset
        exporter.get_queryset = get_queryset

        # Ensure ContentType exists for SampleModel and patch get_for_model to return it
        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')
        
        # Create a test model instance
        test_model = SampleModel.objects.create(name='Test', email='test@example.com')
        
        with patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type):
            export = exporter.save_export()
        assert export is not None
        assert export.creator == user
        assert export.total == 1
        # Check that ExportItem was created
        assert export.items.count() == 1
        # Check that emails field is set
        assert user.email in export.emails
        assert export.external_emails == []

    def test_exporter_mixin_save_export_with_external_emails(self, user):
        """Test external emails are saved to the export."""
        from django.contrib.contenttypes.models import ContentType
        exporter = ExporterMixin(user=user, recipients=[user], external_emails=['external@example.com'])
        exporter.queryset = SampleModel.objects.all()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')

        with patch.object(exporter, 'get_queryset', return_value=exporter.queryset, create=True), \
             patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type):
            export = exporter.save_export()

        export.refresh_from_db()
        assert export.external_emails == ['external@example.com']
        assert export.emails == [user.email, 'external@example.com']
        assert list(export.recipients.all()) == [user]
        assert export.recipients_emails == [user.email, 'external@example.com']

    def test_exporter_mixin_save_export_does_not_evaluate_queryset(self, user):
        """The model comes from queryset.model: testing the queryset for truth would fetch every row of it."""
        from django.contrib.contenttypes.models import ContentType
        SampleModel.objects.create(name='Test', email='test@example.com')
        exporter = ExporterMixin(user=user, recipients=[user])
        exporter.queryset = SampleModel.objects.all()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')

        with patch.object(exporter, 'get_queryset', return_value=SampleModel.objects.filter(name='Test'), create=True), \
             patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type) as get_for_model:
            export = exporter.save_export()

        assert exporter.queryset._result_cache is None
        get_for_model.assert_called_once_with(SampleModel, for_concrete_model=False)
        assert export.total == 1

    def test_exporter_mixin_save_export_with_empty_queryset(self, user):
        """An empty queryset still gives the model, also when the exporter sets no model."""
        from django.contrib.contenttypes.models import ContentType
        exporter = ExporterMixin(user=user, recipients=[user])
        exporter.queryset = SampleModel.objects.none()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')

        with patch.object(exporter, 'get_queryset', return_value=exporter.queryset, create=True), \
             patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type) as get_for_model:
            export = exporter.save_export()

        get_for_model.assert_called_once_with(SampleModel, for_concrete_model=False)
        assert export.total == 0

    def test_exporter_mixin_save_export_with_items(self, user):
        """Test saving export with items."""
        from django.http import QueryDict
        from django.contrib.contenttypes.models import ContentType
        exporter = ExporterMixin(user=user, recipients=[user])
        exporter.queryset = SampleModel.objects.all()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        exporter.params = QueryDict('')
        exporter.selected_fields = ['name', 'email']
        exporter.url = '/test/'
        
        # Add get_queryset method that ExporterMixin.save_export() expects
        def get_queryset():
            return exporter.queryset
        exporter.get_queryset = get_queryset

        # Ensure ContentType exists for SampleModel and patch get_for_model to return it
        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')
        
        # Create test model instances
        SampleModel.objects.create(name='Test1', email='test1@example.com')
        SampleModel.objects.create(name='Test2', email='test2@example.com')
        
        with patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type):
            export = exporter.save_export()
        assert export is not None
        assert export.total == 2
        # Check that ExportItems were created
        assert export.items.count() == 2
        # Check that fields are saved
        assert export.fields == ['name', 'email']

    def test_save_export_whistle_notifies_superusers(self, user):
        """With whistle installed, superuser notification runs after export and items are saved."""
        from django.contrib.contenttypes.models import ContentType
        from django.conf import settings as django_settings

        exporter = ExporterMixin(user=user, recipients=[user])
        exporter.queryset = SampleModel.objects.all()
        exporter.export_format = Export.FORMAT_XLSX
        exporter.export_context = Export.CONTEXT_LIST
        exporter.params = QueryDict('')
        exporter.selected_fields = None
        exporter.url = '/test/'

        def get_queryset():
            return exporter.queryset

        exporter.get_queryset = get_queryset

        content_type, _ = ContentType.objects.get_or_create(app_label='outputs', model='samplemodel')
        SampleModel.objects.create(name='Test', email='test@example.com')

        whistle_settings = SimpleNamespace(
            INSTALLED_APPS=list(django_settings.INSTALLED_APPS) + ['whistle'],
        )

        with patch('outputs.mixins.ContentType.objects.get_for_model', return_value=content_type):
            with patch('outputs.mixins.django_settings', whistle_settings):
                with patch.object(ExporterMixin, '_notify_executed_export_superusers') as mock_notify:
                    exporter.save_export()
        mock_notify.assert_called_once()
        export_arg = mock_notify.call_args[0][0]
        assert export_arg.items.count() == 1


class TestExcelExporterMixin:
    """Tests for ExcelExporterMixin."""

    def test_excel_exporter_mixin_write_row(self):
        """Test writing row."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook = Mock()
            mock_worksheet = Mock()
            mock_workbook.add_worksheet.return_value = mock_worksheet
            mock_workbook_ctor.return_value = mock_workbook
            
            class TestExcelExporter(ExcelExporterMixin):
                def get_queryset(self):
                    return SampleModel.objects.none()
                
                def get_worksheet_title(self, index=0):
                    return 'Test'
            
            exporter = TestExcelExporter(user=None, recipients=[])
            field = ('name', 'Name', 20)
            obj = SampleModel(name='Test', email='test@example.com')
            
            exporter.write_row(mock_worksheet, 0, 0, obj, field)
            assert mock_worksheet.write.called

    def test_excel_exporter_mixin_write_header(self):
        """Test writing header."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook = Mock()
            mock_worksheet = Mock()
            mock_workbook.add_worksheet.return_value = mock_worksheet
            mock_workbook_ctor.return_value = mock_workbook
            
            class TestExcelExporter(ExcelExporterMixin):
                def get_queryset(self):
                    return SampleModel.objects.none()
                
                def get_worksheet_title(self, index=0):
                    return 'Test'
                
                @staticmethod
                def selectable_fields():
                    return {'group1': [('name', 'Name', 20)]}
            
            exporter = TestExcelExporter(user=None, recipients=[])
            fields = [('name', 'Name', 20)]
            exporter.write_header(mock_worksheet, fields, [])
            assert mock_worksheet.write.called

    def test_excel_exporter_mixin_get_selected_fields(self):
        """Test selected fields."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook = Mock()
            mock_workbook_ctor.return_value = mock_workbook
            
            class TestExcelExporter(ExcelExporterMixin):
                def get_queryset(self):
                    return SampleModel.objects.all()
                
                def get_worksheet_title(self, index=0):
                    return 'Test'
                
                @staticmethod
                def selectable_fields():
                    return {'group1': [('name', 'Name', 20), ('email', 'Email', 30)]}
            
            exporter = TestExcelExporter(user=None, recipients=[])
            exporter.selected_fields = ['name']
            
            # Create test objects
            SampleModel.objects.create(name='Test', email='test@example.com')
            
            fields, iterative = exporter.get_selected_fields(exporter.get_queryset())
            assert len(fields) == 1
            assert fields[0][0] == 'name'

    def test_excel_exporter_mixin_get_selected_fields_empty_iterative_set(self):
        """Iterative sets must resolve even when no object has a related object."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook_ctor.return_value = Mock()

            exporter = self._iterative_set_exporter()

            SampleModel.objects.create(name='Test', email='test@example.com')

            fields, iterative = exporter.get_selected_fields(exporter.get_queryset())

            assert len(fields) == 1
            assert len(iterative) == 1
            assert iterative[0]['iteration_number'] == 0
            assert iterative[0]['verbose_name'] == 'Sample Related Model'

    def test_excel_exporter_mixin_get_selected_fields_iterative_set(self):
        """Iteration number follows the object with the most related objects."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook_ctor.return_value = Mock()

            exporter = self._iterative_set_exporter()

            SampleModel.objects.create(name='Empty', email='empty@example.com')
            with_relatives = SampleModel.objects.create(name='Full', email='full@example.com')
            SampleRelatedModel.objects.create(sample=with_relatives, label='first')
            SampleRelatedModel.objects.create(sample=with_relatives, label='second')

            fields, iterative = exporter.get_selected_fields(exporter.get_queryset())

            assert iterative[0]['iteration_number'] == 2
            assert iterative[0]['verbose_name'] == 'Sample Related Model'
            assert [field[0] for field in iterative[0]['fields']] == ['label']

    @staticmethod
    def _iterative_set_exporter():
        class TestExcelExporter(ExcelExporterMixin):
            def get_queryset(self):
                return SampleModel.objects.all()

            def get_worksheet_title(self, index=0):
                return 'Test'

            @staticmethod
            def selectable_fields():
                return {'group1': [('name', 'Name', 20), ('email', 'Email', 30)]}

            @staticmethod
            def selectable_iterative_sets():
                return {'samplerelatedmodel_set': {'group1': [('label', 'Label', 20)]}}

        exporter = TestExcelExporter(user=None, recipients=[])
        exporter.selected_fields = ['name', 'label']
        return exporter

    def test_excel_exporter_mixin_get_paginator(self):
        """Test pagination."""
        with patch('xlsxwriter.Workbook') as mock_workbook_ctor:
            mock_workbook = Mock()
            mock_workbook_ctor.return_value = mock_workbook
            
            class TestExcelExporter(ExcelExporterMixin):
                def get_queryset(self):
                    return SampleModel.objects.all()
                
                def get_worksheet_title(self, index=0):
                    return 'Test'
            
            exporter = TestExcelExporter(user=None, recipients=[])
            
            # Create many test objects
            for i in range(10):
                SampleModel.objects.create(name=f'Test{i}', email=f'test{i}@example.com')
            
            with patch('outputs.mixins.settings') as mock_settings:
                mock_settings.NUMBER_OF_THREADS = 4
                paginator = exporter.get_paginator(exporter.get_queryset())
                # Should return paginator when count > NUMBER_OF_THREADS
                assert paginator is not None

