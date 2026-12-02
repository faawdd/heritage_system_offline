from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0042_repair_land_project_document_file_name'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CaretakerPerformanceAssessment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('period', models.DateField(verbose_name='考核月份')),
                ('category_scores', models.JSONField(blank=True, default=dict, verbose_name='分类得分')),
                ('veto_reason', models.TextField(blank=True, default='', verbose_name='一票否决原因')),
                ('review_note', models.TextField(blank=True, default='', verbose_name='考核说明')),
                ('is_final', models.BooleanField(default=False, verbose_name='是否定稿')),
                ('finalized_at', models.DateTimeField(blank=True, null=True, verbose_name='定稿时间')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新时间')),
                ('inspector', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='performance_assessments', to=settings.AUTH_USER_MODEL, verbose_name='看护员')),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviewed_performance_assessments', to=settings.AUTH_USER_MODEL, verbose_name='考核人')),
            ],
            options={
                'verbose_name': '看护员月度绩效考核',
                'verbose_name_plural': '看护员月度绩效考核',
                'ordering': ['-period', 'inspector__username'],
            },
        ),
        migrations.CreateModel(
            name='CaretakerPerformanceEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('period', models.DateField(verbose_name='归属月份')),
                ('event_type', models.CharField(choices=[('reward', '奖励'), ('violation', '违规/处分')], max_length=20, verbose_name='事件类型')),
                ('title', models.CharField(max_length=200, verbose_name='事件名称')),
                ('rule_reference', models.CharField(blank=True, default='', max_length=100, verbose_name='制度条款')),
                ('description', models.TextField(blank=True, default='', verbose_name='事件说明')),
                ('score_delta', models.DecimalField(decimal_places=1, default=0, max_digits=5, verbose_name='考核加减分')),
                ('subsidy_deduction_percent', models.PositiveSmallIntegerField(default=0, verbose_name='补助扣发比例')),
                ('reward_amount', models.DecimalField(decimal_places=2, default=0, max_digits=10, verbose_name='奖励金额')),
                ('occurred_at', models.DateField(verbose_name='发生日期')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='登记时间')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='created_performance_events', to=settings.AUTH_USER_MODEL, verbose_name='登记人')),
                ('inspector', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='performance_events', to=settings.AUTH_USER_MODEL, verbose_name='看护员')),
            ],
            options={
                'verbose_name': '看护员绩效奖惩事件',
                'verbose_name_plural': '看护员绩效奖惩事件',
                'ordering': ['-occurred_at', '-id'],
                'indexes': [models.Index(fields=['period', 'inspector'], name='core_careta_period_ba9bcb_idx')],
            },
        ),
        migrations.AddConstraint(
            model_name='caretakerperformanceassessment',
            constraint=models.UniqueConstraint(fields=('inspector', 'period'), name='uniq_caretaker_performance_period'),
        ),
    ]
