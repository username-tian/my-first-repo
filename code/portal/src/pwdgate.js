import { reactive } from 'vue'

/** 「管理员已重置您的口令，请设置新口令」的全局开关。
 *  管理员重置口令后，账号在下一次改口令之前只能拿到受限令牌：除改口令 / 登出 / 本人信息外，接口一律
 *  403 + detail.code=PWD_MUST_CHANGE。api() 碰到这个代码就把它打开；登录响应与 /api/me 的
 *  user.pwd_must_change 也直接打开。对话框（components/PwdMustChange.vue）挂在 App 上，不可关闭。
 *  单独成模块是为了不让 api.js 与 store.js 互相 import。 */
export const pwdGate = reactive({ on: false })
