# -*- coding: utf-8 -*-
"""第二批样本：覆盖真实文件里常见的结构差异。
- 英文 Word（压缩片/单字节路径）、带域代码与超链接页脚的 Word
- 大共享字符串表（SST 跨 CONTINUE 记录）+ 公式/错误值/布尔值的 Excel
- 改扩展名（.doc→.docx、.xlsx→.xls）、网页/CSV 存成 .xls、MHTML 单文件网页
- 手写 Word 风格 RTF（GBK 转义、域、文本框、\\bin 二进制、书签、表格、页脚域）
只动 fixtures/ 目录；LibreOffice 转换用独立无界面进程。"""
import os, subprocess
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.exe"
env = dict(os.environ, MSYS2_ARG_CONV_EXCL="*")


def lo(src, ext, tag):
    prof = "file:///" + os.path.join(HERE, "lo_" + tag).replace("\\", "/")
    r = subprocess.run([SOFFICE, "--headless", "--norestore", f"-env:UserInstallation={prof}",
                        "--convert-to", ext, "--outdir", FX, os.path.join(FX, src)],
                       capture_output=True, text=True, timeout=240, encoding="utf-8", errors="replace", env=env)
    print(f"  {src} -> {ext}: rc={r.returncode}")


# ---- 1a 英文 Word：纯 ASCII → 老格式会用「压缩片」单字节存储 ----
d = Document()
d.add_heading("Travel Expense Policy", 0)
d.add_paragraph("Section 1. Purpose. This policy regulates travel expenses for all staff.")
d.add_paragraph("Section 2. Lodging limits are 650 RMB per night for senior staff and 500 RMB for others.")
d.add_paragraph("Contact: travel-office@example.com  Ext. 1234")
d.save(os.path.join(FX, "policy_en.docx"))

# ---- 1b 带域代码/超链接页脚的中文 Word ----
d = Document()
d.add_heading("带域代码的测试通知", 0)
d.add_paragraph("正文第一段：下面有超链接与脚注引用。")
p = d.add_paragraph("详见外部链接：")
h = OxmlElement("w:hyperlink")
r = OxmlElement("w:r")
t = OxmlElement("w:t")
t.text = "打开门户"
r.append(t)
h.append(r)
p._p.append(h)
d.add_paragraph("正文最后一段。")


def field(par, instr, cached):
    for kind, text in (("begin", None), ("instr", instr), ("separate", None), ("text", cached), ("end", None)):
        run = par.add_run()
        if kind == "instr":
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = f" {text} "
        else:
            el = OxmlElement("w:fldChar") if kind != "text" else OxmlElement("w:t")
            el.set(qn("w:fldCharType"), kind) if kind != "text" else None
            if kind == "text":
                el.text = text
        run._r.append(el)


fp = d.sections[0].footer.paragraphs[0]
fp.add_run("第 ")
field(fp, "PAGE", "3")
fp.add_run(" 页 共 ")
field(fp, "NUMPAGES", "12")
fp.add_run(" 页")
d.save(os.path.join(FX, "域代码.docx"))

# ---- 2 大 SST + 公式 ----
wb = Workbook()
ws = wb.active
ws.title = "明细"
ws.append(["序号", "名称（各不相同的长名称，用来撑大共享字符串表）", "数值", "公式", "说明"])
for i in range(1, 401):
    ws.append([i, f"第{i}号项目：涉密内网智能检索平台升级与数据治理专项经费预算明细表第{i}行", i * 1.5, None,
               "普通文本说明"])
ws["E2"] = "=SUM(C2:C401)"
ws["E3"] = "=C3/0"
ws["E4"] = '=IF(C4>2,"大于二","不大于二")'
ws["E5"] = "=C5>100"
ws["E6"] = "=B6&\"-后缀\""
ws2 = wb.create_sheet("图表页数据")
ws2.append(["月", "值"])
for m in range(1, 7):
    ws2.append([f"{m}月", m * 10])
wb.save(os.path.join(FX, "大表.xlsx"))

# ---- 3 改扩展名 / 网页与 CSV 存成 .xls / MHTML ----
import shutil
shutil.copyfile(os.path.join(FX, "制度.doc"), os.path.join(FX, "制度_改名docx.doc"))     # 老格式冒充 .docx
shutil.copyfile(os.path.join(FX, "经费预算.xlsx"), os.path.join(FX, "预算_改名xls.xls"))  # 新格式冒充 .xls
open(os.path.join(FX, "网页表格.xls"), "wb").write("""<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel">
<head><meta http-equiv="Content-Type" content="text/html; charset=gbk"></head><body><table border=1>
<tr><td>设备编号</td><td>名称</td><td>数量</td></tr><tr><td>A-01</td><td>交换机</td><td>12</td></tr>
</table></body></html>""".encode("gbk"))
open(os.path.join(FX, "逗号文本.xls"), "wb").write("姓名,部门,电话\r\n张三,综合处,0101\r\n李四,科研处,0102\r\n".encode("gbk"))
open(os.path.join(FX, "单文件网页.doc"), "wb").write("""MIME-Version: 1.0
Content-Type: multipart/related; boundary="----=_NextPart_html"

------=_NextPart_html
Content-Transfer-Encoding: quoted-printable
Content-Type: text/html; charset="utf-8"

<html><head><meta charset=3D"utf-8"></head><body><h1>=E7=B3=BB=E7=BB=9F=E5=AF=BC=E5=87=BA=E7=9A=84=E6=96=87=E6=A1=A3</h1>
<p>=E8=BF=99=E6=98=AF=E7=94=B1=E4=B8=9A=E5=8A=A1=E7=B3=BB=E7=BB=9F=E5=AF=BC=E5=87=BA=E7=9A=84=E7=BD=91=E9=A1=B5=E6=96=87=E6=A1=A3=E3=80=82</p>
<table><tr><td>=E9=87=91=E9=A2=9D</td><td>500</td></tr></table></body></html>

------=_NextPart_html--
""".encode("ascii"))

# ---- 4 手写 Word 风格 RTF（GBK 转义）----


def gbk_esc(s):
    return "".join(f"\\'{b:02x}" for b in s.encode("gbk"))


LINK = "http://portal.intranet/x"
rtf = r"{\rtf1\ansi\ansicpg936\deff0\deflang1033\uc1" + "\r\n" + \
      r"{\fonttbl{\f0\fnil\fcharset134 " + gbk_esc("宋体") + r";}{\f1\froman\fcharset0 Times New Roman;}}" + "\r\n" + \
      r"{\colortbl;\red0\green0\blue0;\red255\green0\blue0;}" + "\r\n" + \
      r"{\*\generator Riched20 10.0;}" + "\r\n" + \
      r"{\stylesheet{\s1\sbasedon0 Normal;}{\*\cs10 Hyperlink;}}" + "\r\n" + \
      r"{\info{\title " + gbk_esc("文档属性标题不应出现") + r"}{\author Somebody}}" + "\r\n" + \
      r"\viewkind4\uc1\pard\f0\fs28\b " + gbk_esc("关于加强机房管理的通知") + r"\b0\par" + "\r\n" + \
      r"\pard\fs21 " + gbk_esc("第一条 ") + r"{\field{\*\fldinst HYPERLINK " + f'"{LINK}"' + r"}{\fldrslt " + gbk_esc("点此查看制度原文") + r"}}\par" + "\r\n" + \
      r"{\bkmkstart _Ref123}" + gbk_esc("第二条 机房出入须登记。") + r"{\bkmkend _Ref123}\par" + "\r\n" + \
      r"\trowd\cellx2000\cellx4000 " + gbk_esc("设备名称") + r"\cell " + gbk_esc("数量") + r"\cell\row" + "\r\n" + \
      r"\pard " + gbk_esc("交换机") + r"\cell 12\cell\row" + "\r\n" + \
      r"{\shp{\sp{\sn shapeType}{\sv 202}}{\sp{\sn wzName}{\sv Textbox 3}}{\shptxt\pard\plain " + gbk_esc("文本框里的文字") + r"\par}}\par" + "\r\n" + \
      r"{\pict\wmetafile8\picwgoal1000\pichgoal500\bin 12 " + "{\\}\\braces0 " + r"}" + "\r\n" + \
      r"\pard " + gbk_esc("正文结束。") + r"\par" + "\r\n" + \
      r"{\footer\pard " + gbk_esc("第 ") + r"{\field{\*\fldinst PAGE}{\fldrslt 3}}" + gbk_esc(" 页") + r"\par}" + "\r\n" + \
      r"}"
open(os.path.join(FX, "手写Word风格.rtf"), "wb").write(rtf.encode("latin-1"))

for src, ext, tag in (("policy_en.docx", "doc", "en"), ("域代码.docx", "doc", "fld"), ("大表.xlsx", "xls", "big")):
    lo(src, ext, tag)
print(sorted(f for f in os.listdir(FX)))
