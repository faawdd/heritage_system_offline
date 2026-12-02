<template>
  <section v-loading="loading" class="performance-page">
    <header class="page-header performance-header">
      <div>
        <h1>看护员绩效管理</h1>
        <p>联动月度巡查记录，按制度完成六类计分、奖惩台账与一票否决审核</p>
      </div>
      <div class="period-tools">
        <el-date-picker
          v-model="selectedMonth"
          type="month"
          value-format="YYYY-MM"
          :clearable="false"
          aria-label="考核月份"
          @change="load"
        />
        <el-button @click="load">刷新</el-button>
      </div>
    </header>

    <el-alert
      v-if="!data.can_modify"
      title="当前角色仅可查看绩效考核结果"
      type="info"
      :closable="false"
      show-icon
    />

    <div class="summary-grid top-space">
      <div class="summary-card">
        <span>在岗看护员</span>
        <strong>{{ data.summary.inspector_count }}</strong>
        <small>文物看护员用户组</small>
      </div>
      <div class="summary-card">
        <span>本月巡查记录</span>
        <strong>{{ data.summary.total_inspections }}</strong>
        <small>与巡查模块实时联动</small>
      </div>
      <div class="summary-card">
        <span>月均绩效分</span>
        <strong>{{ Number(data.summary.average_score || 0).toFixed(1) }}</strong>
        <small>六类得分及奖惩事件合计</small>
      </div>
      <div class="summary-card">
        <span>优秀 / 不合格</span>
        <strong>{{ data.summary.excellent_count }} / {{ data.summary.unqualified_count }}</strong>
        <small>优秀比例由管理员在定稿时把关</small>
      </div>
    </div>

    <div class="card top-space">
      <div class="card-heading">
        <div>
          <h3>月度考核汇总</h3>
          <p>自动分仅作为建议，定稿前应结合抽查、电话查岗、培训和日常表现复核；优秀名额不超过20%。</p>
        </div>
        <el-tag type="info">已保存 {{ data.summary.saved_count }} / {{ data.summary.inspector_count }}</el-tag>
      </div>
      <el-table :data="filteredRows" stripe row-key="inspector_id">
        <el-table-column prop="inspector_name" label="看护员" min-width="130" />
        <el-table-column label="巡查联动" min-width="220">
          <template #default="{ row }">
            <div class="linkage-cell">
              <span>记录 {{ row.statistics.record_count }} 次 · 实际巡护 {{ row.statistics.patrol_day_count }} 天</span>
              <span>
                分配 {{ row.statistics.assigned_site_count }} 点
                <template v-if="row.statistics.expected_visits">
                  · 完成 {{ row.statistics.completed_visits }}/{{ row.statistics.expected_visits }} 次
                </template>
              </span>
              <el-progress
                v-if="row.statistics.completion_rate !== null"
                :percentage="row.statistics.completion_rate"
                :stroke-width="7"
                :status="row.statistics.completion_rate >= 100 ? 'success' : 'warning'"
              />
              <span v-else class="muted">未配置巡查分配，频次需人工核定</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="异常与证据" min-width="165">
          <template #default="{ row }">
            <el-tag v-if="row.statistics.abnormal_count" type="warning">
              异常 {{ row.statistics.abnormal_count }}
            </el-tag>
            <span v-else class="muted">无异常记录</span>
            <div class="muted evidence-line">
              缺照片 {{ row.statistics.missing_photo_count }} · 缺定位 {{ row.statistics.missing_location_count }}
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="total_score" label="总分" width="90" align="center">
          <template #default="{ row }"><strong>{{ Number(row.total_score).toFixed(1) }}</strong></template>
        </el-table-column>
        <el-table-column label="等次" width="105" align="center">
          <template #default="{ row }">
            <el-tag :type="gradeType(row.grade_status)">{{ row.grade }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="105" align="center">
          <template #default="{ row }">
            <el-tag :type="row.is_final ? 'success' : row.is_saved ? 'warning' : 'info'" effect="plain">
              {{ row.is_final ? '已定稿' : row.is_saved ? '草稿' : '未考核' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="奖惩事件" width="100" align="center">
          <template #default="{ row }">{{ row.events.length }} 项</template>
        </el-table-column>
        <el-table-column label="操作" width="140" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click="openAssessment(row)">
              {{ data.can_modify ? (row.is_final ? '查看 / 解除定稿' : '评分与审核') : '查看详情' }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!data.rows.length" description="当前系统没有“文物看护员”用户组成员" />
    </div>

    <div class="card top-space">
      <div class="card-heading">
        <div>
          <h3>制度条款与系统映射</h3>
          <p>考核结果、奖惩事件和制度条款应同时留痕，页面依据《鄯善县文物看护员工作规范和奖惩规定（试行）》。</p>
        </div>
      </div>
      <el-collapse>
        <el-collapse-item v-for="item in data.regulations" :key="item.number" :title="`第${item.number}条  ${item.title}`">
          <div class="rule-summary">{{ item.summary }}</div>
          <div class="muted">系统执行参考：{{ item.reference }}</div>
        </el-collapse-item>
      </el-collapse>
    </div>

    <el-dialog v-model="assessmentVisible" :title="`${currentRow?.inspector_name || ''} · ${selectedMonth} 绩效考核`" width="1080px" destroy-on-close>
      <div v-if="currentRow" class="assessment-layout">
        <div class="metric-panel">
          <div class="score-head">
            <div>
              <span class="score-kicker">实时预览</span>
              <div class="score-total">
                {{ preview.total_score.toFixed(1) }}
                <el-tag :type="gradeType(preview.grade_status)">{{ preview.grade }}</el-tag>
              </div>
            </div>
            <div class="score-detail">
              <span>分类 {{ preview.category_total.toFixed(1) }}</span>
              <span>加分 +{{ preview.bonus_score.toFixed(1) }}</span>
              <span>扣分 -{{ preview.deduction_score.toFixed(1) }}</span>
            </div>
          </div>

          <el-alert
            class="assessment-note"
            title="巡查履职与信息上报已参考本月巡查记录自动给出建议分；其他指标需结合实地抽查、培训、查岗和车辆装备台账人工核定。"
            type="info"
            :closable="false"
          />

          <div v-for="category in data.categories" :key="category.key" class="metric-item">
            <div class="metric-copy">
              <div class="metric-title">
                <strong>{{ category.label }}</strong>
                <el-tag size="small" effect="plain">{{ category.rule }}</el-tag>
                <el-tag v-if="category.automatic" size="small" type="success" effect="plain">巡查联动</el-tag>
              </div>
              <p>{{ category.standard }}</p>
              <button
                v-if="category.automatic && suggestion(category.key) !== null && canEdit"
                type="button"
                class="suggestion-btn"
                @click="draft.scores[category.key] = suggestion(category.key)"
              >
                采用建议 {{ suggestion(category.key) }} 分
              </button>
            </div>
            <el-input-number
              v-model="draft.scores[category.key]"
              :min="0"
              :max="category.max_score"
              :precision="1"
              :disabled="!canEdit"
              controls-position="right"
            />
            <span class="score-max">/ {{ category.max_score }}</span>
          </div>

          <el-form label-width="96px" class="assessment-form">
            <el-form-item label="一票否决">
              <el-switch
                v-model="hasVeto"
                :disabled="!canEdit"
                active-text="直接评为不合格"
                inactive-text="无"
              />
            </el-form-item>
            <el-form-item v-if="hasVeto" label="否决原因" required>
              <el-input
                v-model="draft.veto_reason"
                type="textarea"
                :rows="3"
                :disabled="!canEdit"
                placeholder="说明瞒报、严重伪造、监守自盗、责任事故等事实及制度条款"
              />
            </el-form-item>
            <el-form-item label="考核说明">
              <el-input
                v-model="draft.review_note"
                type="textarea"
                :rows="4"
                :disabled="!canEdit"
                placeholder="记录实地抽查、电话查岗、培训、整改、奖励等复核情况"
              />
            </el-form-item>
          </el-form>
        </div>

        <aside class="event-panel">
          <div class="event-heading">
            <div>
              <h3>奖惩与责任事件</h3>
              <p>加分合计超过10分时仅按10分计入。</p>
            </div>
            <el-button v-if="canEdit" type="primary" size="small" @click="eventVisible = true">登记事件</el-button>
          </div>
          <el-timeline v-if="currentRow.events.length">
            <el-timeline-item
              v-for="event in currentRow.events"
              :key="event.id"
              :type="event.event_type === 'reward' ? 'success' : 'danger'"
              :timestamp="event.occurred_at"
            >
              <div class="event-title-row">
                <strong>{{ event.title }}</strong>
                <el-button v-if="canEdit" link type="danger" size="small" @click="removeEvent(event)">删除</el-button>
              </div>
              <p>{{ event.description || '未填写事件说明' }}</p>
              <div class="event-meta">
                <el-tag size="small">{{ event.rule_reference || '未标条款' }}</el-tag>
                <el-tag size="small" :type="event.score_delta >= 0 ? 'success' : 'danger'">
                  {{ event.score_delta >= 0 ? '+' : '' }}{{ event.score_delta }}分
                </el-tag>
                <span v-if="event.subsidy_deduction_percent">扣补助 {{ event.subsidy_deduction_percent }}%</span>
                <span v-if="event.reward_amount">奖励 {{ event.reward_amount }}元</span>
              </div>
            </el-timeline-item>
          </el-timeline>
          <el-empty v-else description="本月暂无奖惩事件" :image-size="70" />
        </aside>
      </div>

      <template #footer>
        <el-button @click="assessmentVisible = false">关闭</el-button>
        <el-button v-if="data.can_modify && currentRow?.is_final" type="warning" :loading="saving" @click="reopenAssessment">
          解除定稿
        </el-button>
        <template v-else-if="data.can_modify">
          <el-button :loading="saving" @click="saveAssessment(false)">保存草稿</el-button>
          <el-button type="primary" :loading="saving" @click="saveAssessment(true)">复核并定稿</el-button>
        </template>
      </template>
    </el-dialog>

    <el-dialog v-model="eventVisible" title="登记绩效奖惩事件" width="620px" append-to-body destroy-on-close>
      <el-form :model="eventForm" label-width="110px">
        <el-form-item label="事件类型" required>
          <el-radio-group v-model="eventForm.event_type">
            <el-radio-button value="reward">奖励 / 加分</el-radio-button>
            <el-radio-button value="violation">违规 / 扣分</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="事件名称" required><el-input v-model="eventForm.title" /></el-form-item>
        <el-form-item label="制度条款"><el-input v-model="eventForm.rule_reference" placeholder="如：第9条、第11条" /></el-form-item>
        <el-form-item label="发生日期" required>
          <el-date-picker v-model="eventForm.occurred_at" type="date" value-format="YYYY-MM-DD" :disabled-date="outsideMonth" />
        </el-form-item>
        <el-form-item label="考核分值">
          <el-input-number v-model="eventForm.score_delta" :min="eventForm.event_type === 'reward' ? 0 : -20" :max="eventForm.event_type === 'reward' ? 10 : 0" :precision="1" />
          <span class="form-hint">奖励加分总计最多计入10分</span>
        </el-form-item>
        <el-form-item v-if="eventForm.event_type === 'violation'" label="扣补助比例">
          <el-input-number v-model="eventForm.subsidy_deduction_percent" :min="0" :max="100" /> %
        </el-form-item>
        <el-form-item v-if="eventForm.event_type === 'reward'" label="奖励金额">
          <el-input-number v-model="eventForm.reward_amount" :min="0" :max="1000000" :precision="2" /> 元
        </el-form-item>
        <el-form-item label="事件说明">
          <el-input v-model="eventForm.description" type="textarea" :rows="4" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="eventVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="addEvent">保存事件</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import dayjs from 'dayjs'
import { ElMessage, ElMessageBox } from 'element-plus'
import { fetchCaretakerPerformance, updateCaretakerPerformance } from '../../api/inspectionApi'

const todayMonth = dayjs().format('YYYY-MM')
const selectedMonth = ref(todayMonth)
const loading = ref(false)
const saving = ref(false)
const assessmentVisible = ref(false)
const eventVisible = ref(false)
const currentInspectorId = ref(null)
const hasVeto = ref(false)
const data = reactive({
  period: todayMonth,
  categories: [],
  regulations: [],
  rows: [],
  summary: { inspector_count: 0, saved_count: 0, excellent_count: 0, unqualified_count: 0, total_inspections: 0, average_score: 0 },
  can_modify: false
})
const draft = reactive({ scores: {}, veto_reason: '', review_note: '' })
const eventForm = reactive({
  event_type: 'reward',
  title: '',
  rule_reference: '',
  occurred_at: `${todayMonth}-01`,
  score_delta: 0,
  subsidy_deduction_percent: 0,
  reward_amount: 0,
  description: ''
})

const filteredRows = computed(() => data.rows)
const currentRow = computed(() => data.rows.find(row => row.inspector_id === currentInspectorId.value) || null)
const canEdit = computed(() => data.can_modify && !currentRow.value?.is_final)
const preview = computed(() => {
  const categoryTotal = data.categories.reduce((sum, item) => sum + Number(draft.scores[item.key] || 0), 0)
  const events = currentRow.value?.events || []
  const bonus = Math.min(10, events.filter(item => item.score_delta > 0).reduce((sum, item) => sum + Number(item.score_delta), 0))
  const deduction = events.filter(item => item.score_delta < 0).reduce((sum, item) => sum - Number(item.score_delta), 0)
  const total = Math.max(0, Math.min(100, categoryTotal + bonus - deduction))
  const grade = hasVeto.value ? '不合格' : total >= 90 ? '优秀' : total >= 70 ? '合格' : '不合格'
  return {
    category_total: categoryTotal,
    bonus_score: bonus,
    deduction_score: deduction,
    total_score: total,
    grade,
    grade_status: hasVeto.value || total < 70 ? 'unqualified' : total >= 90 ? 'excellent' : 'qualified'
  }
})

watch(selectedMonth, (value) => {
  eventForm.occurred_at = `${value}-01`
})

function gradeType(status) {
  if (status === 'excellent') return 'success'
  if (status === 'qualified') return 'primary'
  return 'danger'
}

function suggestion(key) {
  return currentRow.value?.statistics?.suggested_scores?.[key] ?? null
}

async function load() {
  loading.value = true
  try {
    const result = await fetchCaretakerPerformance({ period: selectedMonth.value })
    if (!result.success) throw new Error(result.message || '加载绩效数据失败')
    Object.assign(data, result.data)
    if (assessmentVisible.value && currentInspectorId.value) {
      openAssessment(currentRow.value, true)
    }
  } catch (error) {
    ElMessage.error(error.message || '加载失败')
  } finally {
    loading.value = false
  }
}

function openAssessment(row, preserveDialog = false) {
  if (!row) return
  currentInspectorId.value = row.inspector_id
  Object.keys(draft.scores).forEach(key => delete draft.scores[key])
  Object.assign(draft.scores, row.scores)
  draft.veto_reason = row.veto_reason || ''
  draft.review_note = row.review_note || ''
  hasVeto.value = Boolean(row.veto_reason)
  if (!preserveDialog) assessmentVisible.value = true
}

async function saveAssessment(finalize) {
  if (!currentRow.value) return
  if (hasVeto.value && !draft.veto_reason.trim()) {
    ElMessage.warning('请填写一票否决原因')
    return
  }
  if (finalize) {
    try {
      await ElMessageBox.confirm(
        `将定稿 ${currentRow.value.inspector_name} 的${selectedMonth.value}考核，定稿后需先解除定稿才能修改，是否继续？`,
        '绩效定稿',
        { type: 'warning' }
      )
    } catch {
      return
    }
  }
  await submitAction({
    action: 'save_assessment',
    period: selectedMonth.value,
    inspector_id: currentRow.value.inspector_id,
    scores: draft.scores,
    veto_reason: hasVeto.value ? draft.veto_reason : '',
    review_note: draft.review_note,
    finalize
  })
}

async function reopenAssessment() {
  if (!currentRow.value) return
  try {
    await ElMessageBox.confirm('解除定稿后将恢复为草稿，可重新评分，是否继续？', '解除定稿', { type: 'warning' })
  } catch {
    return
  }
  await submitAction({
    action: 'reopen',
    period: selectedMonth.value,
    inspector_id: currentRow.value.inspector_id,
    scores: currentRow.value.scores,
    veto_reason: currentRow.value.veto_reason,
    review_note: currentRow.value.review_note
  })
}

async function submitAction(payload) {
  saving.value = true
  try {
    const result = await updateCaretakerPerformance(payload)
    if (!result.success) throw new Error(result.message || '保存失败')
    ElMessage.success(result.message || '操作成功')
    await load()
  } catch (error) {
    ElMessage.error(error.message || '操作失败')
  } finally {
    saving.value = false
  }
}

async function addEvent() {
  if (!currentRow.value) return
  if (!eventForm.title.trim()) {
    ElMessage.warning('请输入事件名称')
    return
  }
  const score = Number(eventForm.score_delta || 0)
  if (eventForm.event_type === 'reward' && score < 0) {
    ElMessage.warning('奖励事件不能录入负分')
    return
  }
  if (eventForm.event_type === 'violation' && score > 0) {
    ElMessage.warning('违规事件不能录入加分')
    return
  }
  await submitAction({
    action: 'add_event',
    period: selectedMonth.value,
    inspector_id: currentRow.value.inspector_id,
    ...eventForm
  })
  eventVisible.value = false
  Object.assign(eventForm, {
    event_type: 'reward',
    title: '',
    rule_reference: '',
    occurred_at: `${selectedMonth.value}-01`,
    score_delta: 0,
    subsidy_deduction_percent: 0,
    reward_amount: 0,
    description: ''
  })
}

async function removeEvent(event) {
  try {
    await ElMessageBox.confirm(`删除“${event.title}”奖惩事件？`, '删除事件', { type: 'warning' })
  } catch {
    return
  }
  await submitAction({ action: 'delete_event', event_id: event.id })
}

function outsideMonth(value) {
  return dayjs(value).format('YYYY-MM') !== selectedMonth.value
}

load()
</script>

<style scoped>
.performance-page {
  padding-bottom: 24px;
}

.performance-header,
.period-tools,
.card-heading,
.score-head,
.event-heading,
.event-title-row,
.event-meta,
.metric-title {
  display: flex;
  align-items: center;
}

.performance-header,
.card-heading,
.score-head,
.event-heading,
.event-title-row {
  justify-content: space-between;
}

.performance-header {
  gap: 20px;
}

.performance-header p,
.card-heading p,
.event-heading p,
.metric-copy p {
  color: var(--muted);
  margin: 6px 0 0;
}

.period-tools {
  gap: 10px;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(180px, 1fr));
  gap: 14px;
}

.summary-card {
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  box-shadow: 0 8px 24px rgba(44, 85, 135, 0.06);
}

.summary-card span,
.summary-card small {
  display: block;
  color: var(--muted);
}

.summary-card strong {
  display: block;
  margin: 8px 0 5px;
  font-size: 28px;
  color: var(--accent);
}

.linkage-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.muted,
.evidence-line {
  color: var(--muted);
}

.evidence-line {
  margin-top: 6px;
  font-size: 12px;
}

.rule-summary {
  line-height: 1.8;
}

.assessment-layout {
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(280px, 0.85fr);
  gap: 22px;
}

.score-head {
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: linear-gradient(135deg, color-mix(in srgb, var(--accent) 12%, var(--surface)), var(--surface));
}

.score-kicker {
  color: var(--muted);
  font-size: 12px;
}

.score-total {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 3px;
  font-size: 34px;
  font-weight: 700;
}

.score-detail {
  display: grid;
  gap: 5px;
  color: var(--muted);
  text-align: right;
}

.assessment-note {
  margin: 14px 0 8px;
}

.metric-item {
  display: grid;
  grid-template-columns: 1fr 132px 42px;
  align-items: center;
  gap: 10px;
  padding: 15px 0;
  border-bottom: 1px solid var(--line);
}

.metric-title {
  justify-content: flex-start;
  gap: 7px;
}

.metric-copy p {
  line-height: 1.6;
  font-size: 12px;
}

.suggestion-btn {
  padding: 0;
  border: 0;
  background: none;
  color: var(--el-color-primary);
  cursor: pointer;
  font-size: 12px;
}

.score-max {
  color: var(--muted);
}

.assessment-form {
  margin-top: 18px;
}

.event-panel {
  padding: 18px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: color-mix(in srgb, var(--bg) 40%, var(--surface));
}

.event-heading {
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 16px;
}

.event-heading h3 {
  margin: 0;
}

.event-title-row {
  align-items: flex-start;
  gap: 8px;
}

.event-title-row p {
  margin: 6px 0;
}

.event-meta {
  flex-wrap: wrap;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.form-hint {
  margin-left: 8px;
  color: var(--muted);
  font-size: 12px;
}

@media (max-width: 1100px) {
  .summary-grid {
    grid-template-columns: repeat(2, minmax(180px, 1fr));
  }

  .assessment-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 760px) {
  .performance-header {
    align-items: flex-start;
    flex-direction: column;
  }

  .summary-grid {
    grid-template-columns: 1fr;
  }

  .metric-item {
    grid-template-columns: 1fr auto;
  }

  .score-max {
    display: none;
  }
}
</style>
