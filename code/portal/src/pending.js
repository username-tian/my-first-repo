import { reactive } from 'vue'

/** 全局在途请求计数（2026-11-24 工作台改版）：api()/fetchT() 进出各记一笔，Layout 顶部进度条据此
 *  显隐——全站约 20 个没挂 loading 的异步按钮（审批、重解析、加好友…）从此「点了有反馈」。
 *  轮询类请求（通知）传 opts.silent 不计数，免得每 30 秒闪一下。 */
export const pending = reactive({ n: 0 })

export function pendingStart() { pending.n += 1 }
export function pendingEnd() { pending.n = Math.max(0, pending.n - 1) }
