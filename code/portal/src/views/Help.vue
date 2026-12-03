<template>
  <div class="help">
    <div class="hh-page-head hh-page-head--flex"><h2>帮助与反馈</h2><div class="d">三步上手 · 常用操作 · 常见问题</div></div>

    <h3 class="sec">三步上手</h3>
    <div class="steps">
      <div v-for="s in STEPS" :key="s.n" class="hh-card hh-card--roomy step">
        <div class="n">{{ s.n }}</div>
        <b>{{ s.t }}</b>
        <p>{{ s.d }}</p>
        <div v-if="s.ex" class="ex">{{ s.ex }}</div>
      </div>
    </div>

    <h3 class="sec">常用操作</h3>
    <div class="hh-card hh-card--roomy">
      <dl class="ops">
        <template v-for="o in OPS" :key="o[0]">
          <dt>{{ o[0] }}</dt><dd>{{ o[1] }}</dd>
        </template>
      </dl>
    </div>

    <h3 class="sec">常见问题</h3>
    <div class="hh-card hh-card--roomy">
      <div v-for="f in FAQ" :key="f.q" class="faq">
        <b>{{ f.q }}</b>
        <p>{{ f.a }}</p>
      </div>
    </div>

    <h3 class="sec">意见反馈</h3>
    <div class="hh-card hh-card--roomy">
      <p>使用中遇到问题，或有改进建议，请联系本单位的系统管理员或保密管理员。反馈时请说明：<b>所在页面、操作步骤、你预期的结果和实际看到的现象</b>，方便尽快定位。</p>
      <p class="ver">当前版本 v{{ version }}</p>
    </div>
  </div>
</template>
<script setup>
/** 帮助与反馈（2026-11-24 工作台改版）：界面内的「三步上手 / 常用操作 / 常见问题」，入口在侧栏
 *  账户菜单。纯静态、全登录账号可见（router 守卫放行 help，不配菜单）。文案口径跟随工作台改版：
 *  任务 / 专家 / 技能 / 知识范围 / 产物区；不写内部术语。 */
import { PAGES } from '../router'

const version = __APP_VERSION__

const STEPS = [
  { n: '1', t: '直接说要做什么', d: '在「新建任务」里用一句话描述，回车发送。不用先做任何设置。',
    ex: '起草一份关于做好年终安全检查工作的通知' },
  { n: '2', t: '要带出处，就选知识库', d: '点输入框下方的「知识范围」选一个或几个知识库，也可以在输入框里打 @。选了库，回答会逐条注明出自哪份文件。',
    ex: '差旅住宿标准是多少？' },
  { n: '3', t: '用专家和技能，少打字', d: '首页那一排入口（公文起草、制度问答、会议纪要…）点一下会帮你填好示例，改一改就能发。侧栏「专家」里有 10 个内置专家（公文写作与校核、会议纪要、汇报演示、数据分析、合同与制度审查…），「技能」里还有更多；对话里打 / 可以随时调用技能。自己新建的专家可以绑定知识库——用这个专家时自动在绑定的库里找依据或素材；绑定和提示词都在「新建 / 编辑」的表单里填，不会写可以点「帮我填写」或「按模板填写」。做好后点「导出」打成专家包，拷到别的环境用「导入技能包」就能用。' }
]
const OPS = [
  ['导出', '回答下方点「导出」，选 Word / PDF / Excel / PPT。文件会出现在右侧产物区，可以预览、下载。'],
  ['附件', '输入框左下角「＋」可以一次选多份，也可以把多份文件一起拖进页面（一个任务最多 10 份）。本任务里每一轮都会参考它们，点某个附件上的 ✕ 可移除这一份。'],
  ['修改后重发', '点自己那条消息下面的「编辑」，改完重新生成。'],
  ['重新生成 / 复制', '回答下方第一排图标。'],
  ['长对话', '一个任务里可以一直聊下去：近期对话原文带给模型；聊得特别长、超出模型单次可读量时，平台会自动把更早的对话整理成要点带着（界面上有提示，原文保留，可查看、可撤销）。也可以在右上角「更多」里手动点「精简早期对话」。'],
  ['自动化', '侧栏「自动化」可以设定时任务，到点自动在你的知识库里检索并回答。'],
  ['切换模型', '输入框下方默认是「自动」（快速档），日常问题够用；复杂问题可以在同一个菜单里指定更强的模型。查知识库、出文件、改文件这些事不用手动切换：平台会按需要自动调用工具，回答下方的「N 步」里可以展开看用了哪些。']
]
const FAQ = [
  { q: '回答没有注明出处？', a: '默认不查资料、直接回答。在「知识范围」里选知识库，或在输入框里打 @ 选库，回答才会带出处。' },
  { q: '提示「知识库中没有检索到相关内容」？', a: '换个问法，或用文档里的原词再问；也可以确认相关文档已经上传、没有停用。' },
  { q: '回答不满意？', a: '点「重新生成」，或接着补充要求；复杂问题可以在输入框下方换一个更强的模型。' },
  { q: '一直显示「模型正在处理」或「模型繁忙」？', a: '本机的模型一次能同时处理的人数有限，用的人多时要排队。界面上会显示已等待的时间和前面还有几个请求；不想等可以点「停止生成」，在输入框下方换一个模型再发。等待期间连接会自动保活，不会被当成超时断开。' },
  { q: '回答显示「未完成」，下面有「重试」？', a: '这一轮没有答完：常见原因是模型繁忙、响应超时，或本轮内容超出了模型单次可读上限。点「重试」通常就能成功；反复出现就换个模型、缩短问题或少带附件。已经出来的那一部分会保留。' },
  { q: '提示「回答达到单次输出上限」？', a: '长文稿一次写不完时会被截断，界面会明确提示。点「继续输出」接着写；或者把要求拆成几步，比如先列提纲、再分段展开。' },
  { q: '提示未接入模型，或生成失败？', a: '请联系系统管理员检查模型服务。' },
  { q: '账号、密码、权限问题？', a: '请联系保密管理员。同一账号同一时间只能在一处登录，在别处登录会被顶替下线。' },
  { q: '导出的文件打不开，或附件读不出内容？', a: '导出文件请用 Word、WPS 等办公软件打开。扫描件和图片会自动识别文字，只有图片的 Word / PDF 也能读；整页图片还要做视觉理解，通常需要 1–3 分钟，期间会显示「正在识别图片文字」。图片模糊、文字太小或只拍到局部时可能读不出，换一张更清晰的图，或直接把文字打出来。' }
]
</script>
<style scoped>
.help { max-width: 980px; }
.sec { margin: 18px 0 10px; font-size: 14px; font-weight: 600; color: var(--hh-ink); }
.steps { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
.step { position: relative; }
.step .n { width: 26px; height: 26px; margin-bottom: 10px; border-radius: 50%; background: var(--hh-primary); color: #fff;
  display: flex; align-items: center; justify-content: center; font-family: var(--hh-mono); font-size: 13px; font-weight: 600; }
.step b { display: block; font-size: 14px; font-weight: 600; color: var(--hh-ink); }
.step p { margin-top: 6px; font-size: 13px; line-height: 1.75; color: var(--hh-text2); }
.step .ex { margin-top: 10px; padding: 8px 10px; border: 1px dashed var(--hh-border-strong); border-radius: 8px;
  background: var(--hh-bubble); font-size: 12.5px; color: var(--hh-text2); }
.ops { display: grid; grid-template-columns: 110px 1fr; row-gap: 10px; column-gap: 14px; margin: 0; }
.ops dt { font-size: 13.5px; font-weight: 600; color: var(--hh-ink); }
.ops dd { margin: 0; font-size: 13px; line-height: 1.75; color: var(--hh-text2); }
.faq + .faq { margin-top: 12px; padding-top: 12px; border-top: 1px dashed var(--hh-border); }
.faq b { font-size: 13.5px; font-weight: 600; color: var(--hh-ink); }
.faq p { margin-top: 4px; font-size: 13px; line-height: 1.75; color: var(--hh-text2); }
.help p { font-size: 13px; line-height: 1.8; color: var(--hh-text2); }
.help p b { color: var(--hh-ink); }
.ver { margin-top: 8px; font-size: 12px; color: var(--hh-text3); }
@media (max-width: 720px) { .ops { grid-template-columns: 1fr; } .ops dd { margin-bottom: 4px; } }
</style>
