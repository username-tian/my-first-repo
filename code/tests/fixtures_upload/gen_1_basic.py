# -*- coding: utf-8 -*-
"""造老格式测试样本（只用独立的 LibreOffice 无界面进程转换，不碰用户正开着的 WPS）。
输出到 fixtures/：OOXML 源文件 + 转出的 doc/xls/ppt/rtf/odt/ods/odp + 文本编码变体 + html。"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
os.makedirs(FX, exist_ok=True)

from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches, Pt as PPt
import datetime

# ---- docx 源：段落 + 表格 + 页眉页脚 ----
d = Document()
d.add_heading("瀚海测试单位差旅费管理办法", 0)
d.add_paragraph("第一条 为规范差旅费管理，依据国家有关规定，结合本单位实际，制定本办法。")
d.add_paragraph("第二条 本办法适用于本单位全体在职职工因公出差发生的城市间交通费、住宿费、伙食补助费和市内交通费。")
t = d.add_table(rows=4, cols=3)
for r, row in enumerate([["人员类别", "住宿费标准（元/人·天）", "伙食补助费（元/人·天）"],
                         ["司局级", "650", "130"], ["处级及以下", "500", "130"], ["南方部分城市（另加）", "200", "50"]]):
    for c, v in enumerate(row):
        t.cell(r, c).text = v
d.add_paragraph("第三条 出差人员应当严格按规定乘坐交通工具。乘坐飞机的，须经单位领导批准。")
d.add_paragraph("关于印发《科研项目管理办法》的通知（测试附录）。")
sec = d.sections[0]
sec.header.paragraphs[0].text = "瀚海测试单位文件  瀚发〔2026〕12号"
sec.footer.paragraphs[0].text = "内部资料 注意保存"
d.save(os.path.join(FX, " Travel".strip() + "制度.docx"))

# ---- xlsx 源：日期/数值/百分比/公式/合并 ----
wb = Workbook()
ws = wb.active
ws.title = "经费预算"
ws.append(["项目编号", "项目名称", "预算金额（万元）", "执行率", "负责人", "截止日期", "备注"])
rows = [["HX2026001", "智能检索平台升级", 120.5, 0.875, "张工", datetime.datetime(2026, 12, 31), "重点项"],
        ["HX2026002", "涉密终端加固", 45, 1.0, "李工", datetime.datetime(2026, 6, 30), ""],
        ["HX2026003", "数据治理与共享", 88.25, 0.62, "王工", datetime.datetime(2027, 3, 15), "跨年"],
        ["合计", "", 253.75, "", "", "", ""]]
for r in rows:
    ws.append(r)
for row in ws.iter_rows(min_row=2, max_row=4):
    row[2].number_format = '#,##0.00'
    row[3].number_format = '0.0%'
    row[5].number_format = 'yyyy"年"m"月"d"日"'
ws2 = wb.create_sheet("人员名单")
ws2.append(["姓名", "部门", "电话"])
ws2.append(["赵一", "综合处", "0101"])
ws2.append(["钱二", "科研处", "0102"])
wb.save(os.path.join(FX, "经费预算.xlsx"))

# ---- pptx 源：3 页（含表格、备注）----
prs = Presentation()
s1 = prs.slides.add_slide(prs.slide_layouts[1])
s1.shapes.title.text = "2026 年度工作汇报"
s1.placeholders[1].text = "一、总体进展\n二、重点项目\n三、下一步计划"
s1.notes_slide.notes_text_frame.text = "备注：汇报时长控制在 15 分钟。"
s2 = prs.slides.add_slide(prs.slide_layouts[5])
s2.shapes.title.text = "重点项目进展"
tbl = s2.shapes.add_table(2, 3, Inches(1), Inches(2), Inches(8), Inches(1.5)).table
for c, v in enumerate(["项目", "进度", "负责人"]):
    tbl.cell(0, c).text = v
for c, v in enumerate(["检索平台升级", "85%", "张工"]):
    tbl.cell(1, c).text = v
s3 = prs.slides.add_slide(prs.slide_layouts[1])
s3.shapes.title.text = "下一步计划"
s3.placeholders[1].text = "完成验收并上线运行。"
prs.save(os.path.join(FX, "工作汇报.pptx"))

# ---- 文本编码变体 + html ----
TXT = "设备维护记录\n\n2026-11-20 更换机房空调滤网，巡检正常。\n2026-11-21 备份数据库，校验通过。"
open(os.path.join(FX, "utf8bom.txt"), "wb").write(b"\xef\xbb\xbf" + TXT.encode("utf-8"))
open(os.path.join(FX, "utf16le.txt"), "wb").write(b"\xff\xfe" + TXT.encode("utf-16-le"))
open(os.path.join(FX, "utf16nobom.txt"), "wb").write(TXT.encode("utf-16-le"))
open(os.path.join(FX, "gbk.txt"), "wb").write(TXT.encode("gbk"))
open(os.path.join(FX, "utf8.txt"), "wb").write(TXT.encode("utf-8"))
open(os.path.join(FX, "test.html"), "wb").write("""<!DOCTYPE html><html><head><meta charset="utf-8"><title>会议纪要</title>
<style>body{font-size:14px}</style></head><body>
<h1>项目周例会纪要</h1><p>时间：2026年11月20日&nbsp;14:00<br>地点：三楼会议室</p>
<table border="1"><tr><th>议题</th><th>结论</th></tr><tr><td>接口联调</td><td>本周完成</td></tr></table>
<script>var x = "<b>不应出现</b>";</script><p>会后请各&nbsp;组&nbsp;更新计划。</p></body></html>""".encode("utf-8"))
print("OOXML/文本源已生成:", sorted(os.listdir(FX)))

# ---- LibreOffice 无界面转换（独立配置目录，不与任何已开实例冲突）----
SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.exe"
PROFILE = "file:///E:/hanhai/_tmp/zcode_upload_20261125/lo_profile"
env = dict(os.environ, MSYS2_ARG_CONV_EXCL="*")
JOBS = [("制度.docx", "doc", "MS Word 97"), ("制度.docx", "rtf", "rtf"), ("制度.docx", "odt", "odt8"),
        ("经费预算.xlsx", "xls", "MS Excel 97"), ("经费预算.xlsx", "ods", "ods8"),
        ("工作汇报.pptx", "ppt", "MS PowerPoint 97"), ("工作汇报.pptx", "odp", "odp8")]
for src, ext, flt in JOBS:
    if src == "制度.docx" and ext == "doc":
        pass
    r = subprocess.run([SOFFICE, "--headless", "--norestore", f"-env:UserInstallation={PROFILE}",
                        "--convert-to", f"{ext}:{flt}", "--outdir", FX, os.path.join(FX, src)],
                       capture_output=True, text=True, timeout=180, env=env)
    print(f"{src} -> {ext}: rc={r.returncode}", (r.stdout or r.stderr).strip().replace("\n", " ")[:120])
print("全部样本:", sorted(os.listdir(FX)))
