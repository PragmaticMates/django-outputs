import outputs.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('outputs', '0026_verbose_names_options_index_names'),
    ]

    operations = [
        migrations.AddField(
            model_name='export',
            name='file',
            field=models.FileField(blank=True, max_length=1024, storage=outputs.models.get_export_storage,
                                   upload_to=outputs.models.export_file_path, verbose_name='file'),
        ),
    ]
