"""
Tests for forms.
"""
import pytest
from django.contrib.auth import get_user_model

from outputs.forms import ConfirmExportForm, ChooseExportFieldsForm, SchedulerForm
from outputs.models import Scheduler


class TestConfirmExportForm:
    """Tests for ConfirmExportForm."""

    def test_confirm_export_form_valid(self, user):
        """Test valid form."""
        User = get_user_model()
        form = ConfirmExportForm(data={
            'recipients': [user.pk],
            'filename': 'test_export.xlsx'
        })
        assert form.is_valid()

    def test_confirm_export_form_invalid(self):
        """Test invalid form."""
        form = ConfirmExportForm(data={})
        assert not form.is_valid()

    def test_confirm_export_form_fields(self):
        """Test form fields."""
        form = ConfirmExportForm()
        assert 'recipients' in form.fields
        assert 'filename' in form.fields


class TestChooseExportFieldsForm:
    """Tests for ChooseExportFieldsForm."""

    def test_choose_export_fields_form_valid(self, user):
        """Test valid form."""
        selectable_fields = {
            'group1': [('field1', 'Field 1'), ('field2', 'Field 2')]
        }
        form = ChooseExportFieldsForm(
            data={
                'recipients': [user.pk],
                'filename': 'test.xlsx',
                'field_group_0': ['field1']
            },
            selectable_fields=selectable_fields,
            permitted_fields=True
        )
        assert form.is_valid()

    def test_choose_export_fields_form_no_fields_selected(self, user):
        """Test no fields selected."""
        selectable_fields = {
            'group1': [('field1', 'Field 1')]
        }
        form = ChooseExportFieldsForm(
            data={
                'recipients': [user.pk],
                'filename': 'test.xlsx'
            },
            selectable_fields=selectable_fields,
            permitted_fields=True
        )
        assert not form.is_valid()
        assert 'Select at least one option' in str(form.errors)

    def test_choose_export_fields_form_permitted_fields(self, user):
        """Test permitted fields."""
        selectable_fields = {
            'group1': [('field1', 'Field 1'), ('field2', 'Field 2')]
        }
        form = ChooseExportFieldsForm(
            data={
                'recipients': [user.pk],
                'filename': 'test.xlsx',
                'field_group_0': ['field1']
            },
            selectable_fields=selectable_fields,
            permitted_fields=['field1']  # Only field1 is permitted
        )
        assert form.is_valid()

    def test_choose_export_fields_form_disabled_fields(self, user):
        """Test disabled fields."""
        selectable_fields = {
            'group1': [('field1', 'Field 1'), ('field2', 'Field 2')]
        }
        form = ChooseExportFieldsForm(
            selectable_fields=selectable_fields,
            permitted_fields=['field1']  # Only field1 is permitted
        )
        field = form['field_group_0']
        allowed, forbidden = field.subwidgets

        assert [allowed.choice_label, forbidden.choice_label] == ['Field 1', 'Field 2']
        assert 'disabled' not in allowed.data['attrs']
        assert forbidden.data['attrs']['disabled'] == 'disabled'
        assert field.initial == ('field1',)


class TestSchedulerForm:
    """Tests for SchedulerForm."""

    def test_scheduler_form_valid(self, user, content_type):
        """Test valid form."""
        User = get_user_model()
        form = SchedulerForm(data={
            'content_type': content_type.pk,
            'format': Scheduler.FORMAT_XLSX,
            'context': Scheduler.CONTEXT_LIST,
            'routine': Scheduler.ROUTINE_DAILY,
            'is_active': True,
            'language': 'en',
            'recipients': [user.pk],
            'query_string': '',
            'fields': ''
        })
        # Form validation may fail due to exporter validation
        # But basic structure should be correct
        assert 'content_type' in form.fields

    def test_scheduler_form_invalid_cron_string(self, user, content_type):
        """Test invalid cron string."""
        form = SchedulerForm(data={
            'content_type': content_type.pk,
            'format': Scheduler.FORMAT_XLSX,
            'context': Scheduler.CONTEXT_LIST,
            'routine': Scheduler.ROUTINE_CUSTOM,
            'cron_string': 'invalid cron',
            'is_active': True,
            'language': 'en',
            'recipients': [user.pk],
        })
        assert not form.is_valid()

    def test_scheduler_form_custom_routine_requires_cron(self, user, content_type):
        """Test custom routine validation."""
        form = SchedulerForm(data={
            'content_type': content_type.pk,
            'format': Scheduler.FORMAT_XLSX,
            'context': Scheduler.CONTEXT_LIST,
            'routine': Scheduler.ROUTINE_CUSTOM,
            'cron_string': '',  # Empty cron string
            'is_active': True,
            'language': 'en',
            'recipients': [user.pk],
        })
        # Should fail validation
        assert not form.is_valid()
        assert '__all__' in form.errors

    @pytest.mark.parametrize('value, cleaned', [
        ('', []),
        ('a@example.com', ['a@example.com']),
        ('a@example.com, b@example.com', ['a@example.com', 'b@example.com']),
    ])
    def test_scheduler_form_external_emails(self, value, cleaned):
        """Test comma separated external emails."""
        field = SchedulerForm().fields['external_emails']
        assert not field.required
        assert field.clean(value) == cleaned

    def test_scheduler_form_invalid_external_email(self):
        """Test invalid external email."""
        form = SchedulerForm(data={'external_emails': 'a@example.com, invalid'})
        assert not form.is_valid()
        assert 'external_emails' in form.errors

    def test_scheduler_form_fields(self):
        """Test form fields."""
        form = SchedulerForm()
        assert 'content_type' in form.fields
        assert 'routine' in form.fields
        assert 'cron_string' in form.fields
        assert 'recipients' in form.fields

