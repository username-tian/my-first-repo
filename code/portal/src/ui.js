import { ElMessageBox } from 'element-plus'

/** 危险操作确认（删除 / 解散 / 撤回 / 恢复…）的统一入口（2026-11-24 工作台改版）。
 *  此前全站 14 处删除类确认框里 12 处是「黄色警告图 + 紫红『确定』」——按钮不写动词、不是红色、
 *  焦点默认落在确认键上（回车即删）。这里统一为：红色动词按钮 + 焦点不落确认键。
 *  返回 true=用户确认；取消/关闭一律 false，不抛错——调用处写 `if (!(await confirmDanger(...))) return`。 */
export async function confirmDanger(message, title, verb = '删除') {
  try {
    await ElMessageBox.confirm(message, title, {
      type: 'warning',
      confirmButtonText: verb,
      cancelButtonText: '取消',
      confirmButtonClass: 'el-button--danger',
      autofocus: false
    })
    return true
  } catch (e) {
    return false
  }
}
