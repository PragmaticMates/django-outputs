"""
Tests for views.
"""
import pytest
from django.core.files.base import ContentFile
from django.urls import reverse

from outputs.models import Export, Scheduler

class TestExportListView:
    """Tests for ExportListView."""

    def test_export_list_view_get(self, client, user_with_perms, export):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:export_list')
        response = client.get(url)
        assert response.status_code == 200

    def test_export_list_view_filtering(self, client, user_with_perms, export):
        """Test filtering."""
        client.force_login(user_with_perms)
        url = reverse('outputs:export_list')
        response = client.get(url, {'status': Export.STATUS_PENDING})
        assert response.status_code == 200

    def test_export_list_view_sorting(self, client, user_with_perms, export):
        """Test sorting."""
        client.force_login(user_with_perms)
        url = reverse('outputs:export_list')
        response = client.get(url, {'sort': '-created'})
        assert response.status_code == 200

    def test_export_list_view_permissions(self, client, user):
        """Test permissions."""
        # User needs list_export permission
        url = reverse('outputs:export_list')
        response = client.get(url)
        # Should redirect to login or show 403
        assert response.status_code in [302, 403]


class TestSchedulerListView:
    """Tests for SchedulerListView."""

    def test_scheduler_list_view_get(self, client, user_with_perms, scheduler):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_list')
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_list_view_filtering(self, client, user_with_perms, scheduler):
        """Test filtering."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_list')
        response = client.get(url, {'is_active': 'True'})
        assert response.status_code == 200

    def test_scheduler_list_view_sorting(self, client, user_with_perms, scheduler):
        """Test sorting."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_list')
        response = client.get(url, {'sort': '-created'})
        assert response.status_code == 200

    def test_scheduler_list_view_permissions(self, client, user):
        """Test permissions."""
        url = reverse('outputs:scheduler_list')
        response = client.get(url)
        assert response.status_code in [302, 403]


class TestSchedulerCreateView:
    """Tests for SchedulerCreateView."""

    def test_scheduler_create_view_get(self, client, user_with_perms, content_type):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_create')
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_create_view_post(self, client, user_with_perms, content_type):
        """Test POST request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_create')
        data = {
            'content_type': content_type.pk,
            'format': Scheduler.FORMAT_XLSX,
            'context': Scheduler.CONTEXT_LIST,
            'routine': Scheduler.ROUTINE_DAILY,
            'is_active': True,
            'language': 'en',
            'recipients': [user_with_perms.pk],
        }
        response = client.post(url, data)
        # Should redirect on success or show form errors
        assert response.status_code in [200, 302]

    def test_scheduler_create_view_from_export(self, client, user_with_perms, export):
        """Test creating from export."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_create_from_export', args=[export.pk])
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_create_view_permissions(self, client, user):
        """Test permissions."""
        url = reverse('outputs:scheduler_create')
        response = client.get(url)
        assert response.status_code in [302, 403]

    def test_scheduler_create_view_initial_data(self, client, user_with_perms, export):
        """Test initial data from export."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_create_from_export', args=[export.pk])
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_create_view_initial_external_emails(self, client, user_with_perms, export):
        """Test initial external emails from export without the snapshot of users' emails."""
        export.emails = [user_with_perms.email, 'external@example.com']
        export.external_emails = ['external@example.com']
        export.save()
        client.force_login(user_with_perms)
        response = client.get(reverse('outputs:scheduler_create_from_export', args=[export.pk]))
        assert response.context_data['form'].initial['external_emails'] == ['external@example.com']


class TestSchedulerUpdateView:
    """Tests for SchedulerUpdateView."""

    def test_scheduler_update_view_get(self, client, user_with_perms, scheduler):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_update', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_update_view_post(self, client, user_with_perms, scheduler):
        """Test POST request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_update', args=[scheduler.pk])
        data = {
            'content_type': scheduler.content_type.pk,
            'format': scheduler.format,
            'context': scheduler.context,
            'routine': Scheduler.ROUTINE_WEEKLY,  # Changed
            'is_active': scheduler.is_active,
            'language': scheduler.language,
            'recipients': [user_with_perms.pk],
        }
        response = client.post(url, data)
        # Should redirect on success or show form errors
        assert response.status_code in [200, 302]

    def test_scheduler_update_view_permissions(self, client, user, scheduler):
        """Test permissions."""
        url = reverse('outputs:scheduler_update', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code in [302, 403]


class TestSchedulerDetailView:
    """Tests for SchedulerDetailView."""

    def test_scheduler_detail_view_get(self, client, user_with_perms, scheduler):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_detail', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_detail_view_permissions(self, client, user, scheduler):
        """Test permissions."""
        url = reverse('outputs:scheduler_detail', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code in [302, 403]


class TestSchedulerDeleteView:
    """Tests for SchedulerDeleteView."""

    def test_scheduler_delete_view_get(self, client, user_with_perms, scheduler):
        """Test GET request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_delete', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code == 200

    def test_scheduler_delete_view_post(self, client, user_with_perms, scheduler):
        """Test POST request."""
        client.force_login(user_with_perms)
        url = reverse('outputs:scheduler_delete', args=[scheduler.pk])
        scheduler_id = scheduler.pk
        response = client.post(url)
        # Should redirect on success
        assert response.status_code == 302
        # Check that scheduler is deleted
        assert not Scheduler.objects.filter(pk=scheduler_id).exists()

    def test_scheduler_delete_view_permissions(self, client, user, scheduler):
        """Test permissions."""
        url = reverse('outputs:scheduler_delete', args=[scheduler.pk])
        response = client.get(url)
        assert response.status_code in [302, 403]


class TestExportDownloadView:
    """The saved file goes only to the people the export belongs to."""

    @pytest.fixture
    def saved_export(self, mock_storage, export):
        # mock_storage first: the export caches its file, with the storage, when it is saved
        export.file.save('test.xlsx', ContentFile(b'test content'))
        return export

    def get(self, client, export, user=None):
        if user:
            client.force_login(user)
        return client.get(reverse('outputs:export_download', args=(export.pk,)))

    def test_the_creator_downloads_the_file(self, client, saved_export):
        response = self.get(client, saved_export, saved_export.creator)

        assert response.status_code == 200
        assert b''.join(response.streaming_content) == b'test content'
        assert 'attachment; filename="test.xlsx"' in response['Content-Disposition']

    def test_a_recipient_downloads_the_file(self, client, saved_export, other_user):
        saved_export.recipients.add(other_user)

        assert self.get(client, saved_export, other_user).status_code == 200

    def test_a_superuser_downloads_the_file(self, client, saved_export, superuser):
        assert self.get(client, saved_export, superuser).status_code == 200

    def test_somebody_else_gets_not_found(self, client, saved_export, other_user):
        assert self.get(client, saved_export, other_user).status_code == 404

    def test_an_inactive_creator_gets_not_found(self, client, saved_export):
        saved_export.creator.is_active = False
        saved_export.creator.save()

        assert self.get(client, saved_export, saved_export.creator).status_code in (302, 404)

    def test_an_anonymous_visitor_is_sent_to_log_in(self, client, saved_export):
        response = self.get(client, saved_export)

        assert response.status_code == 302
        assert 'next=' in response['Location']

    def test_an_export_without_a_file_is_not_found(self, client, export):
        assert self.get(client, export, export.creator).status_code == 404

    def test_a_missing_file_is_not_found(self, client, saved_export, mock_storage):
        mock_storage.delete(saved_export.file.name)

        assert self.get(client, saved_export, saved_export.creator).status_code == 404

