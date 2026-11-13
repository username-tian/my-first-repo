<template>
  <div>
    <h2 class="ph">角色与权限 <span class="sub">保密管理员配置 · 变更写审计 · 三员边界制度固定</span></h2>

    <div class="toolbar">
      <el-button type="primary" :loading="saving" @click="saveAll">保存修改</el-button>
      <el-button @click="newDlg = true">＋ 新建自定义角色</el-button>
      <span class="hint">勾选业务/自定义角色可用的功能菜单；「工作台」恒有；治理与系统入口不进分配池。</span>
    </div>

    <div class="panel">
      <el-table :data="m.rows">
        <el-table-column prop="name" label="功能菜单" min-width="130" fixed />
        <el-table-column v-for="c in m.cols" :key="c.key" align="center" min-width="112">
          <template #header>
            <div class="colhd">
              <span>{{ c.label.replace('账号 · ', '') }}</span>
              <button v-if="c.custom" class="del" title="删除该自定义角色"
                      @click="delRole(c)">✕</button>
            </div>
          </template>
          <template #default="{ row }">
            <el-checkbox v-if="row.menu === 'dash'" :model-value="true" disabled />
            <el-checkbox v-else-if="row.assignable" v-model="edit[c.key][row.menu]" />
            <el-tooltip v-else content="治理/系统入口仅三员固定拥有，不进分配池" placement="top">
              <span class="lockcell">—</span>
            </el-tooltip>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div class="panel">
      <div class="phd"><h3>三员管理角色（制度锁定，不可调整）</h3></div>
      <div class="admrow" v-for="a in m.admin" :key="a.key">
        <b>{{ a.label }}</b>
        <span>{{ a.menus.join(' · ') }}</span>
      </div>
      <div class="fhint">依据分级保护要求：系统管理员不得审批安全策略/查看审计；保密管理员不配业务功能；审计员只读且自身操作留痕。</div>
    </div>

    <!-- 新建自定义角色 -->
    <el-dialog v-model="newDlg" title="新建自定义角色" width="420">
      <el-form label-width="80px">
        <el-form-item label="角色标识">
          <el-input v-model="nf.key" placeholder="小写字母/数字/下划线，如 reviewer" maxlength="16" />
        </el-form-item>
        <el-form-item label="角色名称">
          <el-input v-model="nf.label" placeholder="如 外部协作 · 只读审阅" maxlength="24" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="newDlg = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="createRole">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>
<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'

const m = ref({ cols: [], rows: [], admin: [] })
const edit = reactive({})          // edit[role][menu] = bool
const saving = ref(false), creating = ref(false), newDlg = ref(false)
const nf = ref({ key: '', label: '' })

async function load() {
  m.value = await api('/api/roleperm/matrix')
  for (const c of m.value.cols) {
    const cell = {}
    for (const r of m.value.rows) cell[r.menu] = !!r.cells[c.key]
    edit[c.key] = cell
  }
}

async function saveAll() {
  saving.value = true
  try {
    for (const c of m.value.cols) {
      const menus = Object.entries(edit[c.key] || {})
        .filter(([k, v]) => v && k !== 'dash').map(([k]) => k)
      const cur = m.value.rows.filter(r => r.cells[c.key]).map(r => r.menu)
        .filter(x => x !== 'dash')
      if (JSON.stringify([...menus].sort()) === JSON.stringify([...cur].sort())) continue
      await api('/api/roleperm/menus', { method: 'POST', body: { role: c.key, menus } })
    }
    ElMessage.success('角色菜单已保存（写审计），相关账号重新登录后生效')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { saving.value = false }
}

async function createRole() {
  const f = nf.value
  if (!f.key.trim() || !f.label.trim()) return ElMessage.warning('标识与名称均必填')
  creating.value = true
  try {
    await api('/api/roleperm/roles', { method: 'POST', body: { key: f.key.trim(), label: f.label.trim() } })
    ElMessage.success(`自定义角色「${f.label.trim()}」已创建（默认仅工作台，请在矩阵中勾选菜单）`)
    newDlg.value = false
    nf.value = { key: '', label: '' }
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
  finally { creating.value = false }
}

async function delRole(c) {
  try {
    await ElMessageBox.confirm(
      `删除自定义角色「${c.label}」？仍占用该角色的用户会删除失败。`, '删除确认',
      { type: 'warning' })
  } catch (e) { return }
  try {
    await api(`/api/roleperm/roles/${c.key}`, { method: 'DELETE' })
    ElMessage.success('已删除（写审计）')
    await load()
  } catch (e) { ElMessage.error(String(e.message || e)) }
}

onMounted(load)
</script>
<style scoped>
.ph { font-size: 18px; font-weight: 600; margin-bottom: 16px; }
.sub { font-size: 12px; color: var(--hh-text3); font-weight: 400; margin-left: 10px; }
.toolbar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.hint { font-size: 11.5px; color: var(--hh-text3); }
.panel { background: var(--hh-surface); border: 1px solid var(--hh-border); border-radius: 12px; padding: 16px 18px; margin-bottom: 14px; }
.panel h3 { font-size: 14px; font-weight: 600; margin-bottom: 10px; }
.phd { margin-bottom: 10px; }
.colhd { display: flex; align-items: center; justify-content: center; gap: 6px; }
.colhd .del { border: 0; background: transparent; color: var(--hh-text3); cursor: pointer; font-size: 11px; padding: 0 2px; border-radius: 4px; }
.colhd .del:hover { color: #d92d20; background: rgba(217, 45, 32, .12); }
.lockcell { color: var(--hh-text3); }
.admrow { display: flex; gap: 12px; padding: 8px 2px; border-bottom: 1px solid var(--hh-border); font-size: 13px; align-items: baseline; }
.admrow:last-of-type { border-bottom: 0; }
.admrow b { flex: none; width: 190px; }
.admrow span { color: var(--hh-text2); font-size: 12.5px; }
.fhint { font-size: 11.5px; color: var(--hh-text3); margin-top: 10px; }
</style>
