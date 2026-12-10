<template>
  <section>
    <header class="page-header">
      <h1>数据管理</h1>
      <p>在线版与离线版数据同步，以及从四普系统全量导入不可移动文物数据</p>
    </header>

    <div class="card top-space">
      <div class="storage-heading">
        <div>
          <h3>本机存储状态</h3>
          <p class="hint">数据目录：{{ storage?.user_data_path || '正在读取…' }}</p>
        </div>
        <div class="storage-actions">
          <el-button :loading="storageLoading" @click="loadStorageStatus">刷新状态</el-button>
          <el-button
            v-if="isDesktop"
            type="danger"
            :disabled="running"
            @click="clearLocalData"
          >
            清空本机所有数据
          </el-button>
        </div>
      </div>
      <el-alert
        v-if="isDesktop"
        title="清空操作会删除本机数据库、四普档案及附件、地图、备份、日志、配置和应用缓存，随后重启并进入首次配置。操作不可恢复。"
        type="warning"
        :closable="false"
        show-icon
        class="storage-alert"
      />
      <div v-if="storage" class="storage-grid">
        <div class="storage-summary">
          <span>已统计数据占用</span>
          <strong>{{ formatBytes(storage.total_bytes) }}</strong>
        </div>
        <div class="storage-summary">
          <span>所在磁盘可用空间</span>
          <strong>{{ formatBytes(storage.disk_free_bytes) }}</strong>
        </div>
        <div v-for="item in storage.items" :key="item.name" class="storage-item">
          <div class="storage-item-heading">
            <strong>{{ item.name }}</strong>
            <span>{{ item.exists ? formatBytes(item.size_bytes) : '尚未创建' }}</span>
          </div>
          <code>{{ item.path }}</code>
        </div>
      </div>
      <el-alert v-if="storageError" type="error" :title="storageError" show-icon class="storage-alert" />
    </div>

    <DataSyncPanel class="card top-space" />

    <div class="card top-space">
      <h3>四普系统文物数据全量导入</h3>
      <p class="hint">
        从四普系统一次性导入不可移动文物管理所需的全部数据：基本信息、文物构成、矢量范围（本体/保护区/建设控制地带）、
        照片、图纸、其他资料、关联专项等，按四普记录 ID 幂等写入，可重复执行。
        Cookie 需手动从浏览器登录四普系统后，通过开发者工具的网络请求中复制 Cookie 请求头粘贴到下方；
        导入任务在后台分页（四普单页上限 90 条）并发抓取，避免长耗时请求触发网关超时。
      </p>

      <el-form label-width="140px" style="max-width: 760px">
        <el-form-item label="四普 Cookie" required>
          <el-input
            v-model="form.cookie"
            type="textarea"
            :rows="3"
            placeholder="粘贴四普系统登录后的 Cookie 请求头"
            :disabled="running"
          />
        </el-form-item>

        <el-form-item label="导入范围">
          <el-radio-group v-model="form.scope" :disabled="running">
            <el-radio label="missing">仅导入尚未导入的文物点</el-radio>
            <el-radio label="all">全部文物点（刷新已导入数据）</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="文物类别">
          <el-select v-model="form.category" style="width: 240px" :disabled="running">
            <el-option v-for="item in categoryOptions" :key="item.value" :label="item.label" :value="item.value" />
          </el-select>
        </el-form-item>

        <el-form-item label="行政区划代码">
          <el-input v-model="form.region_code" placeholder="留空：区县账号自动使用所属区县" style="max-width: 420px" :disabled="running" />
          <div class="hint">留空时自动识别账号：区县审定端账号只导入本区县数据（列表接口按 userCounty 过滤）；市/省级账号留空导入账号可见全部，也可填 6 位县级代码或市州/省前缀过滤。</div>
        </el-form-item>

        <el-form-item label="导入内容">
          <el-checkbox-group v-model="form.modules" :disabled="running">
            <el-checkbox v-for="item in moduleOptions" :key="item.value" :label="item.value">{{ item.label }}</el-checkbox>
          </el-checkbox-group>
          <div class="hint">基本信息与封面（含行政区划、保护级别、权属、简介等）始终导入。</div>
        </el-form-item>

        <el-form-item label="附件文件">
          <el-radio-group v-model="form.file_mode" :disabled="running">
            <el-radio label="none">仅导入元数据（不下载文件）</el-radio>
            <el-radio label="cover">仅下载每处文物封面图（推荐）</el-radio>
            <el-radio label="photos">下载照片原图</el-radio>
            <el-radio label="all">下载照片、图纸、资料中的图片</el-radio>
          </el-radio-group>
          <div class="hint">
            四普原图单张约 3MB，全量下载可能占用数百 GB 磁盘且耗时很长，请确认磁盘空间；PDF 等非图片附件四普不提供下载，仅保存元数据。
          </div>
        </el-form-item>

        <el-form-item label="更新已有文物点边界">
          <el-switch v-model="form.sync_sites" :disabled="running" />
          <div class="hint">档案始终按四普编号关联到不可移动文物管理、文物一张图和 KML 检查；新文物点同时保存已导入的边界。此开关仅控制是否更新已有文物点的本体/保护区/建控地带边界。</div>
        </el-form-item>

        <el-form-item label="并发线程数">
          <el-input-number v-model="form.max_workers" :min="1" :max="16" :disabled="running" />
          <div class="hint">页内并发请求四普系统的线程数，数值越大速度越快，但对目标服务器压力也越大。</div>
        </el-form-item>

        <el-form-item label="试跑数量限制">
          <el-input-number v-model="form.limit" :min="0" :max="100000" :disabled="running" />
          <div class="hint">建议首次先填写较小数值（如 10）验证 Cookie 有效后，再置 0 全量导入。</div>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="starting" :disabled="running" @click="startImport">开始导入</el-button>
        </el-form-item>
      </el-form>
    </div>

    <div class="card top-space" v-if="progress.job_id">
      <h3>导入进度</h3>
      <el-progress
        :percentage="progressPercentage"
        :status="progressBarStatus"
        :stroke-width="18"
        :text-inside="true"
      />
      <div class="stats-grid top-space">
        <div class="stat-card">
          <p class="stat-title">状态</p>
          <p class="stat-value">{{ statusLabel }}</p>
        </div>
        <div class="stat-card">
          <p class="stat-title">已处理 / 总数</p>
          <p class="stat-value">{{ progress.processed }} / {{ progress.total }}</p>
        </div>
        <div class="stat-card">
          <p class="stat-title">成功写入</p>
          <p class="stat-value">{{ progress.matched }}</p>
        </div>
        <div class="stat-card">
          <p class="stat-title">失败</p>
          <p class="stat-value">{{ progress.failed_count }}</p>
        </div>
        <div v-for="item in statItems" :key="item.key" class="stat-card">
          <p class="stat-title">{{ item.label }}</p>
          <p class="stat-value">{{ progress.stats[item.key] || 0 }}</p>
        </div>
      </div>

      <el-alert
        v-if="progress.status === 'failed'"
        type="error"
        :title="`导入失败：${progress.error_message || '未知错误'}`"
        show-icon
        class="top-space"
      />

      <div class="top-space" v-if="(progress.failed || []).length">
        <h4>导入失败的文物点</h4>
        <el-table :data="progress.failed" stripe size="small" max-height="260">
          <el-table-column prop="code" label="四普编码" width="140" />
          <el-table-column prop="name" label="文物名称" min-width="180" />
          <el-table-column prop="error" label="失败原因" min-width="260" />
        </el-table>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  fetchLocalStorageStatus,
  fetchSipuBoundaryImportStatus,
  startSipuBoundaryImport
} from '../../../api/system/systemApi'
import DataSyncPanel from '../../../components/system/DataSyncPanel.vue'

const starting = ref(false)
const running = ref(false)
const storage = ref(null)
const isDesktop = computed(() => Boolean(storage.value?.desktop && window.desktopMeta?.runtime === 'electron'))
const storageError = ref('')
const storageLoading = ref(false)
let pollTimer = null

const categoryOptions = [
  { value: '', label: '全部类别' },
  { value: '0100', label: '古文化遗址' },
  { value: '0200', label: '古墓葬' },
  { value: '0300', label: '古建筑' },
  { value: '0400', label: '石窟寺及石刻' },
  { value: '0500', label: '近现代重要史迹及代表性建筑' },
  { value: '0600', label: '其他' }
]

const moduleOptions = [
  { value: 'constitute', label: '文物构成' },
  { value: 'points', label: '测点坐标' },
  { value: 'boundary', label: '矢量范围' },
  { value: 'photos', label: '照片' },
  { value: 'drawings', label: '图纸' },
  { value: 'materials', label: '其他资料' },
  { value: 'related', label: '关联专项/三普对应' }
]

const statItems = [
  { key: 'created', label: '新增文物' },
  { key: 'updated', label: '更新文物' },
  { key: 'constituents', label: '文物构成' },
  { key: 'points', label: '测点坐标' },
  { key: 'photos', label: '照片' },
  { key: 'drawings', label: '图纸' },
  { key: 'materials', label: '其他资料' },
  { key: 'relations', label: '关联记录' },
  { key: 'sites_synced', label: '同步边界的文物点' }
]

const form = reactive({
  cookie: '',
  scope: 'missing',
  category: '',
  region_code: '',
  modules: moduleOptions.map((item) => item.value),
  file_mode: 'cover',
  sync_sites: true,
  max_workers: 6,
  limit: 0
})

const progress = reactive({
  job_id: '',
  status: '',
  total: 0,
  processed: 0,
  matched: 0,
  failed_count: 0,
  failed: [],
  stats: {},
  error_message: ''
})

const progressPercentage = computed(() => {
  if (!progress.total) return 0
  return Math.min(100, Math.round((progress.processed / progress.total) * 100))
})

const progressBarStatus = computed(() => {
  if (progress.status === 'success') return 'success'
  if (progress.status === 'failed') return 'exception'
  return ''
})

const statusLabel = computed(() => {
  const map = { running: '进行中', success: '已完成', failed: '失败' }
  return map[progress.status] || '-'
})

function formatBytes(value) {
  const bytes = Number(value) || 0
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let amount = bytes / 1024
  let unitIndex = 0
  while (amount >= 1024 && unitIndex < units.length - 1) {
    amount /= 1024
    unitIndex += 1
  }
  return `${amount.toFixed(2)} ${units[unitIndex]}`
}

async function loadStorageStatus() {
  storageLoading.value = true
  storageError.value = ''
  try {
    const response = await fetchLocalStorageStatus()
    if (!response.success) throw new Error(response.message || '读取本机存储状态失败')
    storage.value = response.data
  } catch (error) {
    storageError.value = error?.message || '读取本机存储状态失败'
  } finally {
    storageLoading.value = false
  }
}

async function clearLocalData() {
  try {
    await ElMessageBox.prompt(
      '将永久删除此客户端的数据库、四普档案、附件、地图、备份、日志、配置及应用缓存，并重新启动到首次配置。请先导出或备份需要保留的数据。',
      '确认清空全部本机数据',
      {
        confirmButtonText: '永久清除并重启',
        cancelButtonText: '取消',
        inputPlaceholder: '输入 DELETE 确认',
        inputValidator: (value) => value === 'DELETE' || '请输入 DELETE 以确认操作',
        type: 'warning'
      }
    )
    if (!window.desktopStorage?.clearAllData) {
      throw new Error('当前桌面客户端不支持本机数据清理，请升级到包含清理功能的版本')
    }
    await window.desktopStorage.clearAllData()
    ElMessage.info('正在清理本机数据，应用即将重启')
  } catch (error) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error?.message || '无法清理本机数据')
  }
}

onMounted(loadStorageStatus)

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function applyStatus(data) {
  progress.job_id = data.job_id
  progress.status = data.status
  progress.total = data.total
  progress.processed = data.processed
  progress.matched = data.matched
  progress.failed_count = data.failed_count || 0
  progress.failed = data.failed || []
  progress.stats = data.stats || {}
  progress.error_message = data.error_message
}

async function pollStatus(jobId) {
  try {
    const result = await fetchSipuBoundaryImportStatus(jobId)
    if (!result.success) {
      throw new Error(result.message || '查询进度失败')
    }
    applyStatus(result.data)
    if (result.data.status !== 'running') {
      running.value = false
      stopPolling()
      if (result.data.status === 'success') {
        ElMessage.success(`导入完成，成功写入 ${result.data.matched} 条`)
      } else {
        ElMessage.error(`导入失败：${result.data.error_message || '未知错误'}`)
      }
    }
  } catch (error) {
    running.value = false
    stopPolling()
    ElMessage.error(error?.message || '查询进度失败')
  }
}

async function startImport() {
  if (!form.cookie.trim()) {
    ElMessage.warning('请先填写四普系统 Cookie')
    return
  }

  starting.value = true
  try {
    const response = await startSipuBoundaryImport({
      cookie: form.cookie.trim(),
      scope: form.scope,
      category: form.category,
      region_code: form.region_code.trim(),
      modules: form.modules,
      file_mode: form.file_mode,
      sync_sites: form.sync_sites,
      max_workers: form.max_workers || 6,
      limit: form.limit || 0
    })
    if (!response.success) {
      throw new Error(response.message || '创建导入任务失败')
    }

    const jobId = response.data.job_id
    Object.assign(progress, {
      job_id: jobId,
      status: 'running',
      total: 0,
      processed: 0,
      matched: 0,
      failed_count: 0,
      failed: [],
      stats: {},
      error_message: ''
    })
    running.value = true
    ElMessage.success('导入任务已创建，正在后台执行')

    stopPolling()
    pollTimer = setInterval(() => pollStatus(jobId), 2000)
  } catch (error) {
    ElMessage.error(error?.message || '创建导入任务失败')
  } finally {
    starting.value = false
  }
}

onUnmounted(() => {
  stopPolling()
})
</script>

<style scoped>
.storage-heading,
.storage-actions,
.storage-item-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.storage-heading h3 {
  margin: 0;
}

.storage-actions {
  flex-wrap: wrap;
}

.storage-alert {
  margin-top: 16px;
}

.storage-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 12px;
  margin-top: 16px;
}

.storage-summary,
.storage-item {
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 6px;
}

.storage-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
  color: var(--el-text-color-secondary);
}

.storage-summary strong {
  color: var(--el-text-color-primary);
  font-size: 20px;
}

.storage-item-heading {
  margin-bottom: 8px;
}

.storage-item code {
  display: block;
  overflow-wrap: anywhere;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}

@media (max-width: 680px) {
  .storage-heading {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
