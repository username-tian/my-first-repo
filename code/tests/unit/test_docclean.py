# -*- coding: utf-8 -*-
"""回答转文档时的文稿整理（docclean.document_body，D133）。

对话里的回答带开场白、结尾客套、引用标记——直接进 Word 就不是一份「能直接用的文稿」。
钉住三件事：对话痕迹被清掉；公文自身的话术一字不动；全文都是痕迹时宁可原样保留，不清成空文。"""
from hanhai_server.docclean import document_body


def test_strips_conversation_wrappers_and_citations():
    ans = ("好的，以下是根据制度库起草的通知：\n\n"
           "# 关于规范差旅报销的通知\n\n"
           "各处室：\n\n"
           "处级及以下人员住宿标准为每人每天450元[1]《差旅费管理办法》，北京、上海为500元"
           "（见 [2]《差旅住宿标准》）。（出自附件）\n\n"
           "以上通知，请遵照执行。\n\n"
           "如需调整措辞或补充内容，请告诉我。\n\n注：本内容由 AI 生成，仅供参考。")
    doc = document_body(ans)
    assert doc.startswith("# 关于规范差旅报销的通知")
    assert doc.endswith("以上通知，请遵照执行。")
    assert "好的" not in doc and "如需" not in doc and "AI 生成" not in doc
    assert "450元，北京、上海为500元。" in doc and "[" not in doc and "出自附件" not in doc and "（）" not in doc


def test_official_wording_is_untouched():
    doc = ("根据《差旅费管理办法》，现就规范差旅报销有关事项通知如下：\n\n一、住宿标准\n\n"
           "处级及以下人员每人每天 450 元。\n\n以上通知，请遵照执行。\n\n注：本通知自发布之日起施行。")
    assert document_body(doc) == doc


def test_wrappers_count_only_at_the_ends_and_never_empty_the_text():
    body = "一、总则\n如需了解更多，请联系综合处。\n二、附则"          # 中间的「如需」是正文
    assert document_body(body) == body
    assert document_body("好的，以下是我为您整理的说明：") == "好的，以下是我为您整理的说明："   # 只有一行：原样保留
    assert document_body("") == "" and document_body(None) == "" and not document_body("  \n ").strip()
    title_first = "关于加强机房管理的通知\n\n各部门：\n请遵照执行。"      # 首行是公文标题：不是寒暄
    assert document_body(title_first) == title_first


def test_strips_self_deprecating_file_preamble_and_coda():
    """本地 4B 对出文件类请求的回答（实测 3/3）：先说「我无法直接导出或生成文件」，其后才是成稿。"""
    ans = ("目前我无法直接导出或生成文件（如Word、PDF、PPT、Excel）供您下载。但您可以将以下内容复制到相应的"
           "文档编辑工具中，我已按格式要求整理好内容，便于您直接使用：\n\n---\n\n"
           "## 差旅费说明（模板）\n\n### 一、基本信息\n- 出差人姓名及工号\n\n"
           "（注：我无法直接生成文件，以上内容请复制到编辑工具中使用。）")
    assert document_body(ans) == "## 差旅费说明（模板）\n\n### 一、基本信息\n- 出差人姓名及工号"
    assert document_body("作为AI助手，我无法直接生成 .pptx 文件。下面是每页内容：\n\n## 第一页 封面\n- 标题") \
        == "## 第一页 封面\n- 标题"
    assert document_body("我这边无法生成 PPT，内容如下：\n\n# 培训要点\n一、安全") == "# 培训要点\n一、安全"
    # 只认「出不了文件」：情况说明里的第一人称叙述、正文中段的同款句子、超长首行，都不动
    note = "我单位无法按期完成整改，现将有关情况说明如下：\n一、原因\n我无法确认该事项。"
    assert document_body(note) == note
    assert document_body("一、总则\n目前我无法直接生成文件。\n二、附则") == "一、总则\n目前我无法直接生成文件。\n二、附则"
    long_first = "目前我无法直接生成文件，" + "现将有关情况说明如下，" * 12 + "\n一、原因"
    assert document_body(long_first) == long_first
    only = "目前我无法直接生成文件。"                       # 全文只有这一句：原样保留，不清成空文
    assert document_body(only) == only


def test_strips_trailing_fill_in_list_but_keeps_official_lists():
    """写材料留空约定带出来的结尾清单（4B 实测原文形态）：对话里是提示，进 Word 不是正文。"""
    letter = ("**项目验收会议邀请函**\n\n尊敬的各位领导、专家：\n\n会议时间：____年____月____日  上午____时\n\n"
              "特此邀请。\n\n____单位（盖章）\n____年____月____日")
    ans = ("当然可以，以下是一份正式、规范的项目验收会议邀请函模板，您可以根据具体项目信息进行修改和补充：\n\n"
           "---\n\n" + letter + "  \n\n---\n\n🔹**需要补填的项：**  \n1. 项目名称（如：智慧校园建设项目）  \n"
           "2. 会议时间（具体日期和时间）  \n- 会议地点\n\n> 提示：若需添加议程也可进一步补充。是否需要我协助完善？")
    assert document_body(ans) == letter
    # 公文自己的结尾清单（附件目录）不动；清单标题后面混有正文段落、或位于全文前段时也不动
    notice = ("关于开展检查的通知\n\n各部门：\n现定于下周开展检查。\n\n附件：\n1. 检查表\n2. 回执\n如需说明请来电。")
    assert document_body(notice) == "关于开展检查的通知\n\n各部门：\n现定于下周开展检查。\n\n附件：\n1. 检查表\n2. 回执"
    mixed = "一、总则\n内容。\n\n需要补填的项：\n1. 项目名称\n本段是正文，不是清单项，必须保留。"
    assert document_body(mixed) == mixed
    early = "需要补填的项：\n1. 项目名称\n\n# 标题\n正文第一段。\n正文第二段。"
    assert document_body(early) == early
    # 清单块后面跟一句 AI 说明也算（实测形态）；模板使用提示、AI 出处说明属对话痕迹，公文自身的「注」不动
    with_note = letter + "\n\n---\n\n**需要补填的项**：\n1. 联系人姓名\n2. 联系电话\n\n（注：以上内容为标准模板，具体信息请根据实际情况补充。）"
    assert document_body(with_note) == letter
    body = "一、总则\n正文。"
    for tail in ("（本函可直接用于打印或电子发送，建议使用公司正式信头）",
                 "*注：本邀请函可根据项目名称、时间进行调整。*",
                 "（注：本通知未启用知识库检索，内容基于通用规范起草。）",
                 "> 说明：本通知为通用模板，可根据实际情况填写。是否需要我协助完善？"):
        assert document_body(body + "\n\n" + tail) == body, tail
    official = "一、总则\n正文。\n\n*注：本通知由学校安全管理办公室拟定，解释权归办公室所有。*"
    assert document_body(official) == official
