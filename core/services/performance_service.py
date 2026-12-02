"""看护员月度绩效统计与考核管理。"""
import calendar
import math
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.contrib.auth.models import User
from django.utils import timezone

from core.models import (
    CaretakerPerformanceAssessment,
    CaretakerPerformanceEvent,
    InspectionRecord,
)


INSPECTOR_GROUP = '文物看护员'

CATEGORIES = (
    {
        'key': 'patrol',
        'label': '巡查履职',
        'max_score': 40,
        'rule': '第1、2条',
        'standard': '按文物等级和计划完成巡查；每缺巡1次扣5分，迟漏报每起扣2分。',
        'automatic': True,
    },
    {
        'key': 'reporting',
        'label': '信息上报',
        'max_score': 20,
        'rule': '第2、4条',
        'standard': '记录完整、照片真实有效；记录不规范每起扣2分，照片不真实每起扣5分。',
        'automatic': True,
    },
    {
        'key': 'emergency',
        'label': '应急处置',
        'max_score': 15,
        'rule': '第3、10—12条',
        'standard': '险情和事件报告及时、处置得当；迟报漏报每起扣5—10分，瞒报直接不合格。',
        'automatic': False,
    },
    {
        'key': 'training',
        'label': '学习培训',
        'max_score': 10,
        'rule': '第5、10条',
        'standard': '按时参加培训和例会，掌握法规、业务及应急技能；无故缺席每次扣2分。',
        'automatic': False,
    },
    {
        'key': 'equipment',
        'label': '装备车辆管理',
        'max_score': 10,
        'rule': '第10、11条',
        'standard': '装备、车辆保管维护和使用登记规范；不规范扣2分，造成损坏丢失扣3—5分。',
        'automatic': False,
    },
    {
        'key': 'discipline',
        'label': '宣传与纪律',
        'max_score': 5,
        'rule': '第8—12条',
        'standard': '开展文物保护宣传并遵守保密、兼职报备及工作纪律；违规每次扣1—2分。',
        'automatic': False,
    },
)

REGULATIONS = (
    ('1', '巡查周期与在岗天数', '按文物等级落实巡查频次；重点时段按指令加密巡查。', '巡查履职指标'),
    ('2', '“五要”规范', '勤巡查、细查看、实记录、快报告、稳处置。', '巡查履职、信息上报指标'),
    ('3', '险情处置', '坚持“劝阻、取证、报告”，必要时报公安并确保自身安全。', '第11、12条'),
    ('4', '现场上报', '提交真实水印现场照片；信号受限24小时内补报，禁止代报摆拍。', '第10、11条'),
    ('5', '培训上岗', '新聘人员培训考核合格后上岗，每年至少组织1次集中培训。', '第10条'),
    ('6', '月度与年度考核', '月考核加年度评议，月度优秀占比不超过20%，安全事故不得评优。', '管理依据'),
    ('7', '补助兑现', '基本补助70%，绩效补助30%；年度不合格解除聘用。', '发放依据'),
    ('8', '常规奖励', '优秀通报表扬；设智慧守护奖800元、守护先锋奖500元、优秀巡查奖300元。', '奖励'),
    ('9', '专项奖励', '及时处置重大隐患、制止文物破坏等可即时奖励，不受名额限制。', '加分/奖励'),
    ('10', '轻微违规', '未按周期巡查、迟漏报、失联、离岗等，可扣发当月20%—50%补助。', '扣分/处分'),
    ('11', '严重违规', '险情迟漏报、伪造记录、违规用火用电等，可扣发50%—100%补助并警告。', '重大扣分'),
    ('12', '解除资格', '监守自盗、明知险情瞒报、长期不履职、年度不合格等解除聘用。', '一票否决'),
)

LEVEL_DEFAULT_INTERVAL = {'GB': 7, 'SB': 14, 'XB': 30, 'DS': 30}


class PerformanceError(ValueError):
    pass


def parse_period(value):
    raw = str(value or '').strip()
    try:
        parsed = datetime.strptime(raw[:7], '%Y-%m').date()
    except (TypeError, ValueError) as exc:
        raise PerformanceError('考核月份格式应为 YYYY-MM') from exc
    return parsed.replace(day=1)


def period_bounds(period):
    last_day = calendar.monthrange(period.year, period.month)[1]
    start = timezone.make_aware(datetime.combine(period, datetime.min.time()))
    end = timezone.make_aware(datetime.combine(period.replace(day=last_day), datetime.max.time()))
    return start, end


def inspector_queryset():
    return User.objects.filter(is_active=True, groups__name=INSPECTOR_GROUP).distinct().order_by('username')


def display_name(user):
    return user.first_name or user.username


def _optional_model(model_name):
    try:
        return apps.get_model('core', model_name)
    except LookupError:
        return None


def _inspection_assignments(inspector, start, end):
    model = _optional_model('InspectionAssignment')
    if model is None:
        return []
    return list(
        model.objects.filter(inspector=inspector, created_at__lte=end)
        .select_related('site')
        .order_by('site_id')
    )


def _cycle_interval(site, level_rules, site_rules):
    return site_rules.get(site.id) or level_rules.get(site.level) or LEVEL_DEFAULT_INTERVAL.get(site.level, 30)


def patrol_statistics(inspector, period):
    start, end = period_bounds(period)
    records = list(
        InspectionRecord.objects.filter(inspector=inspector, inspect_time__range=(start, end))
        .select_related('site')
    )
    assignment_items = _inspection_assignments(inspector, start, end)
    assigned_site_count = len(assignment_items)
    expected_visits = 0
    completed_visits = 0
    has_assignment_data = bool(assignment_items)

    if has_assignment_data:
        cycle_rule = _optional_model('InspectionCycleRule')
        level_rules, site_rules = {}, {}
        if cycle_rule is not None:
            for rule in cycle_rule.objects.all():
                if rule.site_id:
                    site_rules[rule.site_id] = rule.interval_days
                elif rule.level:
                    level_rules[rule.level] = rule.interval_days

        record_dates = {}
        for record in records:
            record_dates.setdefault(record.site_id, set()).add(timezone.localtime(record.inspect_time).date())

        last_day = min(end.date(), timezone.localdate())
        for assignment in assignment_items:
            first_active = max(start.date(), timezone.localtime(assignment.created_at).date())
            active_days = max((last_day - first_active).days + 1, 0)
            interval = _cycle_interval(assignment.site, level_rules, site_rules)
            target = math.ceil(active_days / interval) if active_days else 0
            actual = len(record_dates.get(assignment.site_id, set()))
            expected_visits += target
            completed_visits += min(actual, target)

    abnormal_count = sum(not record.is_normal for record in records)
    unresolved_abnormal = sum(not record.is_normal and not (record.issue_details or '').strip() for record in records)
    missing_photo = sum(not bool(record.photo) for record in records)
    missing_location = sum(record.latitude is None or record.longitude is None for record in records)
    incomplete_count = unresolved_abnormal + missing_location
    completion_rate = round(completed_visits / expected_visits * 100, 1) if expected_visits else None
    suggested_patrol = None
    if has_assignment_data and expected_visits:
        suggested_patrol = max(0, 40 - max(expected_visits - completed_visits, 0) * 5)

    suggested_reporting = None
    if records:
        suggested_reporting = max(0, 20 - incomplete_count * 2 - missing_photo * 5)

    return {
        'record_count': len(records),
        'abnormal_count': abnormal_count,
        'assigned_site_count': assigned_site_count,
        'expected_visits': expected_visits,
        'completed_visits': completed_visits,
        'completion_rate': completion_rate,
        'patrol_day_count': InspectionRecord.objects.filter(
            inspector=inspector,
            inspect_time__range=(start, end),
        ).dates('inspect_time', 'day').count(),
        'missing_photo_count': missing_photo,
        'missing_location_count': missing_location,
        'incomplete_issue_count': unresolved_abnormal,
        'suggested_scores': {
            'patrol': suggested_patrol,
            'reporting': suggested_reporting,
        },
    }


def _number(value, label, minimum=0, maximum=100):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PerformanceError(f'{label}必须是数字') from exc
    if result < minimum or result > maximum:
        raise PerformanceError(f'{label}需在 {minimum}-{maximum} 之间')
    return result


def event_totals(events):
    bonus = sum((event.score_delta for event in events if event.score_delta > 0), Decimal('0'))
    deduction = sum((-event.score_delta for event in events if event.score_delta < 0), Decimal('0'))
    return min(bonus, Decimal('10')), deduction


def calculate_result(scores, events, veto_reason):
    category_total = sum((Decimal(str(scores[item['key']])) for item in CATEGORIES), Decimal('0'))
    bonus, deduction = event_totals(events)
    total = max(Decimal('0'), min(Decimal('100'), category_total + bonus - deduction))
    if veto_reason:
        grade, status = '不合格', 'rejected'
    elif total >= 90:
        grade, status = '优秀', 'excellent'
    elif total >= 70:
        grade, status = '合格', 'qualified'
    else:
        grade, status = '不合格', 'unqualified'
    return {
        'category_total': float(category_total),
        'bonus_score': float(bonus),
        'deduction_score': float(deduction),
        'total_score': float(total),
        'grade': grade,
        'grade_status': status,
    }


def _event_payload(event):
    return {
        'id': event.id,
        'inspector_id': event.inspector_id,
        'period': event.period.strftime('%Y-%m'),
        'event_type': event.event_type,
        'event_type_label': event.get_event_type_display(),
        'title': event.title,
        'rule_reference': event.rule_reference,
        'description': event.description,
        'score_delta': float(event.score_delta),
        'subsidy_deduction_percent': event.subsidy_deduction_percent,
        'reward_amount': float(event.reward_amount),
        'occurred_at': event.occurred_at.isoformat(),
    }


def dashboard_payload(period_value, can_modify=False):
    period = parse_period(period_value)
    users = list(inspector_queryset())
    assessments = {
        item.inspector_id: item
        for item in CaretakerPerformanceAssessment.objects.filter(period=period, inspector__in=users)
        .select_related('inspector', 'reviewed_by')
    }
    events_by_inspector = {user.id: [] for user in users}
    for event in CaretakerPerformanceEvent.objects.filter(period=period, inspector__in=users).select_related('inspector'):
        events_by_inspector[event.inspector_id].append(event)

    rows = []
    for user in users:
        stats = patrol_statistics(user, period)
        assessment = assessments.get(user.id)
        default_scores = {item['key']: item['max_score'] for item in CATEGORIES}
        for key, value in stats['suggested_scores'].items():
            if value is not None:
                default_scores[key] = value
        scores = {
            item['key']: (assessment.category_scores.get(item['key'], default_scores[item['key']]) if assessment else default_scores[item['key']])
            for item in CATEGORIES
        }
        scores = {key: float(value) for key, value in scores.items()}
        events = events_by_inspector[user.id]
        veto_reason = assessment.veto_reason if assessment else ''
        result = calculate_result(scores, events, veto_reason)
        rows.append({
            'inspector_id': user.id,
            'inspector_name': display_name(user),
            'username': user.username,
            'scores': scores,
            'veto_reason': veto_reason,
            'review_note': assessment.review_note if assessment else '',
            'is_saved': assessment is not None,
            'is_final': assessment.is_final if assessment else False,
            'reviewed_by': (
                display_name(assessment.reviewed_by)
                if assessment and assessment.reviewed_by
                else None
            ),
            'reviewed_at': assessment.finalized_at.isoformat() if assessment and assessment.finalized_at else None,
            'updated_at': assessment.updated_at.isoformat() if assessment else None,
            'statistics': stats,
            'events': [_event_payload(event) for event in events],
            **result,
        })

    return {
        'period': period.strftime('%Y-%m'),
        'categories': list(CATEGORIES),
        'regulations': [
            {'number': number, 'title': title, 'summary': summary, 'reference': reference}
            for number, title, summary, reference in REGULATIONS
        ],
        'rows': rows,
        'summary': {
            'inspector_count': len(rows),
            'saved_count': sum(row['is_saved'] for row in rows),
            'excellent_count': sum(row['grade'] == '优秀' for row in rows),
            'unqualified_count': sum(row['grade'] == '不合格' for row in rows),
            'total_inspections': sum(row['statistics']['record_count'] for row in rows),
            'average_score': round(sum(row['total_score'] for row in rows) / len(rows), 1) if rows else 0,
        },
        'can_modify': bool(can_modify),
    }


def save_assessment(payload, operator):
    period = parse_period(payload.get('period'))
    try:
        inspector = inspector_queryset().get(pk=int(payload.get('inspector_id')))
    except (TypeError, ValueError, User.DoesNotExist) as exc:
        raise PerformanceError('看护员不存在、已禁用或不在“文物看护员”用户组') from exc

    assessment = CaretakerPerformanceAssessment.objects.filter(period=period, inspector=inspector).first()
    reopen = bool(payload.get('reopen'))
    if assessment and assessment.is_final and not reopen:
        raise PerformanceError('该月考核已定稿；如需修改请先解除定稿')

    raw_scores = payload.get('scores') or {}
    if not isinstance(raw_scores, dict):
        raise PerformanceError('分类得分格式错误')
    scores = {}
    for category in CATEGORIES:
        key = category['key']
        if key not in raw_scores:
            raise PerformanceError(f'请填写“{category["label"]}”得分')
        scores[key] = float(_number(raw_scores[key], category['label'], 0, category['max_score']))

    veto_reason = str(payload.get('veto_reason') or '').strip()[:2000]
    if payload.get('finalize') and not veto_reason:
        assessment_events = CaretakerPerformanceEvent.objects.filter(
            period=period,
            inspector=inspector,
        )
        candidate_result = calculate_result(scores, assessment_events, veto_reason)
        if candidate_result['grade'] == '优秀':
            inspectors = inspector_queryset()
            maximum_excellent = math.floor(inspectors.count() * 0.2)
            other_excellent_ids = []
            for item in CaretakerPerformanceAssessment.objects.filter(
                period=period,
                is_final=True,
            ).exclude(inspector=inspector).select_related('inspector'):
                events = CaretakerPerformanceEvent.objects.filter(
                    period=period,
                    inspector=item.inspector,
                )
                saved_scores = {
                    category['key']: float(item.category_scores[category['key']])
                    for category in CATEGORIES
                }
                if calculate_result(saved_scores, events, item.veto_reason)['grade'] == '优秀':
                    other_excellent_ids.append(item.inspector_id)
            if len(other_excellent_ids) >= maximum_excellent:
                raise PerformanceError(
                    f'优秀名额受20%限制，本月最多 {maximum_excellent} 人（当前已评优秀 {len(other_excellent_ids)} 人）'
                )

    defaults = {
        'category_scores': scores,
        'veto_reason': veto_reason,
        'review_note': str(payload.get('review_note') or '').strip()[:2000],
        'reviewed_by': operator,
        'is_final': bool(payload.get('finalize')),
        'finalized_at': timezone.now() if payload.get('finalize') else None,
    }
    CaretakerPerformanceAssessment.objects.update_or_create(
        inspector=inspector,
        period=period,
        defaults=defaults,
    )
    return '月度绩效考核已定稿' if defaults['is_final'] else '月度绩效考核已保存'


def add_event(payload, operator):
    period = parse_period(payload.get('period'))
    try:
        inspector = inspector_queryset().get(pk=int(payload.get('inspector_id')))
    except (TypeError, ValueError, User.DoesNotExist) as exc:
        raise PerformanceError('看护员不存在、已禁用或不在“文物看护员”用户组') from exc

    assessment = CaretakerPerformanceAssessment.objects.filter(period=period, inspector=inspector, is_final=True).first()
    if assessment:
        raise PerformanceError('该月考核已定稿，请先解除定稿再登记事件')

    event_type = str(payload.get('event_type') or '').strip()
    if event_type not in dict(CaretakerPerformanceEvent.TYPE_CHOICES):
        raise PerformanceError('事件类型无效')
    title = str(payload.get('title') or '').strip()
    if not title:
        raise PerformanceError('请输入事件名称')
    score_delta = _number(payload.get('score_delta', 0), '考核加减分', -20, 10)
    if event_type == CaretakerPerformanceEvent.TYPE_REWARD and score_delta < 0:
        raise PerformanceError('奖励事件不能录入负分')
    if event_type == CaretakerPerformanceEvent.TYPE_VIOLATION and score_delta > 0:
        raise PerformanceError('违规事件不能录入加分')
    try:
        deduction = int(payload.get('subsidy_deduction_percent') or 0)
    except (TypeError, ValueError) as exc:
        raise PerformanceError('补助扣发比例必须是整数') from exc
    if not 0 <= deduction <= 100:
        raise PerformanceError('补助扣发比例需在 0-100 之间')
    reward_amount = _number(payload.get('reward_amount', 0), '奖励金额', 0, 1000000)
    occurred_at_raw = str(payload.get('occurred_at') or '').strip()
    try:
        occurred_at = date.fromisoformat(occurred_at_raw)
    except ValueError as exc:
        raise PerformanceError('发生日期格式无效') from exc
    if (occurred_at.year, occurred_at.month) != (period.year, period.month):
        raise PerformanceError('事件发生日期必须属于所选考核月份')

    CaretakerPerformanceEvent.objects.create(
        inspector=inspector,
        period=period,
        event_type=event_type,
        title=title[:200],
        rule_reference=str(payload.get('rule_reference') or '').strip()[:100],
        description=str(payload.get('description') or '').strip()[:2000],
        score_delta=score_delta,
        subsidy_deduction_percent=deduction if event_type == CaretakerPerformanceEvent.TYPE_VIOLATION else 0,
        reward_amount=reward_amount if event_type == CaretakerPerformanceEvent.TYPE_REWARD else 0,
        occurred_at=occurred_at,
        created_by=operator,
    )
    return '绩效奖惩事件已登记'


def delete_event(payload, operator):
    try:
        event = CaretakerPerformanceEvent.objects.select_related('inspector').get(pk=int(payload.get('event_id')))
    except (TypeError, ValueError, CaretakerPerformanceEvent.DoesNotExist) as exc:
        raise PerformanceError('奖惩事件不存在') from exc
    if CaretakerPerformanceAssessment.objects.filter(
        period=event.period,
        inspector=event.inspector,
        is_final=True,
    ).exists():
        raise PerformanceError('该月考核已定稿，不能删除奖惩事件')
    event.delete()
    return '绩效奖惩事件已删除'


def handle_action(payload, operator):
    action = str((payload or {}).get('action') or '').strip()
    if action == 'save_assessment':
        return save_assessment(payload, operator)
    if action == 'reopen':
        return save_assessment({**payload, 'reopen': True, 'finalize': False}, operator)
    if action == 'add_event':
        return add_event(payload, operator)
    if action == 'delete_event':
        return delete_event(payload, operator)
    raise PerformanceError('未知操作')
