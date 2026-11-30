# -*- coding: utf-8 -*-
"""对话回答 → 文稿正文（D133）。

「把回答转成文档」时，回答是对话口吻：开场白（好的，以下是……）、结尾客套（如需调整请告诉我）、
行内的引用标记（[1]《制度名》）、（出自附件）一类出处说明。对话里看着自然，进了 Word 就是杂质——
用户拿到的应当是一份能直接用的文稿。这里只动「确定是对话痕迹」的部分：

- 开头连续几行：不是标题，以寒暄 /「以下是」/「我已…」/「根据您…」起头的短行；
- 结尾连续几行：以「如需」「需要我」「希望…」起头的短行，或 AI 免责声明（注：本内容仅供参考……）；
- 行内引用标记、出处括注、「（出自附件）」；
- 自贬式开场 / 收尾：「目前我无法直接导出或生成文件……但我可以把内容整理如下」——后面其实就是成稿
  （本地 4B 对出文件类请求 3/3 这样开头，实测）。只认第一人称 + 出不了「文件」类对象的说法；
- 结尾的「需要补填的项」清单（写材料留 `____` 的约定带出来的，见 `routers/chat.py` 的 `_BLANK_RULE`）：
  它是给用户的提示，不是文稿的一部分。只认「清单标题行 + 其后全是列表项 / 提示引用」且位于全文后 40% 的块。

公文自身的话术不动：「根据《X》，现就……通知如下：」是正文开头，「以上通知请遵照执行」
「注：本通知自发布之日起施行」是正文结尾。宁可漏删，不可误删：每条规则都要求短行 + 明确的对话起头词，
且至少留一行。对话界面上的回答不走这里（原样显示）。"""
import re

_CANT_MAKE_FILE = (r"(无法|不能|没办法|不支持)(直接)?(导出|生成|创建|输出|制作)[^\n]{0,12}?"
                   r"(\.?[pP][pP][tTxX]{1,3}|[wW]ord|[eE]xcel|[pP][dD][fF]|文件|文档|表格|幻灯)")
_SELF_DEPRECATE = r"(目前|当前|暂时)?\s*(我|本助手)(这边|这里)?" + _CANT_MAKE_FILE
_HEAD = re.compile(
    r"^(好的|当然|没问题|可以|明白了|收到)([，,]?\s*(可以|没问题|的))?[，,。！!\s]|^(以下|下面)(是|为|给出)|"
    r"^我(已|已经|将|会|可以|按|根据|为您|为你|帮您|帮你)|^(已|现)(为|帮|按)(您|你)|"
    r"^(根据|按照|结合)(您|你)|"
    r"^" + _SELF_DEPRECATE + r"|^作为\s*(AI|人工智能)(助手|模型)?[，,]?\s*(我|本助手)(这边|这里)?" + _CANT_MAKE_FILE)
_TAIL = re.compile(
    r"^(如需|如有(需要|其他|疑问|修改|问题)|需要我|如果(需要|您|你|还想)|欢迎|请问(还|是否)|"
    r"希望(以上|这份|这个|能|它)|祝您|以上(内容|信息|文字|回答|文稿|生成)|"
    r"^[\*（(]{0,2}注[:：][^\n]{0,40}(AI|模型|人工智能|仅供参考|人工核|未启用知识库|未检索知识库|基于通用"
    r"|标准模板|通用模板)|"
    r"(本|该)(回答|内容|文稿|文件)(由|经)[^\n]{0,8}(AI|模型|人工智能)|"
    # 模板使用提示（4B 实测收尾）：「（本函可直接用于打印或电子发送……）」「*注：本邀请函可根据……调整。*」
    # ——「注：本通知由办公室拟定，解释权归办公室所有」是公文自身的话，不匹配
    r"^[（(]本(函|文|模板|通知|说明|信)[^）)\n]{0,10}可直接(用于)?(打印|使用|发送|套用)|"
    r"^[\*（(]{0,2}注[:：]本[^\n]{1,12}可根据[^\n]{0,24}(调整|修改)[^\n]{0,6}[\*）)]{0,2}$|"
    r"^[（(]?(注[:：]?)?\s*" + _SELF_DEPRECATE + "|"
    r"^>{1,2}\s*(?:提示|温馨提示|小贴士|说明)[:：][^\n]{0,80}(?:需要我|协助|完善|优化|补充))")
_RULE = re.compile(r"^[-*_]{3,}\s*$")       # Markdown 分隔线：开场白后面那条「---」
_FILL_HEAD = re.compile(r"^[^\w\s]{0,2}\s*\*{0,2}\s*(?:需要|需|请)(?:您)?(?:补填|填写|补充|填入)"
                        r"的?(?:项|信息|内容|地方|位置)\s*[:：]?\s*\*{0,2}\s*[:：]?\s*$")
_LIST_LINE = re.compile(r"^\s*(?:[-*•·]|\d{1,2}[.、)）]|[①-⑳])")
_TIP_LINE = re.compile(r"^>{1,2}\s*")
_CITE = re.compile(r"\[\d+(?:\s*[,，、\-]\s*\d+)*\](\s*[《「][^》」\n]{1,60}[》」])?")
_FROM_ATTACHMENT = re.compile(r"[（(](出自|来自|摘自|依据)附件[^）)\n]{0,24}[）)]")
_LEFTOVER = re.compile(r"[（(]\s*(?:出处|来源|见|详见)?\s*[:：]?\s*[）)]")      # 引用标记删后留下的空括注


def document_body(text: str) -> str:
    """把一条对话回答整理成文稿正文（去开场白、结尾客套、引用标记与出处括注）。空文本原样返回。"""
    if not text or not text.strip():
        return text or ""
    lines = text.replace("\r\n", "\n").split("\n")
    body = [i for i, ln in enumerate(lines) if ln.strip()]
    drop: set[int] = set()
    for i in body:                                  # 开头：连续的对话起头行
        ln = lines[i].strip()
        if drop and _RULE.match(ln):                # 开场白刚被删掉：紧跟的分隔线一并删
            drop.add(i)
            continue
        if ln.startswith(("#", "|")) or len(ln) > 120 or not _HEAD.search(ln):
            break
        drop.add(i)
    for pos, i in enumerate(body):                   # 结尾的「需要补填的项」清单：标题行 + 其后全是列表 / 提示
        ln = lines[i].strip()
        if pos < len(body) * 0.6 or not _FILL_HEAD.match(ln):
            continue
        rest = [lines[j].strip() for j in body[pos + 1:]]
        if rest and all(len(x) <= 160 and (_LIST_LINE.match(x) or _TIP_LINE.match(x) or _TAIL.search(x))
                        for x in rest):
            drop.update(body[pos:])
        break
    lowest = max(drop, default=-1)
    for i in reversed(body):                        # 结尾：连续的客套 / 免责声明 / 紧挨着的分隔线
        ln = lines[i].strip()
        if i in drop:                               # 清单块已删：接着往上看它上面紧挨的行
            lowest = i
            continue
        if _RULE.match(ln) and lowest > i:           # 尾部已删掉东西：它上面那条「---」一并删
            drop.add(i)
            lowest = i
            continue
        if ln.startswith(("#", "|")) or len(ln) > 160 or not _TAIL.search(ln):
            break
        drop.add(i)
        lowest = i
    if len(drop) >= len(body):                      # 至少留一行：全是「痕迹」就当没有痕迹
        drop = set()
    out = "\n".join(ln for i, ln in enumerate(lines) if i not in drop)
    out = _CITE.sub("", out)
    out = _FROM_ATTACHMENT.sub("", out)
    out = _LEFTOVER.sub("", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()
