import json
import io
import os
import uuid
import zipfile
import csv
import re
import logging
from datetime import timedelta, datetime
from urllib.parse import quote

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Q, Count
from django.http import HttpResponse
from django.contrib.auth.models import User
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.gzip import gzip_page
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core import views as legacy_views
from core import spatial_jobs
from core.models import HeritagePhoto, HeritageSite, HeritageTwoLineFile, ImmovableHeritage, InspectionRecord, KmlUploadRecord, LandUseProjectApproval, ProjectAudit, ReportRecord
from core.permission_decorators import can_modify_basic_heritage_data, can_modify_core_data, is_management_admin
from core.permissions.api_permissions import IsManagementAdmin
from core.services import data_sync
from core.services import local_storage
from core.services import performance_service
from core.services import offline_tiles
from core.services import sipu_display
from core.services.heritage_registry import sync_registration, sync_site_to_registration
from core.services.heritage_service import (
    get_heritage_detail_payload,
    get_heritage_map_page,
    get_heritage_map_points,
    get_heritage_stats_meta,
)
from core.services.system_service import collection_region_defaults, get_system_version_payload
from core.services.two_line_file import normalize_boundary_rings, parse_body_boundary_file, parse_two_line_file
from core.ovkml_converter import build_csv_outputs, parse_kml_or_kmz
from core.services.report_service import create_report, get_completed_period_bounds, render_report_html

logger = logging.getLogger(__name__)


def _build_inspection_photo_url(photo_field, request) -> str:
    if not photo_field:
        return ''

    photo_path = str(getattr(photo_field, 'url', photo_field) or '').strip()
    if not photo_path:
        return ''
    if photo_path.startswith('http://') or photo_path.startswith('https://'):
        return photo_path
    return request.build_absolute_uri(photo_path)


class HealthAPIView(APIView):
    permission_classes = []
    authentication_classes = []

    def get(self, request):
        return Response({'status': 'ok'})


class OfflineTileCatalogAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        return Response({'success': True, 'rows': offline_tiles.list_tile_sets()})

    def post(self, request):
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return Response({'success': False, 'message': '请选择 MBTiles 或 XYZ/TMS ZIP 文件'}, status=400)
        try:
            row = offline_tiles.import_tile_set(
                uploaded_file,
                request.data.get('name', ''),
                request.data.get('scheme', 'xyz'),
            )
        except (ValidationError, OSError) as exc:
            message = exc.messages[0] if isinstance(exc, ValidationError) and exc.messages else str(exc)
            return Response({'success': False, 'message': message}, status=400)
        return Response({'success': True, 'data': row}, status=201)


class OfflineTileCatalogDetailAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def delete(self, request, tile_id):
        if not offline_tiles.delete_tile_set(tile_id):
            return Response({'success': False, 'message': '瓦片集不存在'}, status=404)
        return Response({'success': True, 'message': '瓦片集已删除'})


class OfflineTileDataAPIView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request, tile_id, zoom, column, row):
        token_value = request.query_params.get('access_token', '')
        try:
            token = AccessToken(token_value)
            user_id = token.get('user_id')
        except (InvalidToken, TokenError):
            return HttpResponse(status=404)

        user = User.objects.filter(pk=user_id, is_active=True).first()
        if not user or not is_management_admin(user):
            return HttpResponse(status=404)

        tile = offline_tiles.read_tile(tile_id, zoom, column, row)
        if not tile:
            return HttpResponse(status=404)
        content, image_format = tile
        content_type = 'image/jpeg' if image_format in {'jpg', 'jpeg'} else f'image/{image_format}'
        response = HttpResponse(content, content_type=content_type)
        response['Cache-Control'] = 'private, max-age=86400'
        response['X-Content-Type-Options'] = 'nosniff'
        return response


class SystemVersionAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        payload = get_system_version_payload()
        return Response({'success': True, 'data': payload})


class LocalStorageStatusAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        return Response({'success': True, 'data': local_storage.get_storage_status()})


class SystemAboutAPIView(APIView):
    """关于页面：所有登录用户可见的系统名称与开源协议（版本号由前端构建时注入）。"""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        payload = get_system_version_payload()
        return Response({
            'success': True,
            'data': {
                'system_name': payload['system_name'],
                'license': 'Apache License 2.0',
                'license_url': 'https://www.apache.org/licenses/LICENSE-2.0',
            },
        })


class SipuBoundaryImportStartAPIView(APIView):
    """系统管理-数据管理：四普系统文物数据全量导入，按用户提供的四普 Cookie 创建后台任务（立即返回，避免网关超时）。"""

    permission_classes = [IsManagementAdmin]

    def post(self, request):
        from core.services import sipu_import

        cookie = (request.data.get('cookie') or '').strip()
        if not cookie:
            return Response({'success': False, 'message': '请先填写四普系统的 Cookie。'}, status=400)

        scope = (request.data.get('scope') or 'missing').strip()
        if scope not in {'missing', 'all'}:
            scope = 'missing'
        file_mode = (request.data.get('file_mode') or 'cover').strip()
        if file_mode not in sipu_import.FILE_MODES:
            file_mode = 'cover'
        category = (request.data.get('category') or '').strip()
        if category not in sipu_import.CATEGORY_MAP:
            category = ''
        region_code = re.sub(r'\D', '', str(request.data.get('region_code') or ''))[:6]
        modules = request.data.get('modules')
        modules = sipu_import.normalize_modules(modules if isinstance(modules, list) else None)
        if not modules:
            return Response({'success': False, 'message': '请至少选择一类导入内容。'}, status=400)

        def _parse_int(key, default, min_value, max_value):
            try:
                value = int(request.data.get(key) or default)
            except (TypeError, ValueError):
                value = default
            return max(min_value, min(max_value, value))

        options = {
            'scope': scope,
            'file_mode': file_mode,
            'category': category,
            'region_code': region_code,
            'modules': modules,
            'sync_sites': bool(request.data.get('sync_sites', True)),
            'limit': _parse_int('limit', 0, 0, 100000),
            'page_size': _parse_int('page_size', 90, 1, 90),
            'max_workers': _parse_int('max_workers', 6, 1, 16),
        }

        try:
            job_id = sipu_import.start_import_job(request.user, cookie, options)
        except Exception:
            logger.exception('创建四普文物数据导入任务失败')
            return Response({'success': False, 'message': '创建导入任务失败，请稍后重试'}, status=500)

        return Response({'success': True, 'data': {'job_id': str(job_id)}})


class SipuBoundaryImportStatusAPIView(APIView):
    """查询四普数据导入任务进度，供前端轮询展示进度条与各类数据导入统计。"""

    permission_classes = [IsManagementAdmin]

    def get(self, request, job_id):
        from core.services import sipu_import

        status_payload = sipu_import.get_job_status(job_id)
        if not status_payload:
            return Response({'success': False, 'message': '任务不存在'}, status=404)
        return Response({'success': True, 'data': status_payload})


class DataSyncOptionsAPIView(APIView):
    """在线/离线数据同步：返回可同步数据集及当前记录数。"""

    permission_classes = [IsManagementAdmin]

    def get(self, request):
        return Response({
            'success': True,
            'data': {
                'datasets': data_sync.get_dataset_overview(),
                'default_datasets': data_sync.DEFAULT_DATASETS,
                'package_version': data_sync.PACKAGE_VERSION,
                'system_version': get_system_version_payload().get('version', ''),
            },
        })


class DataSyncExportAPIView(APIView):
    """在线/离线数据同步：导出 ZIP 数据包。"""

    permission_classes = [IsManagementAdmin]

    def post(self, request):
        datasets = request.data.getlist('datasets') if hasattr(request.data, 'getlist') else request.data.get('datasets')
        include_media = str(request.data.get('include_media', '1')).lower() not in {'0', 'false', 'no', 'off'}

        try:
            filename, content = data_sync.build_export_package(datasets, include_media=include_media)
        except data_sync.DataSyncError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)
        except Exception:
            logger.exception('导出同步数据包失败')
            return Response({'success': False, 'message': '导出数据包失败，请稍后重试'}, status=500)

        response = HttpResponse(content, content_type='application/zip')
        response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename, safe='')}"
        return response


class DataSyncImportAPIView(APIView):
    """在线/离线数据同步：导入 ZIP 数据包。"""

    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get('package')
        if not upload:
            return Response({'success': False, 'message': '请先选择要导入的 ZIP 数据包。'}, status=400)
        if not (upload.name or '').lower().endswith('.zip'):
            return Response({'success': False, 'message': '仅支持导入 .zip 格式的同步数据包。'}, status=400)

        datasets = request.data.getlist('datasets') if hasattr(request.data, 'getlist') else request.data.get('datasets')
        mode = (request.data.get('mode') or data_sync.IMPORT_MODE_MERGE).strip()
        import_media = str(request.data.get('import_media', '1')).lower() not in {'0', 'false', 'no', 'off'}

        try:
            report = data_sync.apply_import_package(upload, datasets=datasets, mode=mode, import_media=import_media)
        except data_sync.DataSyncError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)
        except Exception:
            logger.exception('导入同步数据包失败')
            return Response({'success': False, 'message': '导入数据包失败，请检查数据包是否完整'}, status=500)

        message = (
            f"导入完成：写入 {report['imported_count']} 条记录"
            f"，跳过 {report['skipped_count']} 条，附件 {report['media_count']} 个。"
        )
        return Response({'success': True, 'message': message, 'data': report})


class DashboardOverviewAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        today = timezone.localdate()
        today_inspections = InspectionRecord.objects.filter(inspect_time__date=today).count()
        abnormal_inspections = InspectionRecord.objects.filter(is_normal=False).count()
        heritage_total = HeritageSite.objects.count()

        # 近7天巡查趋势（含异常数量）。
        start_date = today - timedelta(days=6)
        total_by_day = {
            item['inspect_time__date']: item['count']
            for item in InspectionRecord.objects.filter(inspect_time__date__range=[start_date, today])
            .values('inspect_time__date')
            .annotate(count=Count('id'))
        }
        abnormal_by_day = {
            item['inspect_time__date']: item['count']
            for item in InspectionRecord.objects.filter(is_normal=False, inspect_time__date__range=[start_date, today])
            .values('inspect_time__date')
            .annotate(count=Count('id'))
        }

        inspection_trend_7d = []
        for i in range(7):
            current = start_date + timedelta(days=i)
            inspection_trend_7d.append(
                {
                    'date': current.isoformat(),
                    'label': current.strftime('%m-%d'),
                    'total_count': total_by_day.get(current, 0),
                    'abnormal_count': abnormal_by_day.get(current, 0),
                }
            )

        # 2.0流程：处于审批/流转中的项目视为“待审批项目”。
        pending_project_count = LandUseProjectApproval.objects.filter(
            status__in=[
                LandUseProjectApproval.STATUS_CITY_REVIEWING,
                LandUseProjectApproval.STATUS_ARCHAEOLOGY,
                LandUseProjectApproval.STATUS_REPLY_RECEIVED,
            ]
        ).count()

        # 兼容历史数据：若新流程尚未启用，则回退到旧ProjectAudit待审统计。
        if pending_project_count == 0:
            pending_project_count = ProjectAudit.objects.filter(status='Pending').count()

        # 项目审批漏斗（按新流程状态）。
        project_status_count_map = {
            item['status']: item['count']
            for item in LandUseProjectApproval.objects.values('status').annotate(count=Count('id'))
        }
        project_funnel = [
            {
                'status': status,
                'label': label,
                'count': project_status_count_map.get(status, 0),
            }
            for status, label in LandUseProjectApproval.STATUS_CHOICES
        ]

        # 兼容老数据：新流程为空时用旧项目状态提供最小漏斗。
        if sum(item['count'] for item in project_funnel) == 0:
            legacy_status_map = {
                item['status']: item['count']
                for item in ProjectAudit.objects.values('status').annotate(count=Count('id'))
            }
            project_funnel = [
                {'status': 'Pending', 'label': '待审', 'count': legacy_status_map.get('Pending', 0)},
                {'status': 'Pass', 'label': '通过', 'count': legacy_status_map.get('Pass', 0)},
                {'status': 'Reject', 'label': '驳回', 'count': legacy_status_map.get('Reject', 0)},
            ]

        abnormal_inspection_points = []
        abnormal_qs = (
            InspectionRecord.objects.select_related('site')
            .filter(is_normal=False, longitude__isnull=False, latitude__isnull=False)
            .order_by('-inspect_time')[:600]
        )
        for item in abnormal_qs:
            try:
                lon = float(item.longitude)
                lat = float(item.latitude)
            except (TypeError, ValueError):
                continue
            abnormal_inspection_points.append(
                {
                    'id': item.id,
                    'site_id': item.site_id,
                    'site_name': item.site.name if item.site else '-',
                    'longitude': lon,
                    'latitude': lat,
                    'inspect_time': item.inspect_time.strftime('%Y-%m-%d %H:%M'),
                    'issue_details': item.issue_details or '',
                }
            )

        return Response(
            {
                'success': True,
                'data': {
                    'pending_project_count': pending_project_count,
                    'today_inspection_count': today_inspections,
                    'heritage_total_count': heritage_total,
                    'risk_warning_count': abnormal_inspections,
                    'inspection_trend_7d': inspection_trend_7d,
                    'project_funnel': project_funnel,
                    'abnormal_inspection_points': abnormal_inspection_points,
                },
            }
        )


@method_decorator(gzip_page, name='dispatch')
class HeritageMapPointsAPIView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        kind = request.query_params.get('view')
        if kind is not None:
            cursor = request.query_params.get('cursor', '0')
            if kind not in ('points', 'body', 'geometry') or not cursor.isdecimal() or len(cursor) > 18:
                return Response({'success': False, 'message': '地图数据分页参数无效'}, status=400)
            rows, next_cursor = get_heritage_map_page(int(cursor), kind)
        else:
            rows, next_cursor = get_heritage_map_points(), None
        if kind in (None, 'points'):
            for row in rows:
                row['preview_url'] = legacy_views.build_heritage_preview_entry_url(
                    request.user, row.get('registration_id') or row['id'])
        result = {'success': True, 'rows': rows}
        if kind is not None:
            result['next_cursor'] = next_cursor
        return Response(result)


class HeritageStatsMetaAPIView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        data = get_heritage_stats_meta()
        return Response({'success': True, 'data': data})


class HeritageDetailAPIView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, site_id):
        payload = get_heritage_detail_payload(site_id)
        if not payload:
            return Response({'success': False, 'message': '文物不存在'}, status=404)
        return Response({'success': True, 'data': payload})


class HeritageSiteManageListAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        category = (request.GET.get('category') or '').strip()
        level = (request.GET.get('level') or '').strip()
        page = max(int(request.GET.get('page', 1) or 1), 1)
        page_size = min(max(int(request.GET.get('page_size', 20) or 20), 1), 200)

        queryset = HeritageSite.objects.select_related('two_line_file', 'registration').order_by('id')

        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(sip_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
                | Q(description__icontains=keyword)
            )

        if category:
            queryset = queryset.filter(category=category)
        if level:
            queryset = queryset.filter(level=level)

        total = queryset.count()
        offset = (page - 1) * page_size
        page_items = list(queryset[offset: offset + page_size])
        rows = [
            {
                'id': item.id,
                'name': item.name,
                'registration_id': item.registration_id,
                'preview_url': legacy_views.build_heritage_preview_entry_url(
                    request.user, item.registration_id or item.id),
                'sip_code': item.sip_code,
                'category': item.category,
                'category_label': item.get_category_display(),
                'level': item.level,
                'level_label': item.get_level_display(),
                'address': item.address,
                'longitude': item.longitude,
                'latitude': item.latitude,
                'manager': item.manager,
                'description': item.description,
                'protection_zone': item.protection_zone,
                'body_boundary': item.body_boundary,
                'control_zone': item.control_zone,
                'two_line_file': self._two_line_file_payload(item),
            }
            for item in page_items
        ]

        return Response(
            {
                'success': True,
                'rows': rows,
                'meta': {
                    'category_choices': [{'value': code, 'label': label} for code, label in HeritageSite.CATEGORY_CHOICES],
                    'level_choices': [{'value': code, 'label': label} for code, label in HeritageSite.LEVEL_CHOICES],
                },
                'pagination': {
                    'page': page,
                    'page_size': page_size,
                    'total': total,
                },
            }
        )

    @staticmethod
    def _two_line_file_payload(site):
        item = getattr(site, 'two_line_file', None)
        if item is None:
            return None
        return {
            'name': item.original_name,
            'uploaded_at': item.uploaded_at.strftime('%Y-%m-%d %H:%M'),
            'url': item.source_file.url if item.source_file else '',
        }


class HeritageSiteManageDetailAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def patch(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)

        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)

        if 'name' in request.data:
            site.name = (request.data.get('name') or '').strip()
        if not site.name:
            return Response({'success': False, 'message': '文物名称不能为空'}, status=400)

        if 'sip_code' in request.data:
            site.sip_code = (request.data.get('sip_code') or '').strip()
        if not site.sip_code:
            return Response({'success': False, 'message': '四普编号不能为空'}, status=400)

        if 'category' in request.data:
            category = (request.data.get('category') or '').strip()
            category_values = {value for value, _label in HeritageSite.CATEGORY_CHOICES}
            if category not in category_values:
                return Response({'success': False, 'message': '文物类别非法'}, status=400)
            site.category = category

        if 'level' in request.data:
            level = (request.data.get('level') or '').strip()
            level_values = {value for value, _label in HeritageSite.LEVEL_CHOICES}
            if level not in level_values:
                return Response({'success': False, 'message': '保护级别非法'}, status=400)
            site.level = level

        text_fields = ['address', 'manager', 'description', 'protection_zone', 'control_zone']
        for field in text_fields:
            if field in request.data:
                setattr(site, field, (request.data.get(field) or '').strip())

        if 'body_boundary' in request.data:
            try:
                rings = normalize_boundary_rings(request.data.get('body_boundary'))
            except ValueError as exc:
                return Response({'success': False, 'message': f'本体范围坐标无效：{exc}'}, status=400)
            site.body_boundary = json.dumps(rings, ensure_ascii=False) if rings else ''

        if 'longitude' in request.data:
            try:
                site.longitude = float(request.data.get('longitude'))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '经度格式非法'}, status=400)

        if 'latitude' in request.data:
            try:
                site.latitude = float(request.data.get('latitude'))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '纬度格式非法'}, status=400)

        if site.longitude is None or site.latitude is None:
            return Response({'success': False, 'message': '经纬度不能为空'}, status=400)

        try:
            with transaction.atomic():
                site.save()
                sync_site_to_registration(site)
        except Exception as exc:
            logger.exception('保存文物点及完整登记档案失败: site_id=%s', site_id)
            return Response({'success': False, 'message': f'保存失败: {exc}'}, status=400)

        return Response({'success': True, 'message': '文物档案已更新'})


class HeritageTwoLineFileAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    @staticmethod
    def _get_site(site_id):
        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return None
        return site

    def get(self, request, site_id):
        site = self._get_site(site_id)
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)
        item = getattr(site, 'two_line_file', None)
        if not item:
            return Response({'success': True, 'data': None})
        return Response({
            'success': True,
            'data': {
                'name': item.original_name,
                'uploaded_at': item.uploaded_at.strftime('%Y-%m-%d %H:%M'),
                'url': item.source_file.url if item.source_file else '',
            },
        })

    def post(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)
        site = self._get_site(site_id)
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)

        upload = request.FILES.get('file')
        if not upload:
            return Response({'success': False, 'message': '请选择两线文件'}, status=400)
        if upload.size > 50 * 1024 * 1024:
            return Response({'success': False, 'message': '两线文件不能超过 50 MB'}, status=400)
        content = upload.read()
        filename = os.path.basename(upload.name or 'two_line.kml')
        try:
            zones, counts = parse_two_line_file(content, filename, request.data.get('zone_type', 'auto'))
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)

        old_record = HeritageTwoLineFile.objects.filter(site=site).first()
        old_path = old_record.source_file.name if old_record and old_record.source_file else ''
        new_path = ''
        try:
            with transaction.atomic():
                record = old_record or HeritageTwoLineFile(site=site)
                record.original_name = filename[:255]
                record.source_file.save(filename, ContentFile(content), save=False)
                new_path = record.source_file.name
                record.save()
                site.protection_zone = json.dumps(zones['protection'], ensure_ascii=False) if zones['protection'] else ''
                site.control_zone = json.dumps(zones['control'], ensure_ascii=False) if zones['control'] else ''
                site.save(update_fields=['protection_zone', 'control_zone'])
        except Exception as exc:
            if new_path:
                default_storage.delete(new_path)
            logger.exception('保存文物两线源文件失败: site_id=%s', site_id)
            return Response({'success': False, 'message': f'保存两线文件失败: {exc}'}, status=400)

        if old_path and old_path != new_path:
            default_storage.delete(old_path)
        return Response({
            'success': True,
            'message': '两线文件已上传并替换',
            'data': {
                'name': filename,
                'uploaded_at': record.uploaded_at.strftime('%Y-%m-%d %H:%M'),
                'url': record.source_file.url if record.source_file else '',
                'protection_count': counts['protection'],
                'control_count': counts['control'],
                'protection_zone': zones['protection'],
                'control_zone': zones['control'],
            },
        })

    def put(self, request, site_id):
        return self.post(request, site_id)

    def delete(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)
        site = self._get_site(site_id)
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)
        record = HeritageTwoLineFile.objects.filter(site=site).first()
        if not record:
            return Response({'success': False, 'message': '该文物点没有已上传的两线文件'}, status=404)

        source_path = record.source_file.name if record.source_file else ''
        with transaction.atomic():
            site.protection_zone = ''
            site.control_zone = ''
            site.save(update_fields=['protection_zone', 'control_zone'])
            record.delete()
        if source_path:
            default_storage.delete(source_path)
        return Response({
            'success': True,
            'message': '两线文件及其坐标已删除',
            'data': {'protection_zone': [], 'control_zone': []},
        })


class HeritageBodyBoundaryAPIView(APIView):
    """单个文物点本体保护范围坐标：读取 / 上传矢量文件或提交坐标 / 清空。"""
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @staticmethod
    def _rings(site):
        try:
            value = json.loads(site.body_boundary) if site.body_boundary else []
        except ValueError:
            return []
        return value if isinstance(value, list) else []

    def get(self, request, site_id):
        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)
        return Response({'success': True, 'data': {'body_boundary': self._rings(site)}})

    def post(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)
        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)

        upload = request.FILES.get('file')
        try:
            if upload:
                rings = parse_body_boundary_file(upload.read(), upload.name or '')
            else:
                rings = normalize_boundary_rings(request.data.get('body_boundary'))
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)
        except Exception:
            logger.exception('解析本体范围文件失败: site_id=%s', site_id)
            return Response({'success': False, 'message': '文件解析失败'}, status=400)

        site.body_boundary = json.dumps(rings, ensure_ascii=False) if rings else ''
        site.save(update_fields=['body_boundary'])
        return Response({
            'success': True,
            'message': '本体范围坐标已更新' if rings else '本体范围坐标已清空',
            'data': {'body_boundary': rings, 'ring_count': len(rings)},
        })

    def put(self, request, site_id):
        return self.post(request, site_id)

    def delete(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)
        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)
        site.body_boundary = ''
        site.save(update_fields=['body_boundary'])
        return Response({'success': True, 'message': '本体范围坐标已清空', 'data': {'body_boundary': []}})


class HeritageSiteManageImportAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def _read_rows(self, upload_file):
        content = upload_file.read()
        text = ''
        for encoding in ('utf-8-sig', 'gbk', 'utf-8'):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            return []

        reader = csv.DictReader(io.StringIO(text))
        return list(reader)

    def _parse_coord(self, raw_value):
        value = (raw_value or '').strip()
        if not value:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def post(self, request):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止导入'}, status=403)

        upload_file = request.FILES.get('file')
        if not upload_file:
            return Response({'success': False, 'message': '请上传CSV文件'}, status=400)

        rows = self._read_rows(upload_file)
        if not rows:
            return Response({'success': False, 'message': 'CSV内容为空或编码不支持'}, status=400)

        category_map = {label: value for value, label in HeritageSite.CATEGORY_CHOICES}
        level_map = {label: value for value, label in HeritageSite.LEVEL_CHOICES}

        created_count = 0
        updated_count = 0
        skipped_rows = []

        for index, row in enumerate(rows, start=2):
            sip_code = (row.get('四普编号') or row.get('sip_code') or '').strip()
            name = (row.get('文物名称') or row.get('name') or '').strip()
            address = (row.get('详细地址') or row.get('address') or '').strip()
            manager = (row.get('管理单位') or row.get('manager') or '').strip()
            description = (row.get('现状描述') or row.get('description') or '').strip()
            if not sip_code:
                skipped_rows.append({'line': index, 'reason': '缺少四普编号'})
                continue
            if not name:
                skipped_rows.append({'line': index, 'reason': '缺少文物名称'})
                continue
            if not address:
                skipped_rows.append({'line': index, 'reason': '缺少详细地址'})
                continue
            if not manager:
                skipped_rows.append({'line': index, 'reason': '缺少管理单位'})
                continue

            category_raw = (row.get('文物类别') or row.get('category') or '').strip()
            level_raw = (row.get('保护级别') or row.get('level') or '').strip()
            category = category_map.get(category_raw, category_raw)
            level = level_map.get(level_raw, level_raw)

            valid_categories = {value for value, _label in HeritageSite.CATEGORY_CHOICES}
            valid_levels = {value for value, _label in HeritageSite.LEVEL_CHOICES}
            if category not in valid_categories:
                skipped_rows.append({'line': index, 'reason': f'文物类别非法: {category_raw}'})
                continue
            if level not in valid_levels:
                skipped_rows.append({'line': index, 'reason': f'保护级别非法: {level_raw}'})
                continue

            longitude = self._parse_coord(row.get('经度') or row.get('longitude'))
            latitude = self._parse_coord(row.get('纬度') or row.get('latitude'))
            if longitude is None or latitude is None:
                skipped_rows.append({'line': index, 'reason': '经纬度格式非法'})
                continue

            payload = {
                'name': name,
                'category': category,
                'level': level,
                'address': address,
                'longitude': longitude,
                'latitude': latitude,
                'manager': manager,
                'description': description,
                'protection_zone': (row.get('保护范围坐标') or row.get('protection_zone') or '').strip(),
                'control_zone': (row.get('建设控制地带坐标') or row.get('control_zone') or '').strip(),
            }

            _, created = HeritageSite.objects.update_or_create(sip_code=sip_code, defaults=payload)
            if created:
                created_count += 1
            else:
                updated_count += 1

        return Response(
            {
                'success': True,
                'message': '导入完成',
                'data': {
                    'created_count': created_count,
                    'updated_count': updated_count,
                    'skipped_count': len(skipped_rows),
                    'skipped_rows': skipped_rows[:200],
                },
            }
        )


class HeritageSiteManageExportAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        category = (request.GET.get('category') or '').strip()
        level = (request.GET.get('level') or '').strip()

        queryset = HeritageSite.objects.all().order_by('id')
        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(sip_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
                | Q(description__icontains=keyword)
            )
        if category:
            queryset = queryset.filter(category=category)
        if level:
            queryset = queryset.filter(level=level)

        filename = f'不可移动文物档案_{timezone.localdate().isoformat()}.csv'
        response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            '文物名称',
            '四普编号',
            '文物类别',
            '保护级别',
            '详细地址',
            '经度',
            '纬度',
            '管理单位',
            '保护范围坐标',
            '建设控制地带坐标',
            '现状描述',
        ])

        for item in queryset:
            writer.writerow([
                item.name,
                item.sip_code,
                item.get_category_display(),
                item.get_level_display(),
                item.address,
                item.longitude,
                item.latitude,
                item.manager,
                item.protection_zone or '',
                item.control_zone or '',
                item.description or '',
            ])

        return response


class HeritageSiteCoordinateExportAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        category = (request.GET.get('category') or '').strip()
        level = (request.GET.get('level') or '').strip()
        mode = (request.GET.get('mode') or 'point').strip()
        scope = (request.GET.get('scope') or 'selected').strip()

        if mode not in {'point', 'boundary'}:
            return Response({'success': False, 'message': '坐标导出模式非法'}, status=400)
        if scope not in {'selected', 'all'}:
            return Response({'success': False, 'message': '导出范围非法'}, status=400)

        queryset = HeritageSite.objects.all().order_by('id')
        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(sip_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
                | Q(description__icontains=keyword)
            )
        if category:
            queryset = queryset.filter(category=category)
        if level:
            queryset = queryset.filter(level=level)

        if scope == 'selected':
            raw_ids = (request.GET.get('ids') or '').split(',')
            ids = [int(value) for value in raw_ids if value.strip().isdigit()]
            if not ids:
                return Response({'success': False, 'message': '请先选择文物点'}, status=400)
            queryset = queryset.filter(id__in=ids)

        sites = list(queryset)
        if mode == 'point':
            return legacy_views._build_heritage_points_kmz(sites)

        combined_conflicts = [
            {
                'feature_source': '不可移动文物管理',
                'site_id': site.id,
                'site_name': site.name,
                'site_level': site.get_level_display(),
                'site_longitude': site.longitude,
                'site_latitude': site.latitude,
            }
            for site in sites
        ]
        selected_records = [type('ExportRecord', (), {'title': sites[0].name})()] if sites else []
        filename_stem = f"不可移动文物_{'全部' if scope == 'all' else '已选'}边界范围"
        return legacy_views._build_boundary_points_kmz(
            combined_conflicts,
            selected_records,
            filename_stem=filename_stem,
        )


class ImmovableHeritageListAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        category = (request.GET.get('category') or '').strip()
        level = (request.GET.get('level') or '').strip()
        page = max(int(request.GET.get('page', 1) or 1), 1)
        page_size = min(max(int(request.GET.get('page_size', 20) or 20), 1), 200)

        queryset = ImmovableHeritage.objects.select_related('collector', 'input_by', 'reviewer').all().order_by('id')
        record_id = request.GET.get('record_id')
        if record_id:
            try:
                queryset = queryset.filter(pk=int(record_id))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '档案编号非法'}, status=400)

        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(survey_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
                | Q(description__icontains=keyword)
            )

        if category:
            queryset = queryset.filter(category=category)
        if level:
            queryset = queryset.filter(protection_level=level)

        total = queryset.count()
        offset = (page - 1) * page_size
        rows = []
        for item in queryset[offset: offset + page_size]:
            rows.append(
                {
                    'id': item.id,
                    'name': item.name,
                    'preview_url': legacy_views.build_heritage_preview_entry_url(request.user, item.id),
                    'sip_code': item.survey_code,
                    'survey_code': item.survey_code,
                    'former_name': item.former_name,
                    'era': item.era,
                    'category': item.category,
                    'category_label': item.get_category_display(),
                    'level': item.protection_level,
                    'level_label': item.get_protection_level_display(),
                    'heritage_type': item.heritage_type,
                    'address': item.address,
                    'longitude': item.longitude,
                    'latitude': item.latitude,
                    'coordinate_system': item.coordinate_system,
                    'altitude': item.altitude,
                    'area': item.area,
                    'province': item.province,
                    'city': item.city,
                    'county': item.county,
                    'township': item.township,
                    'village': item.village,
                    'manager': item.manager,
                    'ownership': item.ownership,
                    'ownership_detail': item.ownership_detail,
                    'user_unit': item.user_unit,
                    'management_unit': item.management_unit,
                    'preservation_status': item.preservation_status,
                    'is_disappeared': item.is_disappeared,
                    'disappear_reason': item.disappear_reason,
                    'is_relocated': item.is_relocated,
                    'relocation_note': item.relocation_note,
                    'protection_announced_batch': item.protection_announced_batch,
                    'protection_announced_date': item.protection_announced_date,
                    'has_marker_stele': item.has_marker_stele,
                    'has_protection_zone_announced': item.has_protection_zone_announced,
                    'has_construction_control_zone_announced': item.has_construction_control_zone_announced,
                    'description': item.description,
                    'damage_cause': item.damage_cause,
                    'threat_factors': item.threat_factors,
                    'remarks': item.remarks,
                    'coord_list': item.coord_list,
                    'inferred_fields': sipu_display.inferred_labels(item),
                    **sipu_display.serialize_scalar(item),
                }
            )

        return Response(
            {
                'success': True,
                'rows': rows,
                'meta': {
                    'category_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.CATEGORY_CHOICES],
                    'level_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.PROTECTION_LEVEL_CHOICES],
                    'ownership_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.OWNERSHIP_CHOICES],
                    'preservation_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.PRESERVATION_STATUS_CHOICES],
                    'sipu_choices': sipu_display.dict_choices(sipu_display.load_dict_map()),
                },
                'pagination': {
                    'page': page,
                    'page_size': page_size,
                    'total': total,
                },
            }
        )


class ImmovableHeritageDetailAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request, site_id):
        heritage = ImmovableHeritage.objects.filter(id=site_id).first()
        if not heritage:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)
        return Response({
            'success': True,
            'data': {
                'constituents': [
                    {
                        'type': '本体构成' if c.constitute_type == '1' else '附属构成',
                        'name': c.name, 'category': c.category, 'number': c.number,
                        'area': c.area, 'remark': c.remark,
                    }
                    for c in heritage.constituents.all()
                ],
                'drawings': [
                    {
                        'name': d.name, 'counter': d.counter, 'scale': d.scale, 'drawer': d.drawer,
                        'draw_time': d.draw_time, 'remark': d.remark,
                        'url': d.file.url if d.file else '',
                    }
                    for d in heritage.drawings.all()
                ],
                'materials': [
                    {
                        'name': m.name, 'counter': m.counter, 'number': m.number,
                        'save_place': m.save_place, 'remark': m.remark,
                        'url': m.file.url if m.file else '',
                    }
                    for m in heritage.materials.all()
                ],
                'relations': [
                    {'kind': r.get_kind_display(), 'name': r.name, **(r.data or {})}
                    for r in heritage.sipu_relations.all()
                ],
            },
        })

    def patch(self, request, site_id):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)

        heritage = ImmovableHeritage.objects.filter(id=site_id).first()
        if not heritage:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)

        text_fields = [
            'survey_code', 'name', 'former_name', 'era', 'heritage_type',
            'province', 'city', 'county', 'township', 'village', 'address',
            'manager', 'ownership_detail', 'user_unit', 'management_unit',
            'disappear_reason', 'relocation_note', 'protection_announced_batch',
            'description', 'damage_cause', 'threat_factors', 'remarks'
        ]
        for field in text_fields:
            if field in request.data:
                setattr(heritage, field, (request.data.get(field) or '').strip())

        for name, _label, kind in sipu_display.SIPU_FIELDS:
            if name not in request.data:
                continue
            raw = request.data.get(name)
            if kind == 'codes':
                codes = sipu_display.clean_codes(raw)
                if codes is None:
                    return Response({'success': False, 'message': f'{name} 格式非法'}, status=400)
                setattr(heritage, name, codes)
            elif kind == 'bool':
                setattr(heritage, name, raw if isinstance(raw, bool) else None)
            else:
                setattr(heritage, name, str(raw or '').strip())

        if 'category' in request.data:
            category = (request.data.get('category') or '').strip()
            category_values = {value for value, _label in ImmovableHeritage.CATEGORY_CHOICES}
            if category not in category_values:
                return Response({'success': False, 'message': '文物类别非法'}, status=400)
            heritage.category = category

        if 'level' in request.data:
            level = (request.data.get('level') or '').strip()
            level_values = {value for value, _label in ImmovableHeritage.PROTECTION_LEVEL_CHOICES}
            if level not in level_values:
                return Response({'success': False, 'message': '保护级别非法'}, status=400)
            heritage.protection_level = level

        if 'ownership' in request.data:
            ownership = (request.data.get('ownership') or '').strip()
            ownership_values = {value for value, _label in ImmovableHeritage.OWNERSHIP_CHOICES}
            if ownership not in ownership_values:
                return Response({'success': False, 'message': '权属非法'}, status=400)
            heritage.ownership = ownership

        if 'preservation_status' in request.data:
            status_value = (request.data.get('preservation_status') or '').strip()
            status_values = {value for value, _label in ImmovableHeritage.PRESERVATION_STATUS_CHOICES}
            if status_value not in status_values:
                return Response({'success': False, 'message': '保存现状非法'}, status=400)
            heritage.preservation_status = status_value

        if 'coordinate_system' in request.data:
            coord_system = (request.data.get('coordinate_system') or '').strip()
            coord_values = {value for value, _label in ImmovableHeritage.COORDINATE_SYSTEM_CHOICES}
            if coord_system not in coord_values:
                return Response({'success': False, 'message': '坐标系非法'}, status=400)
            heritage.coordinate_system = coord_system

        if 'longitude' in request.data:
            try:
                heritage.longitude = float(request.data.get('longitude'))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '经度格式非法'}, status=400)

        if 'latitude' in request.data:
            try:
                heritage.latitude = float(request.data.get('latitude'))
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '纬度格式非法'}, status=400)

        if 'altitude' in request.data:
            raw_altitude = request.data.get('altitude')
            if raw_altitude in (None, ''):
                heritage.altitude = None
            else:
                try:
                    heritage.altitude = float(raw_altitude)
                except (TypeError, ValueError):
                    return Response({'success': False, 'message': '海拔格式非法'}, status=400)

        if 'area' in request.data:
            raw_area = request.data.get('area')
            if raw_area in (None, ''):
                heritage.area = None
            else:
                try:
                    heritage.area = float(raw_area)
                except (TypeError, ValueError):
                    return Response({'success': False, 'message': '占地面积格式非法'}, status=400)

        if 'coord_list' in request.data:
            coord_list = request.data.get('coord_list')
            if coord_list in (None, ''):
                heritage.coord_list = []
            elif isinstance(coord_list, list):
                heritage.coord_list = coord_list
            else:
                return Response({'success': False, 'message': '坐标点列表格式非法'}, status=400)

        bool_fields = [
            'is_disappeared',
            'is_relocated',
            'has_marker_stele',
            'has_protection_zone_announced',
            'has_construction_control_zone_announced',
        ]
        for field in bool_fields:
            if field in request.data:
                value = request.data.get(field)
                if isinstance(value, bool):
                    parsed = value
                else:
                    parsed = str(value).strip().lower() in {'1', 'true', 'yes', 'on'}
                setattr(heritage, field, parsed)

        if 'protection_announced_date' in request.data:
            raw_date = (request.data.get('protection_announced_date') or '').strip()
            if not raw_date:
                heritage.protection_announced_date = None
            else:
                try:
                    heritage.protection_announced_date = datetime.strptime(raw_date, '%Y-%m-%d').date()
                except ValueError:
                    return Response({'success': False, 'message': '公布日期格式非法，应为YYYY-MM-DD'}, status=400)

        try:
            with transaction.atomic():
                heritage.save()
                if heritage.sipu_id or HeritageSite.objects.filter(registration=heritage).exists():
                    sync_registration(heritage, sync_boundaries=False)
        except Exception as exc:
            logger.exception('保存文物登记档案失败: heritage_id=%s', site_id)
            return Response({'success': False, 'message': f'保存失败: {exc}'}, status=400)

        return Response({'success': True, 'message': '文物档案已更新'})

    def delete(self, request, site_id):
        if not request.user.is_superuser:
            return Response({'success': False, 'message': '仅超级管理员可以删除采集记录'}, status=403)

        heritage = ImmovableHeritage.objects.filter(id=site_id).first()
        if not heritage:
            return Response({'success': False, 'message': '文物档案不存在'}, status=404)

        photo_paths = list(heritage.photos.exclude(image='').values_list('image', flat=True))
        photo_paths += list(heritage.drawings.exclude(file='').values_list('file', flat=True))
        photo_paths += list(heritage.materials.exclude(file='').values_list('file', flat=True))
        record_name = heritage.name
        try:
            heritage.delete()
        except Exception:
            logger.exception('删除采集记录失败: site_id=%s', site_id)
            return Response({'success': False, 'message': '删除失败，请查看服务端日志'}, status=500)

        removed_files = 0
        for path in photo_paths:
            try:
                if default_storage.exists(path):
                    default_storage.delete(path)
                    removed_files += 1
            except Exception:
                logger.warning('删除采集记录照片失败: %s', path)

        logger.warning(
            '超级管理员 %s 删除采集记录 %s(%s)，清理照片 %s 张',
            request.user.username,
            record_name,
            site_id,
            removed_files,
        )
        return Response({
            'success': True,
            'message': f'采集记录「{record_name}」已删除',
            'data': {'id': site_id, 'removed_files': removed_files},
        })


class ImmovableHeritageCollectAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def _parse_bool(self, value, default=False):
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}

    def _parse_optional_float(self, value, field_name):
        if value in (None, ''):
            return None, None
        try:
            return float(value), None
        except (TypeError, ValueError):
            return None, f'{field_name}格式非法'

    def get(self, request):
        return Response(
            {
                'success': True,
                'data': {
                    'category_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.CATEGORY_CHOICES],
                    'heritage_type_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.HERITAGE_TYPE_CHOICES],
                    'coordinate_system_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.COORDINATE_SYSTEM_CHOICES],
                    'protection_level_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.PROTECTION_LEVEL_CHOICES],
                    'ownership_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.OWNERSHIP_CHOICES],
                    'preservation_status_choices': [{'value': code, 'label': label} for code, label in ImmovableHeritage.PRESERVATION_STATUS_CHOICES],
                    'defaults': {
                        'coordinate_system': 'CGCS2000',
                        'protection_level': 'DS',
                        'ownership': 'state',
                        'preservation_status': '一般',
                        **collection_region_defaults(),
                    },
                },
            }
        )

    def post(self, request):
        if not can_modify_core_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止新增采集记录'}, status=403)

        data = request.data
        name = (data.get('name') or '').strip()
        era = (data.get('era') or '').strip()
        category = (data.get('category') or '').strip()
        address = (data.get('address') or '').strip()
        province = (data.get('province') or '').strip()

        if not name:
            return Response({'success': False, 'message': '文物名称不能为空'}, status=400)
        if not era:
            return Response({'success': False, 'message': '时代不能为空'}, status=400)
        if not category:
            return Response({'success': False, 'message': '文物类别不能为空'}, status=400)
        if not address:
            return Response({'success': False, 'message': '详细地址不能为空'}, status=400)
        if not province:
            return Response({'success': False, 'message': '省级行政区不能为空'}, status=400)

        valid_categories = {value for value, _ in ImmovableHeritage.CATEGORY_CHOICES}
        if category not in valid_categories:
            return Response({'success': False, 'message': '文物类别非法'}, status=400)

        longitude, lon_err = self._parse_optional_float(data.get('longitude'), '经度')
        latitude, lat_err = self._parse_optional_float(data.get('latitude'), '纬度')
        if lon_err or lat_err:
            return Response({'success': False, 'message': lon_err or lat_err}, status=400)
        if longitude is None or latitude is None:
            return Response({'success': False, 'message': '经纬度不能为空'}, status=400)
        if not (-180 <= longitude <= 180):
            return Response({'success': False, 'message': '经度须在 -180 到 180 之间'}, status=400)
        if not (-90 <= latitude <= 90):
            return Response({'success': False, 'message': '纬度须在 -90 到 90 之间'}, status=400)

        coordinate_system = (data.get('coordinate_system') or 'CGCS2000').strip()
        valid_coord_systems = {value for value, _ in ImmovableHeritage.COORDINATE_SYSTEM_CHOICES}
        if coordinate_system not in valid_coord_systems:
            return Response({'success': False, 'message': '坐标系非法'}, status=400)

        protection_level = (data.get('protection_level') or 'DS').strip()
        valid_levels = {value for value, _ in ImmovableHeritage.PROTECTION_LEVEL_CHOICES}
        if protection_level not in valid_levels:
            return Response({'success': False, 'message': '保护级别非法'}, status=400)

        ownership = (data.get('ownership') or 'state').strip()
        valid_ownership = {value for value, _ in ImmovableHeritage.OWNERSHIP_CHOICES}
        if ownership not in valid_ownership:
            return Response({'success': False, 'message': '权属非法'}, status=400)

        preservation_status = (data.get('preservation_status') or '一般').strip()
        valid_preservation = {value for value, _ in ImmovableHeritage.PRESERVATION_STATUS_CHOICES}
        if preservation_status not in valid_preservation:
            return Response({'success': False, 'message': '保存现状非法'}, status=400)

        heritage_type = (data.get('heritage_type') or '').strip()
        if heritage_type:
            valid_types = {value for value, _ in ImmovableHeritage.HERITAGE_TYPE_CHOICES}
            if heritage_type not in valid_types:
                return Response({'success': False, 'message': '文物类型非法'}, status=400)

        altitude, alt_err = self._parse_optional_float(data.get('altitude'), '海拔')
        area, area_err = self._parse_optional_float(data.get('area'), '占地面积')
        if alt_err or area_err:
            return Response({'success': False, 'message': alt_err or area_err}, status=400)

        coord_list = []
        raw_coord_list = data.get('coord_list')
        if raw_coord_list not in (None, ''):
            if isinstance(raw_coord_list, list):
                coord_list = raw_coord_list
            else:
                try:
                    coord_list = json.loads(raw_coord_list)
                except (TypeError, ValueError):
                    return Response({'success': False, 'message': '坐标点列表格式非法'}, status=400)
            if not isinstance(coord_list, list):
                return Response({'success': False, 'message': '坐标点列表格式非法'}, status=400)

        announced_date = None
        raw_announced_date = (data.get('protection_announced_date') or '').strip()
        if raw_announced_date:
            try:
                announced_date = datetime.strptime(raw_announced_date, '%Y-%m-%d').date()
            except ValueError:
                return Response({'success': False, 'message': '公布日期格式非法，应为YYYY-MM-DD'}, status=400)

        heritage = ImmovableHeritage.objects.create(
            survey_code=(data.get('survey_code') or '').strip(),
            previous_survey_code=(data.get('previous_survey_code') or '').strip(),
            name=name,
            former_name=(data.get('former_name') or '').strip(),
            era=era,
            category=category,
            heritage_type=heritage_type,
            province=province,
            city=(data.get('city') or '').strip(),
            county=(data.get('county') or '').strip(),
            township=(data.get('township') or '').strip(),
            village=(data.get('village') or '').strip(),
            address=address,
            coordinate_system=coordinate_system,
            longitude=longitude,
            latitude=latitude,
            altitude=altitude,
            area=area,
            preservation_status=preservation_status,
            damage_cause=(data.get('damage_cause') or '').strip(),
            threat_factors=(data.get('threat_factors') or '').strip(),
            is_disappeared=self._parse_bool(data.get('is_disappeared'), default=False),
            disappear_reason=(data.get('disappear_reason') or '').strip(),
            is_relocated=self._parse_bool(data.get('is_relocated'), default=False),
            relocation_note=(data.get('relocation_note') or '').strip(),
            ownership=ownership,
            ownership_detail=(data.get('ownership_detail') or '').strip(),
            user_unit=(data.get('user_unit') or '').strip(),
            management_unit=(data.get('management_unit') or '').strip(),
            manager=(data.get('manager') or '').strip(),
            protection_level=protection_level,
            protection_announced_batch=(data.get('protection_announced_batch') or '').strip(),
            protection_announced_date=announced_date,
            has_marker_stele=self._parse_bool(data.get('has_marker_stele'), default=False),
            has_protection_zone_announced=self._parse_bool(data.get('has_protection_zone_announced'), default=False),
            has_construction_control_zone_announced=self._parse_bool(data.get('has_construction_control_zone_announced'), default=False),
            description=(data.get('description') or '').strip(),
            remarks=(data.get('remarks') or '').strip(),
            coord_list=coord_list,
            collector=request.user,
            input_by=request.user,
            collected_at=timezone.now(),
        )

        uploaded_photos = request.FILES.getlist('photos')
        for index, photo in enumerate(uploaded_photos):
            HeritagePhoto.objects.create(
                heritage=heritage,
                image=photo,
                photo_type='overview' if index == 0 else 'detail',
                is_cover=(index == 0),
                caption=f'现场采集照片 {index + 1}',
                shot_at=timezone.now(),
                shot_longitude=longitude,
                shot_latitude=latitude,
                uploaded_by=request.user,
            )

        return Response(
            {
                'success': True,
                'message': '采集记录创建成功',
                'data': {
                    'id': heritage.id,
                    'survey_code': heritage.survey_code,
                    'name': heritage.name,
                },
            },
            status=201,
        )


class ImmovableHeritageImportAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        if not can_modify_basic_heritage_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改'}, status=403)

        upload = request.FILES.get('file')
        if not upload:
            return Response({'success': False, 'message': '请上传CSV文件'}, status=400)

        if not upload.name.lower().endswith('.csv'):
            return Response({'success': False, 'message': '仅支持CSV文件导入'}, status=400)

        try:
            content = upload.read()
            text = content.decode('utf-8-sig')
        except Exception:
            try:
                text = content.decode('gb18030')
            except Exception as exc:
                return Response({'success': False, 'message': f'文件解析失败: {exc}'}, status=400)

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return Response({'success': False, 'message': 'CSV表头为空'}, status=400)

        category_map = {label: value for value, label in ImmovableHeritage.CATEGORY_CHOICES}
        level_map = {label: value for value, label in ImmovableHeritage.PROTECTION_LEVEL_CHOICES}
        ownership_map = {label: value for value, label in ImmovableHeritage.OWNERSHIP_CHOICES}
        preservation_map = {label: value for value, label in ImmovableHeritage.PRESERVATION_STATUS_CHOICES}

        updated_count = 0
        created_count = 0
        skipped_rows = []

        for index, row in enumerate(reader, start=2):
            survey_code = (row.get('采集编号') or row.get('survey_code') or row.get('四普编号') or row.get('sip_code') or '').strip()
            name = (row.get('文物名称') or row.get('name') or '').strip()
            era = (row.get('时代') or row.get('era') or '').strip()
            province = (row.get('省/自治区/直辖市') or row.get('省') or row.get('province') or '').strip()
            address = (row.get('详细地址') or row.get('address') or '').strip()

            if not name:
                skipped_rows.append({'line': index, 'reason': '缺少文物名称'})
                continue
            if not era:
                skipped_rows.append({'line': index, 'reason': '缺少时代'})
                continue
            if not province:
                skipped_rows.append({'line': index, 'reason': '缺少省级行政区'})
                continue
            if not address:
                skipped_rows.append({'line': index, 'reason': '缺少详细地址'})
                continue

            category_raw = (row.get('文物类别') or row.get('category') or '').strip()
            level_raw = (row.get('保护级别') or row.get('protection_level') or row.get('level') or '').strip()
            ownership_raw = (row.get('权属') or row.get('ownership') or '').strip()
            preservation_raw = (row.get('保存现状') or row.get('preservation_status') or '').strip()
            category = category_map.get(category_raw, category_raw)
            level = level_map.get(level_raw, level_raw)
            ownership = ownership_map.get(ownership_raw, ownership_raw or 'state')
            preservation_status = preservation_map.get(preservation_raw, preservation_raw or '一般')

            valid_categories = {value for value, _label in ImmovableHeritage.CATEGORY_CHOICES}
            valid_levels = {value for value, _label in ImmovableHeritage.PROTECTION_LEVEL_CHOICES}
            valid_ownership = {value for value, _label in ImmovableHeritage.OWNERSHIP_CHOICES}
            valid_preservation = {value for value, _label in ImmovableHeritage.PRESERVATION_STATUS_CHOICES}
            if category not in valid_categories:
                skipped_rows.append({'line': index, 'reason': f'文物类别非法: {category_raw}'})
                continue
            if level not in valid_levels:
                skipped_rows.append({'line': index, 'reason': f'保护级别非法: {level_raw}'})
                continue
            if ownership not in valid_ownership:
                skipped_rows.append({'line': index, 'reason': f'权属非法: {ownership_raw}'})
                continue
            if preservation_status not in valid_preservation:
                skipped_rows.append({'line': index, 'reason': f'保存现状非法: {preservation_raw}'})
                continue

            longitude = self._parse_coord(row.get('经度') or row.get('longitude'))
            latitude = self._parse_coord(row.get('纬度') or row.get('latitude'))
            if longitude is None or latitude is None:
                skipped_rows.append({'line': index, 'reason': '经纬度格式非法'})
                continue

            payload = {
                'name': name,
                'era': era,
                'category': category,
                'protection_level': level,
                'ownership': ownership,
                'preservation_status': preservation_status,
                'province': province,
                'city': (row.get('市/州') or row.get('city') or '').strip(),
                'county': (row.get('县/市/区') or row.get('county') or '').strip(),
                'township': (row.get('乡镇/街道') or row.get('township') or '').strip(),
                'village': (row.get('村/社区') or row.get('village') or '').strip(),
                'address': address,
                'longitude': longitude,
                'latitude': latitude,
                'manager': (row.get('管理责任人') or row.get('manager') or '').strip(),
                'description': (row.get('文物简介') or row.get('现状描述') or row.get('description') or '').strip(),
                'ownership_detail': (row.get('权属单位/人') or row.get('ownership_detail') or '').strip(),
                'user_unit': (row.get('使用单位/使用人') or row.get('user_unit') or '').strip(),
                'management_unit': (row.get('管理单位') or row.get('management_unit') or '').strip(),
                'coordinate_system': (row.get('坐标系') or row.get('coordinate_system') or 'CGCS2000').strip() or 'CGCS2000',
                'damage_cause': (row.get('破坏原因') or row.get('damage_cause') or '').strip(),
                'threat_factors': (row.get('威胁因素') or row.get('threat_factors') or '').strip(),
                'remarks': (row.get('备注') or row.get('remarks') or '').strip(),
            }

            lookup = {'survey_code': survey_code} if survey_code else {
                'name': payload['name'],
                'province': payload['province'],
                'address': payload['address'],
            }

            if survey_code:
                payload['survey_code'] = survey_code

            _, created = ImmovableHeritage.objects.update_or_create(**lookup, defaults=payload)
            if created:
                created_count += 1
            else:
                updated_count += 1

        return Response(
            {
                'success': True,
                'message': '导入完成',
                'data': {
                    'created_count': created_count,
                    'updated_count': updated_count,
                    'skipped_count': len(skipped_rows),
                    'skipped_rows': skipped_rows[:50],
                },
            }
        )

    def _parse_coord(self, value):
        text = str(value or '').strip()
        if not text:
            return None

        try:
            return float(text)
        except (TypeError, ValueError):
            pass

        try:
            nums = []
            current = ''
            for ch in text:
                if ch.isdigit() or ch in {'.', '-'}:
                    current += ch
                else:
                    if current:
                        nums.append(current)
                        current = ''
            if current:
                nums.append(current)
            if len(nums) >= 3:
                degree = float(nums[0])
                minute = float(nums[1])
                second = float(nums[2])
                return degree + minute / 60 + second / 3600
        except Exception:
            return None

        return None


class ImmovableHeritageExportAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        category = (request.GET.get('category') or '').strip()
        level = (request.GET.get('level') or '').strip()

        queryset = ImmovableHeritage.objects.all().order_by('id')
        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(survey_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
            )
        if category:
            queryset = queryset.filter(category=category)
        if level:
            queryset = queryset.filter(protection_level=level)

        response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
        filename = timezone.now().strftime('immovable_heritage_%Y%m%d_%H%M%S.csv')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response.write('\ufeff')

        writer = csv.writer(response)
        writer.writerow([
            '采集编号',
            '文物名称',
            '时代',
            '文物类别',
            '保护级别',
            '省/自治区/直辖市',
            '详细地址',
            '经度',
            '纬度',
            '权属',
            '保存现状',
            '管理责任人',
            '文物简介',
            '备注',
        ])

        for item in queryset:
            writer.writerow([
                item.survey_code,
                item.name,
                item.era,
                item.get_category_display(),
                item.get_protection_level_display(),
                item.province,
                item.address,
                item.longitude,
                item.latitude,
                item.get_ownership_display(),
                item.get_preservation_status_display(),
                item.manager,
                item.description or '',
                item.remarks or '',
            ])

        return response


class InspectionListAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def _serialize_row(self, item, request):
        return {
            'id': item.id,
            'site_id': item.site_id,
            'site_name': item.site.name if item.site else '-',
            'site_code': item.site.sip_code if item.site else '-',
            'inspector_id': item.inspector_id,
            'inspector_name': item.inspector.first_name or item.inspector.username,
            'inspect_time': item.inspect_time.strftime('%Y-%m-%d %H:%M'),
            'is_normal': item.is_normal,
            'issue_details': item.issue_details or '',
            'latitude': item.latitude,
            'longitude': item.longitude,
            'distance_meters': item.distance_meters,
            'photo_url': _build_inspection_photo_url(item.photo, request),
        }

    def _parse_bool(self, value, default=True):
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}

    def _parse_optional_float(self, value, field_label):
        if value in (None, ''):
            return None, None
        try:
            return float(value), None
        except (TypeError, ValueError):
            return None, f'{field_label}格式非法'

    def _parse_inspect_time(self, raw_value):
        value = (raw_value or '').strip()
        if not value:
            return None, None

        normalized = value.replace('Z', '+00:00').replace('T', ' ')
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None, '巡查时间格式非法'

        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        return parsed, None

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        is_normal = (request.GET.get('is_normal') or '').strip().lower()
        page = max(int(request.GET.get('page', 1) or 1), 1)
        page_size = min(max(int(request.GET.get('page_size', 20) or 20), 1), 100)

        queryset = InspectionRecord.objects.select_related('site', 'inspector').order_by('-inspect_time')

        if keyword:
            queryset = queryset.filter(
                Q(site__name__icontains=keyword)
                | Q(site__sip_code__icontains=keyword)
                | Q(inspector__username__icontains=keyword)
                | Q(inspector__first_name__icontains=keyword)
                | Q(issue_details__icontains=keyword)
            )

        if is_normal in {'1', 'true', 'yes'}:
            queryset = queryset.filter(is_normal=True)
        elif is_normal in {'0', 'false', 'no'}:
            queryset = queryset.filter(is_normal=False)

        total = queryset.count()
        offset = (page - 1) * page_size
        rows = []
        for item in queryset[offset: offset + page_size]:
            rows.append(self._serialize_row(item, request))

        return Response(
            {
                'success': True,
                'rows': rows,
                'pagination': {
                    'page': page,
                    'page_size': page_size,
                    'total': total,
                },
            }
        )

    def post(self, request):
        if not can_modify_core_data(request.user):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止新增巡查记录'}, status=403)

        site_id = request.data.get('site_id') or request.data.get('site')
        if not site_id:
            return Response({'success': False, 'message': '请选择巡查文物点'}, status=400)

        try:
            site_id = int(site_id)
        except (TypeError, ValueError):
            return Response({'success': False, 'message': '文物点ID格式非法'}, status=400)

        site = HeritageSite.objects.filter(id=site_id).first()
        if not site:
            return Response({'success': False, 'message': '巡查文物点不存在'}, status=404)

        inspector = request.user
        inspector_id = request.data.get('inspector_id')
        if inspector_id not in (None, ''):
            try:
                inspector = User.objects.filter(id=int(inspector_id), is_active=True).first()
            except (TypeError, ValueError):
                inspector = None
            if not inspector:
                return Response({'success': False, 'message': '巡查员不存在或已禁用'}, status=400)

        latitude, lat_err = self._parse_optional_float(request.data.get('latitude'), '纬度')
        if lat_err:
            return Response({'success': False, 'message': lat_err}, status=400)

        longitude, lon_err = self._parse_optional_float(request.data.get('longitude'), '经度')
        if lon_err:
            return Response({'success': False, 'message': lon_err}, status=400)

        inspect_time, time_err = self._parse_inspect_time(request.data.get('inspect_time'))
        if time_err:
            return Response({'success': False, 'message': time_err}, status=400)

        photo = request.FILES.get('photo')
        if not photo:
            return Response({'success': False, 'message': '请上传现场照片'}, status=400)

        item = InspectionRecord.objects.create(
            site=site,
            inspector=inspector,
            is_normal=self._parse_bool(request.data.get('is_normal'), default=True),
            issue_details=(request.data.get('issue_details') or '').strip(),
            latitude=latitude,
            longitude=longitude,
            photo=photo,
        )

        if inspect_time:
            InspectionRecord.objects.filter(id=item.id).update(inspect_time=inspect_time)
            item.refresh_from_db()

        return Response(
            {
                'success': True,
                'message': '巡查记录创建成功',
                'data': self._serialize_row(item, request),
            },
            status=201,
        )


class InspectionMetaAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        limit = min(max(int(request.GET.get('limit', 80) or 80), 1), 300)

        site_queryset = HeritageSite.objects.only('id', 'name', 'sip_code', 'address').order_by('name')
        if keyword:
            site_queryset = site_queryset.filter(
                Q(name__icontains=keyword)
                | Q(sip_code__icontains=keyword)
                | Q(address__icontains=keyword)
            )

        site_options = [
            {
                'id': site.id,
                'name': site.name,
                'sip_code': site.sip_code,
                'address': site.address,
            }
            for site in site_queryset[:limit]
        ]

        inspector_queryset = User.objects.filter(is_active=True).only('id', 'first_name', 'username').order_by('username')
        inspector_options = [
            {
                'id': user.id,
                'name': user.first_name or user.username,
                'username': user.username,
            }
            for user in inspector_queryset[:300]
        ]

        return Response(
            {
                'success': True,
                'data': {
                    'site_options': site_options,
                    'inspector_options': inspector_options,
                    'defaults': {
                        'inspector_id': request.user.id,
                        'is_normal': True,
                    },
                    'permissions': {
                        'can_create': can_modify_core_data(request.user),
                    },
                },
            }
        )


class InspectionStatsAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        total_count = InspectionRecord.objects.count()
        abnormal_count = InspectionRecord.objects.filter(is_normal=False).count()
        today = timezone.localdate()
        today_count = InspectionRecord.objects.filter(inspect_time__date=today).count()
        return Response(
            {
                'success': True,
                'data': {
                    'total_count': total_count,
                    'today_count': today_count,
                    'abnormal_count': abnormal_count,
                },
            }
        )


class CaretakerPerformanceAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [JSONParser]

    def get(self, request):
        period = request.GET.get('period') or timezone.localdate().strftime('%Y-%m')
        try:
            can_modify = bool(request.user and can_modify_core_data(request.user))
            data = performance_service.dashboard_payload(period, can_modify)
        except performance_service.PerformanceError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)
        return Response({'success': True, 'data': data})

    def post(self, request):
        if not (request.user and can_modify_core_data(request.user)):
            return Response({'success': False, 'message': '当前角色仅可查看，禁止修改绩效考核'}, status=403)
        try:
            message = performance_service.handle_action(request.data, request.user)
        except performance_service.PerformanceError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)
        return Response({'success': True, 'message': message})


class InspectionDetailAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get_object(self, inspection_id):
        return InspectionRecord.objects.select_related('site', 'inspector').filter(id=inspection_id).first()

    def get(self, request, inspection_id):
        item = self.get_object(inspection_id)
        if not item:
            return Response({'success': False, 'message': '巡查记录不存在'}, status=404)

        return Response(
            {
                'success': True,
                'data': {
                    'id': item.id,
                    'site_id': item.site_id,
                    'site_name': item.site.name if item.site else '-',
                    'site_code': item.site.sip_code if item.site else '-',
                    'inspector_id': item.inspector_id,
                    'inspector_name': item.inspector.first_name or item.inspector.username,
                    'inspect_time': item.inspect_time.strftime('%Y-%m-%d %H:%M'),
                    'is_normal': item.is_normal,
                    'issue_details': item.issue_details or '',
                    'latitude': item.latitude,
                    'longitude': item.longitude,
                    'photo_url': _build_inspection_photo_url(item.photo, request),
                },
            }
        )

    def patch(self, request, inspection_id):
        item = self.get_object(inspection_id)
        if not item:
            return Response({'success': False, 'message': '巡查记录不存在'}, status=404)

        if 'is_normal' in request.data:
            raw = str(request.data.get('is_normal')).strip().lower()
            item.is_normal = raw in {'1', 'true', 'yes', 'on'}
        if 'issue_details' in request.data:
            item.issue_details = (request.data.get('issue_details') or '').strip()
        item.save(update_fields=['is_normal', 'issue_details'])
        return Response({'success': True, 'message': '巡查记录已更新'})

    def delete(self, request, inspection_id):
        item = self.get_object(inspection_id)
        if not item:
            return Response({'success': False, 'message': '巡查记录不存在'}, status=404)
        item.delete()
        return Response({'success': True, 'message': '巡查记录已删除'})


class KanerjingListAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        keyword = (request.GET.get('keyword') or '').strip()
        level = (request.GET.get('level') or '').strip()
        page = max(int(request.GET.get('page', 1) or 1), 1)
        page_size = min(max(int(request.GET.get('page_size', 20) or 20), 1), 200)

        queryset = HeritageSite.filter_kanerjing().order_by('id')
        if keyword:
            queryset = queryset.filter(
                Q(name__icontains=keyword)
                | Q(sip_code__icontains=keyword)
                | Q(address__icontains=keyword)
                | Q(manager__icontains=keyword)
                | Q(description__icontains=keyword)
            )
        if level:
            queryset = queryset.filter(level=level)

        total = queryset.count()
        offset = (page - 1) * page_size
        rows = [
            {
                'id': item.id,
                'name': item.name,
                'sip_code': item.sip_code,
                'category': item.category,
                'category_label': item.get_category_display(),
                'level': item.level,
                'level_label': item.get_level_display(),
                'address': item.address,
                'longitude': item.longitude,
                'latitude': item.latitude,
                'manager': item.manager,
                'description': item.description,
                'created_at': item.created_at.strftime('%Y-%m-%d %H:%M'),
            }
            for item in queryset[offset: offset + page_size]
        ]

        level_counter = {
            item['level']: item['count']
            for item in queryset.values('level').annotate(count=Count('id'))
        }

        return Response(
            {
                'success': True,
                'rows': rows,
                'meta': {
                    'level_choices': [{'value': code, 'label': label} for code, label in HeritageSite.LEVEL_CHOICES],
                    'level_stats': [
                        {
                            'value': code,
                            'label': label,
                            'count': level_counter.get(code, 0),
                        }
                        for code, label in HeritageSite.LEVEL_CHOICES
                    ],
                    'total_count': total,
                },
                'pagination': {
                    'page': page,
                    'page_size': page_size,
                    'total': total,
                },
            }
        )


class GisKmlRecordsAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request):
        records = KmlUploadRecord.objects.select_related('uploaded_by').order_by('-created_at')[:200]
        rows = []
        for record in records:
            rows.append(
                {
                    'id': record.id,
                    'title': record.title,
                    'file_url': record.source_file.url if record.source_file else '',
                    'conflict_count': record.conflict_count,
                    'feature_count': record.feature_count,
                    'created_at': record.created_at.strftime('%Y-%m-%d %H:%M'),
                }
            )
        return Response({'success': True, 'rows': rows})


class _KmlContentResolverMixin:
    CACHE_SECONDS = 60 * 60

    def _cache_key(self, record):
        return f'gis_kml_text:{record.id}:{int(record.updated_at.timestamp())}'

    def _resolve_record_payload(self, record):
        cache_key = self._cache_key(record)
        cached = cache.get(cache_key)
        if cached:
            return cached

        try:
            with record.source_file.open('rb') as source:
                raw_bytes = source.read()
        except Exception as exc:
            raise ValueError(f'读取源文件失败：{exc}')

        filename = (record.source_file.name or record.title or '').lower()

        try:
            if filename.endswith('.kmz') or filename.endswith('.ovkmz'):
                kml_bytes = self._extract_kml_from_kmz(raw_bytes)
                if not kml_bytes:
                    raise ValueError('KMZ 中未找到可解析的 KML 文件。')
                file_format = 'kmz'
            else:
                kml_bytes = raw_bytes
                file_format = 'kml'

            kml_text = self._decode_kml_bytes(kml_bytes)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'解析失败：{exc}')

        payload = {
            'record_id': record.id,
            'title': record.title,
            'file_format': file_format,
            'kml_text': kml_text,
        }
        cache.set(cache_key, payload, self.CACHE_SECONDS)
        return payload

    def _extract_kml_from_kmz(self, raw_bytes):
        with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
            names = zf.namelist()
            preferred = next((item for item in names if item.lower() == 'doc.kml'), None)
            if preferred:
                return zf.read(preferred)
            fallback = next((item for item in names if item.lower().endswith('.kml')), None)
            if fallback:
                return zf.read(fallback)
        return b''

    def _decode_kml_bytes(self, kml_bytes):
        head = kml_bytes[:512].decode('ascii', errors='ignore')
        match = re.search(r'encoding=["\']([A-Za-z0-9_\-]+)["\']', head)
        declared_enc = (match.group(1).lower() if match else '').strip()

        tried = []
        if declared_enc:
            tried.append(declared_enc)
        for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
            if enc not in tried:
                tried.append(enc)

        for enc in tried:
            try:
                return kml_bytes.decode(enc)
            except Exception:
                continue
        return kml_bytes.decode('utf-8', errors='replace')


class GisKmlRecordKmlContentAPIView(_KmlContentResolverMixin, APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request, record_id):
        record = KmlUploadRecord.objects.filter(id=record_id).first()
        if not record or not record.source_file:
            return Response({'success': False, 'message': '记录不存在或未绑定源文件。'}, status=404)

        try:
            payload = self._resolve_record_payload(record)
        except ValueError as exc:
            return Response({'success': False, 'message': str(exc)}, status=400)

        return Response({'success': True, 'data': payload})


class GisKmlBatchKmlContentAPIView(_KmlContentResolverMixin, APIView):
    permission_classes = [IsManagementAdmin]

    def post(self, request):
        record_ids_raw = request.data.get('record_ids')
        if record_ids_raw is None:
            record_ids_raw = request.data.getlist('record_ids') if hasattr(request.data, 'getlist') else []

        if isinstance(record_ids_raw, str):
            text = record_ids_raw.strip()
            if text.startswith('['):
                try:
                    record_ids_raw = json.loads(text)
                except Exception:
                    record_ids_raw = []
            elif text:
                record_ids_raw = [chunk.strip() for chunk in text.split(',') if chunk.strip()]
            else:
                record_ids_raw = []

        if not isinstance(record_ids_raw, list):
            return Response({'success': False, 'message': 'record_ids 参数格式错误。'}, status=400)

        normalized_ids = []
        seen = set()
        for raw_id in record_ids_raw:
            try:
                rid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if rid <= 0 or rid in seen:
                continue
            seen.add(rid)
            normalized_ids.append(rid)

        if not normalized_ids:
            return Response({'success': False, 'message': '请提供至少一个有效 record_id。'}, status=400)

        records_map = {
            item.id: item
            for item in KmlUploadRecord.objects.filter(id__in=normalized_ids)
        }

        items = []
        failed_items = []
        for rid in normalized_ids:
            record = records_map.get(rid)
            if not record or not record.source_file:
                failed_items.append({'record_id': rid, 'message': '记录不存在或未绑定源文件。'})
                continue

            try:
                payload = self._resolve_record_payload(record)
                items.append(payload)
            except ValueError as exc:
                failed_items.append({'record_id': rid, 'message': str(exc)})

        return Response(
            {
                'success': True,
                'data': {
                    'items': items,
                    'failed_items': failed_items,
                    'total_count': len(normalized_ids),
                    'success_count': len(items),
                    'failed_count': len(failed_items),
                },
            }
        )


class GisKmlManagementActionAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        action = (request.data.get('action') or '').strip()
        threshold = legacy_views._normalize_threshold(request.data.get('threshold_m', 50))

        if action == 'upload':
            return self._handle_upload(request, threshold)
        if action == 'rename_record':
            return self._handle_rename(request)
        if action == 'delete_record':
            return self._handle_delete(request)
        if action == 'analyze_selected':
            return self._handle_analyze(request, threshold)
        if action in {'analyze_export_selected', 'export_conflict_kml', 'export_boundary_points', 'export_boundary_kmz'}:
            return self._handle_export(request, threshold, action)

        return Response({'success': False, 'message': '未知操作请求。'}, status=400)

    def _selected_records(self, request):
        single_record_id = (request.data.get('single_record_id') or '').strip()
        if single_record_id:
            selected_ids = [single_record_id]
        else:
            selected_ids = [sid for sid in request.data.getlist('selected_ids') if sid]

        if not selected_ids:
            return None, Response({'success': False, 'message': '请先选择要处理的记录。'}, status=400)

        records = list(KmlUploadRecord.objects.filter(id__in=selected_ids))
        if not records:
            return None, Response({'success': False, 'message': '未找到选中的文件记录。'}, status=404)

        return records, None

    def _handle_upload(self, request, threshold):
        immediate_analyze = str(request.data.get('immediate_analyze') or '1').lower() in {'1', 'true', 'on', 'yes'}
        upload_files = request.FILES.getlist('kml_files')
        if not upload_files:
            return Response({'success': False, 'message': '请至少选择一个KML/KMZ/OVKML/OVKMZ文件。'}, status=400)

        created_count = 0
        total_conflicts = 0
        warnings = []
        site_points = legacy_views._load_conflict_site_points() if immediate_analyze else None

        for upload in upload_files:
            name = upload.name or '未命名文件'
            lower_name = name.lower()
            if not (lower_name.endswith('.kml') or lower_name.endswith('.ovkml') or lower_name.endswith('.kmz') or lower_name.endswith('.ovkmz')):
                warnings.append(f'已跳过不支持的文件：{name}')
                continue

            record = KmlUploadRecord.objects.create(
                title=name,
                source_file=upload,
                uploaded_by=request.user,
                threshold_m=threshold,
                feature_count=0,
                conflict_count=0,
                report_json='',
            )

            if immediate_analyze:
                try:
                    with record.source_file.open('rb') as source:
                        content = source.read()
                    features = legacy_views._extract_features_from_upload(name, content)
                    conflicts = legacy_views._analyze_conflicts(features, threshold, site_points=site_points)
                except Exception as exc:
                    warnings.append(f'{name} 已上传，但即时分析失败：{exc}')
                else:
                    total_conflicts += len(conflicts)
                    report_payload = {
                        'threshold_m': threshold,
                        'feature_count': len(features),
                        'conflict_count': len(conflicts),
                        'generated_at': timezone.now().isoformat(),
                        'conflicts': conflicts,
                    }
                    record.feature_count = len(features)
                    record.conflict_count = len(conflicts)
                    record.report_json = json.dumps(report_payload, ensure_ascii=False)
                    record.save(update_fields=['feature_count', 'conflict_count', 'report_json', 'updated_at'])

            created_count += 1

        if created_count == 0:
            return Response({'success': False, 'message': '未成功上传任何可识别文件。', 'warnings': warnings}, status=400)

        message = (
            f'已上传并分析 {created_count} 个文件，共发现 {total_conflicts} 处冲突。'
            if immediate_analyze
            else f'已快速上传 {created_count} 个文件。'
        )
        return Response(
            {
                'success': True,
                'message': message,
                'data': {
                    'created_count': created_count,
                    'total_conflicts': total_conflicts,
                    'warnings': warnings,
                },
            }
        )

    def _handle_rename(self, request):
        record_id = (request.data.get('record_id') or '').strip()
        new_title = (request.data.get('new_title') or '').strip()

        if not record_id:
            return Response({'success': False, 'message': '缺少记录ID。'}, status=400)
        if not new_title:
            return Response({'success': False, 'message': '新名称不能为空。'}, status=400)
        if len(new_title) > 255:
            return Response({'success': False, 'message': '新名称长度不能超过255个字符。'}, status=400)

        record = KmlUploadRecord.objects.filter(id=record_id).first()
        if not record:
            return Response({'success': False, 'message': '要重命名的记录不存在。'}, status=404)

        record.title = new_title
        record.save(update_fields=['title', 'updated_at'])
        return Response({'success': True, 'message': f'已重命名为：{new_title}'})

    def _handle_delete(self, request):
        record_id = (request.data.get('record_id') or '').strip()
        if not record_id:
            return Response({'success': False, 'message': '缺少记录ID。'}, status=400)

        record = KmlUploadRecord.objects.filter(id=record_id).first()
        if not record:
            return Response({'success': False, 'message': '要删除的记录不存在。'}, status=404)

        if record.source_file:
            record.source_file.delete(save=False)
        record.delete()
        return Response({'success': True, 'message': 'KML 文件记录已删除。'})

    def _handle_analyze(self, request, threshold):
        records, error_response = self._selected_records(request)
        if error_response:
            return error_response

        force_reanalyze = str(request.data.get('force_reanalyze') or '').lower() in {'1', 'true', 'on', 'yes'}
        if str(request.data.get('async') or '').lower() in {'1', 'true'}:
            job = spatial_jobs.start_kml_job([record.id for record in records], threshold, force_reanalyze)
            return Response({'success': True, 'data': spatial_jobs.public_job(job)}, status=202)

        combined_conflicts, updated_count, failed_count, failed_items = legacy_views._reanalyze_kml_records(
            records,
            threshold,
            use_cache=not force_reanalyze,
        )

        return Response(
            {
                'success': True,
                'message': f'已按阈值 {threshold} 米完成查询，更新 {updated_count} 条记录，识别 {len(combined_conflicts)} 处冲突。',
                'data': {
                    'updated_count': updated_count,
                    'conflict_count': len(combined_conflicts),
                    'conflicts': combined_conflicts,
                    'failed_count': failed_count,
                    'failed_items': failed_items,
                },
            }
        )

    def _handle_export(self, request, threshold, action):
        records, error_response = self._selected_records(request)
        if error_response:
            return error_response

        force_reanalyze = str(request.data.get('force_reanalyze') or '').lower() in {'1', 'true', 'on', 'yes'}
        combined_conflicts, _updated_count, failed_count, failed_items = legacy_views._reanalyze_kml_records(
            records,
            threshold,
            use_cache=not force_reanalyze,
        )
        if failed_count:
            # 导出场景允许部分失败，成功部分仍可继续导出。
            pass

        if action == 'analyze_export_selected':
            return legacy_views._build_conflict_report_csv(combined_conflicts, threshold, records)
        if action == 'export_conflict_kml':
            return legacy_views._build_conflict_sites_kml(combined_conflicts, threshold, records)

        if not combined_conflicts:
            return Response({'success': False, 'message': '所选文件中未发现冲突文物点，无需导出边界。'}, status=400)

        if action == 'export_boundary_points':
            return legacy_views._build_boundary_points_csv(combined_conflicts, records)
        if action == 'export_boundary_kmz':
            return legacy_views._build_boundary_points_kmz(combined_conflicts, records)

        return Response(
            {
                'success': False,
                'message': '未知导出动作。',
                'data': {
                    'failed_count': failed_count,
                    'failed_items': failed_items,
                },
            },
            status=400,
        )


class GisKmlAnalyzeJobAPIView(APIView):
    permission_classes = [IsManagementAdmin]

    def get(self, request, job_id):
        job = spatial_jobs.get_job(job_id)
        if not job or not str(job.get('project_id', '')).startswith('kml:'):
            return Response({'success': False, 'message': '检查任务不存在或已过期，请重新执行。'}, status=404)
        return Response({'success': True, 'data': spatial_jobs.public_job(job)})


class GisOvkmlConvertAPIView(APIView):
    permission_classes = [IsManagementAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload_file = request.FILES.get('ovkml_file')
        input_crs = (request.data.get('input_crs') or 'wgs84').strip()
        output_crs = (request.data.get('output_crs') or 'cgcs2000').strip()
        central_meridian = request.data.get('central_meridian')
        action = (request.data.get('action') or 'convert').strip()
        deduplicate = str(request.data.get('deduplicate') or 'true').lower() in {'1', 'true', 'on', 'yes'}

        if not upload_file:
            return Response({'success': False, 'message': '请先选择 KML/KMZ/OVKML/OVKMZ 文件。'}, status=400)
        if input_crs == 'cgcs2000_proj':
            try:
                central_meridian = float(central_meridian)
            except (TypeError, ValueError):
                return Response({'success': False, 'message': '投影坐标必须填写有效的中央经线。'}, status=400)
        else:
            central_meridian = None

        filename = (upload_file.name or '').lower()
        is_dxf = filename.endswith('.dxf')
        if not (is_dxf or filename.endswith('.kml') or filename.endswith('.ovkml') or filename.endswith('.kmz') or filename.endswith('.ovkmz')):
            return Response({'success': False, 'message': '文件格式不正确，请上传 .dxf/.kml/.kmz/.ovkml/.ovkmz 文件。'}, status=400)

        try:
            raw_content = upload_file.read()
            if is_dxf:
                raw_content, _stats = legacy_views._convert_dxf_bytes_to_kml(
                    raw_content, os.path.splitext(upload_file.name)[0]
                )
                file_format = 'dxf'
            else:
                file_format = None
            records, parsed_format = parse_kml_or_kmz(
                raw_content,
                input_crs=input_crs,
                output_crs=output_crs,
                central_meridian=central_meridian,
            )
            file_format = file_format or parsed_format
        except Exception as exc:
            logger.exception('OVKML坐标转换失败')
            return Response({'success': False, 'message': f'转换解析失败：{exc}'}, status=400)

        if not records:
            return Response({'success': False, 'message': '未提取到 Placemark，请检查文件内容。'}, status=400)

        project_csv, detail_csv = build_csv_outputs(records)

        export_dir = os.path.join(settings.MEDIA_ROOT, 'ovkml_exports')
        os.makedirs(export_dir, exist_ok=True)
        export_id = uuid.uuid4().hex
        project_filename = f'{export_id}_projectaudit.csv'
        detail_filename = f'{export_id}_detail.csv'
        project_path = os.path.join(export_dir, project_filename)
        detail_path = os.path.join(export_dir, detail_filename)

        with open(project_path, 'w', encoding='utf-8-sig', newline='') as project_file:
            project_file.write(project_csv)
        with open(detail_path, 'w', encoding='utf-8-sig', newline='') as detail_file:
            detail_file.write(detail_csv)

        preview_rows = []
        for item in records[:100]:
            preview_rows.append(
                {
                    'project_name': item.project_name,
                    'geometry_type': item.geometry_type,
                    'vertex_count': item.vertex_count,
                    'project_lon': '' if item.target_lon is None else f'{item.target_lon:.10f}',
                    'project_lat': '' if item.target_lat is None else f'{item.target_lat:.10f}',
                    'cgcs2000_x': '' if item.cgcs2000_x is None else f'{item.cgcs2000_x:.3f}',
                    'cgcs2000_y': '' if item.cgcs2000_y is None else f'{item.cgcs2000_y:.3f}',
                    'source_folder': item.source_folder,
                }
            )

        import_count = 0
        skipped_count = 0
        if action == 'import':
            existing_keys = set()
            if deduplicate:
                for item in ProjectAudit.objects.only('project_name', 'project_lon', 'project_lat'):
                    lon_key = '' if item.project_lon is None else f'{item.project_lon:.6f}'
                    lat_key = '' if item.project_lat is None else f'{item.project_lat:.6f}'
                    existing_keys.add((item.project_name.strip(), lon_key, lat_key))

            batch_seen = set()
            to_create = []
            for item in records:
                lon_key = '' if item.target_lon is None else f'{item.target_lon:.6f}'
                lat_key = '' if item.target_lat is None else f'{item.target_lat:.6f}'
                row_key = (item.project_name.strip(), lon_key, lat_key)
                if deduplicate and (row_key in existing_keys or row_key in batch_seen):
                    skipped_count += 1
                    continue
                batch_seen.add(row_key)
                to_create.append(
                    ProjectAudit(
                        project_name=item.project_name,
                        project_unit='',
                        construction_content='',
                        project_scale='',
                        project_coordinates=item.project_coordinates,
                        project_lon=item.target_lon,
                        project_lat=item.target_lat,
                        workflow_status='received',
                        remarks=(
                            f'来源文件夹:{item.source_folder or "-"}; 几何:{item.geometry_type}; '
                            f'顶点:{item.vertex_count}; 导入来源:KML/KMZ转换工具'
                        ),
                        received_date=timezone.now(),
                    )
                )

            if to_create:
                ProjectAudit.objects.bulk_create(to_create)
            import_count = len(to_create)

        return Response(
            {
                'success': True,
                'data': {
                    'total_count': len(records),
                    'preview_rows': preview_rows,
                    'preview_truncated': len(records) > 100,
                    'file_format': file_format,
                    'project_csv_url': f"{settings.MEDIA_URL}ovkml_exports/{project_filename}",
                    'detail_csv_url': f"{settings.MEDIA_URL}ovkml_exports/{detail_filename}",
                    'import_done': action == 'import',
                    'import_count': import_count,
                    'import_skipped_count': skipped_count,
                },
            }
        )
