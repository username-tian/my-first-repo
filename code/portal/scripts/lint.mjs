#!/usr/bin/env node
/**
 * 门户前端离线 lint（零新依赖，纯 Node ESM，Node >= 18）。
 *
 * 为什么不用 ESLint：瀚海是涉密离线内网，产品运行时不能从网上拉东西，
 * 也不能在构建机上 `npm install eslint` 引入几十个传递依赖；
 * 而 acorn / @vue/compiler-sfc / estree-walker 已经是 vite / rollup / vue
 * 的现有传递依赖（本仓库 node_modules 内已有），直接 import 即可覆盖
 * 评审要求的检查面（语法可解析、无 debugger、无运行时联网、v-html 可信、
 * v-for 有 key、无死代码）。规则需要加强时优先在这里加，而不是引 ESLint。
 *
 * 用法：
 *   cd code/portal && node scripts/lint.mjs    # 或 npm run lint
 * 扫描范围：src/**\/*.{vue,js}
 * 输出：路径:行号  级别  规则名  说明（最后汇总一行）
 * 退出码：0 = 无错误（可以只有警告）；1 = 有错误；2 = 缺依赖（不静默跳过）。
 *
 * 规则：
 *   sfc-parse          错误  SFC 解析失败（@vue/compiler-sfc parse）
 *   template-parse     错误  模板编译解析失败（@vue/compiler-dom parse）
 *   js-parse           错误  脚本块 / .js 文件 acorn 解析失败
 *   no-debugger        错误  debugger 语句
 *   no-remote-url      错误  脚本/模板出现 http(s):// 字符串（注释不算；
 *                            localhost/127.0.0.1/[::1] 与 www.w3.org 的
 *                            xmlns 命名空间不算；其余见 REMOTE_URL_ALLOW
 *                            白名单，每条带理由）
 *   v-html-unsanitized 错误  v-html 表达式/来源名不带 DOMPurify|sanitize|safe
 *                            且文件不在 VHTML_FILE_ALLOW（每条带理由）
 *   v-for-key          错误  v-for 所在元素没有 :key
 *   no-console-log     警告  console.log（console.warn / console.error 不算）
 *   no-unused          警告  未使用的 import / <script setup> 顶层声明
 */
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC = path.join(ROOT, 'src');

/* ---------------- 依赖探测（缺了明确报错并退出码 2） ---------------- */
let acorn, sfcPkg, walker, tplDom;
try {
  acorn = await import('acorn');
  sfcPkg = await import('@vue/compiler-sfc');
  walker = await import('estree-walker');
  tplDom = await import('@vue/compiler-dom'); // compiler-sfc 的传递依赖，模板 AST 用
} catch (e) {
  console.error(`缺依赖：无法 import lint 所需的本地依赖（${e.message}）。`);
  console.error('本脚本只依赖仓库 node_modules 里已有的 acorn / @vue/compiler-sfc / estree-walker / @vue/compiler-dom（均为 vite/rollup/vue 的传递依赖）。');
  console.error('请先在 code/portal 下正常完成依赖安装（npm install），再跑 npm run lint。');
  process.exit(2);
}
const { parse: parseSfc } = sfcPkg;
const { parse: parseTemplate } = tplDom;
const { walk } = walker;

/* ---------------- 白名单（每一处都逐个人工核实过，理由写在下面） ---------------- */

// 内置豁免：本机回环地址与 SVG 命名空间声明（不是网络请求）。
const LOCAL_HOST_RE = /\/\/(localhost|127\.0\.0\.1|\[::1\])([:/\s"'`<>)]|$)/i;
const NS_W3ORG_RE = /www\.w3\.org/i;

// 远程地址白名单：{ match: URL 前缀, file: 仅该文件, why: 为什么不算联网 }。
// 现库逐条核实结论：前端对这些地址零请求——它们只是输入框占位示例文本、
// 或“预填 LLM 端点表单值”的快捷按钮（字符串随表单提交给后端保存，由后端
// llm_client 使用；前端自身不 fetch 该地址）。
const REMOTE_URL_ALLOW = [
  { match: 'http://portal.intranet', file: 'src/views/Kb.vue',
    why: '知识库链接输入框 placeholder 的内网地址示例文本，前端不请求该地址' },
  { match: 'http://vllm-a:8000', file: 'src/views/SysSet.vue',
    why: 'LLM 端点输入框 placeholder 示例文本，前端不请求该地址' },
  { match: 'https://api.deepseek.com', file: 'src/views/SysSet.vue',
    why: '端点 placeholder 与预填按钮：仅作为表单值提交后端保存，前端不请求该地址' },
  { match: 'https://api.moonshot.cn', file: 'src/views/SysSet.vue',
    why: '端点预填按钮：仅作为表单值提交后端保存，前端不请求该地址' },
  { match: 'https://open.bigmodel.cn', file: 'src/views/SysSet.vue',
    why: '端点预填按钮：仅作为表单值提交后端保存，前端不请求该地址' },
];

// v-html 文件级允许清单：key 是文件路径，value 是逐处核实后的理由。
const VHTML_FILE_ALLOW = {
  'src/views/Chat.vue':
    '三处 v-html 逐一核实均可信：① esc(m.text)=前端 HTML 全量转义；' +
    '② md(m.text)=esc→marked→DOMPurify.sanitize（D68）；' +
    '③ charts=服务端自产 SVG（tools/chart_tools.svg_chart），' +
    '全部插值文本经其 _esc() 转义（该函数注释自述即 v-html 安全底线），结构属性均为服务端固定值。',
};

/* ---------------- 工具 ---------------- */
const findings = [];
function add(file, line, level, rule, msg) {
  findings.push({ file, line: line || 1, level, rule, msg });
}
const rel = (abs) => path.relative(ROOT, abs).split(path.sep).join('/');

function* walkFiles(dir) {
  const entries = readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name));
  for (const e of entries) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) yield* walkFiles(p);
    else if (/\.(vue|js)$/.test(e.name)) yield p;
  }
}

function checkRemoteUrl(file, line, text, rule = 'no-remote-url') {
  const re = /https?:\/\/[^\s"'`<>\\]+/gi;
  let m;
  while ((m = re.exec(text))) {
    const url = m[0].replace(/[)\]},.]+$/, '');
    if (LOCAL_HOST_RE.test(url) || NS_W3ORG_RE.test(url)) continue; // 内置豁免
    const allow = REMOTE_URL_ALLOW.find((a) => url.startsWith(a.match) && (!a.file || a.file === file));
    if (allow) continue; // 白名单（理由见顶部）
    add(file, line, 'error', rule, `疑似运行时远程地址 "${url}"——前端任何功能不得从网上拉东西；如属注释/示例/命名空间请加白名单并写明理由`);
  }
}

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const pascal = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const camel = (s) => s.charAt(0).toLowerCase() + s.slice(1);
const kebab = (s) => s.replace(/([a-z0-9])([A-Z])/g, '$1-$2').toLowerCase();

function nameVariants(name) {
  const set = new Set([name]);
  set.add(pascal(name));
  set.add(camel(name));
  set.add(kebab(name));
  return set;
}

/* acorn 不支持行偏移：把块内容前移到真实起始行，loc 即文件绝对行号 */
const padded = (content, startLine) => '\n'.repeat(Math.max(0, startLine - 1)) + content;

/* ---------------- 脚本分析（.js 与 .vue 的 script 块共用） ---------------- */
function analyzeScript(file, code, sourceStartLine, isVue) {
  let ast;
  try {
    ast = acorn.parse(code, { ecmaVersion: 'latest', sourceType: 'module', locations: true, allowAwaitOutsideFunction: true });
  } catch (e) {
    const line = sourceStartLine + (e.loc ? e.loc.line - 1 : 0);
    add(file, line, 'error', 'js-parse', `acorn 解析失败：${e.message}`);
    return null;
  }

  // 顶层名字（import + 顶层声明）与“是否被 export”
  const declared = new Map(); // name -> 'import' | '顶层声明'
  const exported = new Set();
  const declInit = new Map(); // name -> 声明初始化文本片段（v-html 来源核实用）

  const collectPattern = (node) => {
    if (!node) return;
    if (node.type === 'Identifier') declared.set(node.name, '顶层声明');
    else if (node.type === 'AssignmentPattern') collectPattern(node.left);
    else if (node.type === 'ObjectPattern') node.properties.forEach((p) => collectPattern(p.type === 'RestElement' ? p.argument : p.value));
    else if (node.type === 'ArrayPattern') node.elements.forEach(collectPattern);
    else if (node.type === 'RestElement') collectPattern(node.argument);
  };

  for (const stmt of ast.body) {
    if (stmt.type === 'ImportDeclaration') {
      for (const spec of stmt.specifiers) declared.set(spec.local.name, 'import');
    } else if (stmt.type === 'VariableDeclaration' && stmt.kind !== 'await using') {
      for (const d of stmt.declarations) {
        collectPattern(d.id);
        if (d.id.type === 'Identifier' && d.init) {
          declInit.set(d.id.name, code.slice(d.init.start, Math.min(d.init.end, d.init.start + 300)));
        }
      }
    } else if (stmt.type === 'FunctionDeclaration' && stmt.id) {
      declared.set(stmt.id.name, '顶层声明');
      declInit.set(stmt.id.name, code.slice(stmt.body.start, Math.min(stmt.body.end, stmt.body.start + 300)));
    } else if (stmt.type === 'ClassDeclaration' && stmt.id) {
      declared.set(stmt.id.name, '顶层声明');
    } else if (stmt.type === 'ExportNamedDeclaration') {
      if (stmt.declaration) {
        const d = stmt.declaration;
        if (d.id && d.id.name) exported.add(d.id.name);
        if (d.type === 'VariableDeclaration') {
          for (const x of d.declarations) {
            collectPattern(x.id);
            // export const a = ..., b = ...：这些名字被导出，可能供其他模块使用
            const addExport = (n) => { if (n && n.type === 'Identifier') exported.add(n.name); };
            const walkPat = (p) => {
              if (!p) return;
              if (p.type === 'Identifier') addExport(p);
              else if (p.type === 'AssignmentPattern') walkPat(p.left);
              else if (p.type === 'ObjectPattern') p.properties.forEach((q) => walkPat(q.type === 'RestElement' ? q.argument : q.value));
              else if (p.type === 'ArrayPattern') p.elements.forEach(walkPat);
              else if (p.type === 'RestElement') walkPat(p.argument);
            };
            walkPat(x.id);
          }
        }
      }
      for (const spec of stmt.specifiers) exported.add(spec.local.name);
    } else if (stmt.type === 'ExportDefaultDeclaration' && stmt.declaration && stmt.declaration.id) {
      exported.add(stmt.declaration.id.name);
    }
  }

  // 全量遍历：debugger / console.log / 字符串里的远程地址 / 声明初始化片段
  walk(ast, {
    enter(node) {
      if (node.type === 'DebuggerStatement') {
        add(file, node.loc.start.line, 'error', 'no-debugger', '禁止 debugger 语句');
      } else if (
        node.type === 'CallExpression' && node.callee.type === 'MemberExpression' &&
        !node.callee.computed && node.callee.object.type === 'Identifier' && node.callee.object.name === 'console' &&
        node.callee.property.type === 'Identifier' && node.callee.property.name === 'log'
      ) {
        add(file, node.loc.start.line, 'warning', 'no-console-log', 'console.log——提交前请移除（console.warn/error 不受限）');
      } else if (node.type === 'Literal' && typeof node.value === 'string') {
        checkRemoteUrl(file, node.loc.start.line, node.value);
      } else if (node.type === 'TemplateLiteral') {
        for (const q of node.quasis) checkRemoteUrl(file, q.loc.start.line, q.value.raw);
      }
    },
  });

  return { ast, declared, exported, declInit, isVue, code };
}

/* ---------------- 模板 AST 遍历 ---------------- */
function visitTemplateAst(node, fn) {
  if (!node) return;
  if (Array.isArray(node)) return node.forEach((n) => visitTemplateAst(n, fn));
  if (typeof node.type !== 'number') return;
  if (node.type === 1) fn(node); // NodeTypes.ELEMENT
  visitTemplateAst(node.children, fn);
  if (node.branches) visitTemplateAst(node.branches, fn);
}

function analyzeTemplate(file, templateBlock) {
  const raw = templateBlock.content;
  const baseLine = templateBlock.loc.start.line;
  const vhtmlHere = []; // 本文件的 v-html 收集（勿用模块级数组跨文件累积）
  let ast;
  try {
    ast = parseTemplate(padded(raw, baseLine), { comments: true });
  } catch (e) {
    add(file, baseLine, 'error', 'template-parse', `模板解析失败：${e.message}`);
    return { words: null, vhtml: vhtmlHere };
  }
  if (ast.errors && ast.errors.length) {
    for (const e of ast.errors) add(file, baseLine + (e.loc?.start?.line || 1) - 1, 'error', 'template-parse', `模板解析失败：${e.message}`);
    return { words: null, vhtml: vhtmlHere };
  }

  // 词法标识符集合（规则 4/6 用）：去掉 HTML 注释后取所有标识符样式的词
  const words = new Set();
  const noComments = raw.replace(/<!--[\s\S]*?-->/g, ' ');
  for (const w of noComments.match(/[A-Za-z_$][A-Za-z0-9_$]*/g) || []) words.add(w);

  visitTemplateAst(ast.children, (el) => {
    const props = el.props || [];
    const isDir = (p, name) => p.type === 7 && p.name === name;
    const isKeyProp = (p) =>
      (p.type === 6 && p.name === 'key') ||
      (p.type === 7 && p.name === 'bind' && p.arg && p.arg.isStatic !== false && p.arg.content === 'key');

    // 规则 7：v-for 必须带 :key
    for (const p of props) {
      if (isDir(p, 'for')) {
        if (!props.some(isKeyProp)) add(file, p.loc.start.line, 'error', 'v-for-key', `v-for 所在元素 <${el.tag}> 缺少 :key`);
      }
    }
    // 规则 6：v-html 必须可证明已净化（此处只收集，文件处理完统一判定）
    for (const p of props) {
      if (isDir(p, 'html')) {
        const vfor = props.find((q) => isDir(q, 'for'));
        vhtmlHere.push({
          file,
          line: p.loc.start.line,
          exp: p.exp ? p.exp.loc.source : String(el.children?.map((c) => c.loc?.source || '').join('') || ''),
          extraCtx: vfor ? vfor.exp ? vfor.exp.loc.source : '' : '',
        });
      }
    }
  });

  // 规则 5：模板文本/属性值里的远程地址（注释已排除）
  const re = /https?:\/\/[^\s"'`<>\\]+/gi;
  let m;
  while ((m = re.exec(noComments))) {
    const url = m[0].replace(/[)\]},.]+$/, '');
    const line = baseLine + noComments.slice(0, m.index).split('\n').length - 1;
    if (LOCAL_HOST_RE.test(url) || NS_W3ORG_RE.test(url)) continue;
    const allow = REMOTE_URL_ALLOW.find((a) => url.startsWith(a.match) && (!a.file || a.file === file));
    if (allow) continue;
    add(file, line, 'error', 'no-remote-url', `模板中出现远程地址 "${url}"——前端任何功能不得从网上拉东西；如属示例文本/命名空间请加白名单并写明理由`);
  }

  return { words, vhtml: vhtmlHere };
}

/* ---------------- v-html 判定 ---------------- */
function judgeVhtml(sites, scriptInfos) {
  for (const site of sites) {
    const { file, line, exp, extraCtx } = site;
    const idents = exp.match(/[A-Za-z_$][A-Za-z0-9_$]*/g) || [];
    const ctxIdents = extraCtx.match(/[A-Za-z_$][A-Za-z0-9_$]*/g) || []; // v-for 源也算来源
    let ok = /dompurify|sanitize|safe/i.test(exp);
    if (!ok) {
      const inits = [...scriptInfos.entries()].flatMap(([, info]) => info ? idents.concat(ctxIdents).map((id) => info.declInit.get(id)).filter(Boolean) : []);
      ok = inits.some((t) => /dompurify|sanitize|safe/i.test(t));
    }
    if (!ok && !VHTML_FILE_ALLOW[file]) {
      add(file, line, 'error', 'v-html-unsanitized',
        `v-html="${exp.trim()}" 无法证明已净化：表达式或来源名需含 DOMPurify/sanitize/safe，或在脚本顶部允许清单写明理由`);
    }
  }
}

/* ---------------- 未使用名字（规则 4） ---------------- */
function judgeUnused(file, scriptInfos, templateWords, isVue) {
  let combined = '';
  for (const info of scriptInfos.values()) {
    if (!info) continue;
    combined += info.code + '\n';
  }
  const names = new Map(); // name -> kind
  for (const info of scriptInfos.values()) {
    if (!info) continue;
    for (const [n, kind] of info.declared) if (!names.has(n)) names.set(n, kind);
  }
  for (const [name, kind] of names) {
    if (kind !== 'import') {
      const anyExported = [...scriptInfos.values()].some((info) => info && info.exported.has(name));
      if (!isVue && anyExported) continue; // .js 里被导出的名字可能给别的模块用
    }
    const count = (combined.match(new RegExp(`\\b${escapeRe(name)}\\b`, 'g')) || []).length;
    if (count > 1) continue;
    if (isVue && templateWords) {
      const used = [...nameVariants(name)].some((v) => templateWords.has(v));
      if (used) continue;
    }
    add(file, 1, 'warning', 'no-unused', `未使用的${kind === 'import' ? '导入' : '顶层声明'} "${name}"`);
  }
}

/* ---------------- 主流程 ---------------- */
const files = [...walkFiles(SRC)];
for (const abs of files) {
  const file = rel(abs);
  const src = readFileSync(abs, 'utf8');
  const scriptInfos = new Map();

  if (file.endsWith('.js')) {
    scriptInfos.set('js', analyzeScript(file, src, 1, false));
  } else {
    let descriptor = null;
    try {
      const parsed = parseSfc(src, { filename: abs });
      for (const e of parsed.errors) add(file, e.loc?.start?.line || 1, 'error', 'sfc-parse', `SFC 解析失败：${e.message}`);
      descriptor = parsed.descriptor;
    } catch (e) {
      add(file, 1, 'error', 'sfc-parse', `SFC 解析失败：${e.message}`);
    }
    if (!descriptor) continue;
    for (const [key, block] of [['script', descriptor.script], ['scriptSetup', descriptor.scriptSetup]]) {
      if (block) scriptInfos.set(key, analyzeScript(file, padded(block.content, block.loc.start.line), block.loc.start.line, true));
    }
    let templateWords = null;
    let vhtmlSites = [];
    if (descriptor.template && descriptor.template.content.trim()) {
      const tpl = analyzeTemplate(file, descriptor.template);
      templateWords = tpl.words;
      vhtmlSites = tpl.vhtml;
    }
    judgeVhtml(vhtmlSites, scriptInfos);
    judgeUnused(file, scriptInfos, templateWords, true);
  }
  if (file.endsWith('.js')) judgeUnused(file, scriptInfos, null, false);
}

/* ---------------- 输出与退出码 ---------------- */
findings.sort((a, b) => (a.file + ':' + String(a.line).padStart(6) + a.rule).localeCompare(b.file + ':' + String(b.line).padStart(6) + b.rule));
for (const f of findings) {
  console.log(`${f.file}:${f.line}  ${f.level === 'error' ? 'error  ' : 'warning'}  ${f.rule.padEnd(18)} ${f.msg}`);
}
const errors = findings.filter((f) => f.level === 'error').length;
const warnings = findings.length - errors;
console.log(`lint 完成：检查 ${files.length} 个文件，${errors} 个错误，${warnings} 个警告${errors ? '（有错误，退出码 1）' : warnings ? '（仅警告，退出码 0）' : '，全部通过'}`);
process.exit(errors ? 1 : 0);
