<template>
  <div class="home">
    <section class="welcome">
      <HelixArt />
      <div class="intro">
        <h1>报告工作台</h1>
        <p>上传基因检测结果，生成报告并跟踪质控进度。</p>
        <div class="start">
          <el-button type="primary" :icon="Plus" @click="$router.push('/generate')">生成报告</el-button>
          <el-button :icon="Files" @click="$router.push('/generate?mode=batch')">批量生成</el-button>
        </div>
      </div>
    </section>

    <el-alert v-if="loadError" :title="loadError" type="warning" show-icon :closable="false">
      <el-button link type="primary" :icon="Refresh" @click="loadDashboard">重新加载</el-button>
    </el-alert>
    <section class="metrics" aria-label="工作台统计">
      <router-link v-for="(metric,i) in metrics" :key="metric.title" :to="metric.path">
        <span class="symbol"><el-icon :size="23"><component :is="metric.icon" /></el-icon></span>
        <div>
          <span>{{ metric.title }}</span>
          <strong>{{ metric.value?.toLocaleString('zh-CN') ?? '—' }}</strong>
        </div>
        <small v-if="i === 0 && taskLoaded && taskStats.running">{{ taskStats.running }} 运行中</small>
      </router-link>
    </section>

    <section class="recent surface">
      <header>
        <h2>最近任务</h2>
        <router-link to="/tasks">查看全部 <el-icon><Right /></el-icon></router-link>
      </header>
      <el-table :data="recentTasks" v-loading="loading" aria-label="最近任务">
        <el-table-column prop="id" label="任务 ID" min-width="152" show-overflow-tooltip>
          <template #default="{ row }">
            <router-link class="task-number" :to="'/tasks/' + row.id">{{ row.id }}</router-link>
          </template>
        </el-table-column>
        <el-table-column prop="project_type" label="项目类型" min-width="150" show-overflow-tooltip>
          <template #default="{ row }">{{ row.project_type || '—' }}</template>
        </el-table-column>
        <el-table-column prop="task_type" label="生成方式" width="100">
          <template #default="{ row }">{{ row.task_type === 'batch' ? '批量' : '单份' }}</template>
        </el-table-column>
        <el-table-column prop="status" label="任务状态" width="114">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" round size="small">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="duration_seconds" label="耗时" width="92">
          <template #default="{ row }">
            {{ row.duration_seconds != null ? row.duration_seconds.toFixed(1) + ' s' : '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="182">
          <template #default="{ row }">
            {{ row.created_at ? new Date(row.created_at).toLocaleString('zh-CN') : '—' }}
          </template>
        </el-table-column>
        <el-table-column width="76" fixed="right" label="操作" align="center">
          <template #default="{ row }"><router-link :to="'/tasks/' + row.id">详情</router-link></template>
        </el-table-column>
        <template #empty>
          <div v-if="recentLoaded" class="empty-tasks">
            <el-icon :size="30"><Document /></el-icon>
            <span>暂无任务</span>
            <router-link to="/generate">上传首份检测结果 <el-icon><Right /></el-icon></router-link>
          </div>
          <span v-else>{{ loading ? '正在加载最近任务' : '最近任务加载失败' }}</span>
        </template>
      </el-table>
    </section>
    <section class="shortcuts" aria-label="常用功能">
      <router-link to="/patients" class="surface"><el-icon><User /></el-icon>患者信息
        <span>按样本编号查找和编辑</span><el-icon><ArrowRight /></el-icon>
      </router-link>
      <router-link to="/knowledge" class="surface"><el-icon><Reading /></el-icon>知识库
        <span>查看基因解读和药物映射</span><el-icon><ArrowRight /></el-icon>
      </router-link>
    </section>
  </div>
</template>

<script setup lang="ts">
import HelixArt from '@/components/common/HelixArt.vue'
import { Plus, Files, Right, ArrowRight, Document, CircleCheck, Collection, Connection, User, Reading, Refresh } from '@element-plus/icons-vue'
import { ref, onMounted, computed } from 'vue'
import { taskApi, type TaskItem, type TaskStats } from '@/api/task'
import { knowledgeApi, type KBStats } from '@/api/knowledge'

const taskStats = ref<TaskStats>({ total: 0, completed: 0, failed: 0, running: 0, pending: 0 })
const kbStats = ref<Partial<KBStats>>({})
const recentTasks = ref<TaskItem[]>([])
const loading = ref(true)
const taskLoaded = ref(false)
const recentLoaded = ref(false)
const metrics = computed(() => [
  { title: '总任务数', value: taskLoaded.value ? taskStats.value.total : undefined, icon: Document, path: '/tasks' },
  { title: '已完成', value: taskLoaded.value ? taskStats.value.completed : undefined, icon: CircleCheck, path: '/tasks' },
  { title: '知识库基因数', value: kbStats.value.gene_knowledge?.total_rows, icon: Collection, path: '/knowledge' },
  { title: '药物映射', value: kbStats.value.drug_mappings?.total_rows, icon: Connection, path: '/knowledge' },
])
const loadError = ref('')

function statusType(s: string) {
  return {
    completed: 'success',
    partial_failed: 'danger',
    failed: 'danger',
    queued: 'info',
    preflight: 'warning',
    generating: 'warning',
    qa: 'warning',
    running: 'warning',
    pending: 'info',
  }[s] || 'info'
}
function statusLabel(s: string) {
  return {
    completed: '已完成',
    partial_failed: '部分失败',
    failed: '失败',
    queued: '已排队',
    preflight: '预检中',
    generating: '生成中',
    qa: '质控中',
    running: '运行中',
    pending: '待执行',
    cancelled: '已取消',
  }[s] || s
}

async function loadDashboard() {
  loading.value = true
  loadError.value = ''
  try {
    const [ts, kb, recent] = await Promise.allSettled([
      taskApi.getStats(),
      knowledgeApi.getStats(),
      taskApi.list({ page: 1, page_size: 5 }),
    ])
    taskLoaded.value = ts.status === 'fulfilled'
    recentLoaded.value = recent.status === 'fulfilled'
    kbStats.value = {}
    recentTasks.value = []
    if (ts.status === 'fulfilled') taskStats.value = ts.value
    if (kb.status === 'fulfilled') kbStats.value = kb.value
    if (recent.status === 'fulfilled') recentTasks.value = recent.value.items
    const failed = [ts, kb, recent].filter((item) => item.status === 'rejected').length
    if (failed) {
      loadError.value = `工作台有 ${failed} 项数据加载失败，请刷新重试。`
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadDashboard)
</script>

<style scoped src="./dashboard.css"></style>
