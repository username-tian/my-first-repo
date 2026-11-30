# 上传链路测试样本（`upload_formats_e2e.py` 用）

二进制样本，全部由本目录的两个脚本生成（无任何真实业务数据）：

| 样本 | 内容 | 来源 |
|---|---|---|
| `policy97.doc` / `policy.odt` / `policy_libo.rtf` | 同一份「差旅费管理办法」：段落 + 表格 + 页眉页脚 | `制度.docx` 分别转 Word 97 / ODT / RTF |
| `travel_en.doc` | 纯英文 Word 97（压缩片/单字节路径） | `policy_en.docx` 转 Word 97 |
| `fields.doc` | 含域代码与超链接页脚的 Word 97 | `域代码.docx` 转 Word 97 |
| `budget97.xls` / `budget.ods` / `budget.xlsx` | 同一张「经费预算」：日期、百分比、合计 | `经费预算.xlsx` 分别转 Excel 97 / ODS |
| `bigtable97.xls` | 400 行长中文名 + 公式/错误值/布尔值（共享字符串表跨记录） | `大表.xlsx` 转 Excel 97 |
| `report97.ppt` / `report.odp` | 三页演示：正文、表格、备注 | `工作汇报.pptx` 分别转 PowerPoint 97 / ODP |
| `policy_wordstyle.rtf` | 手写的 Word 风格 RTF：GBK 转义、域、文本框、`\bin`、书签、表格 | 脚本直接写 |
| `minutes.html` / `export_mhtml.doc` / `export_html.xls` / `export_csv.xls` | 网页、MHTML 单文件网页、网页表格与 CSV 冒充的 .xls | 脚本直接写 |

## 重新生成

需要本机装有 LibreOffice（`C:\Program Files\LibreOffice\program\soffice.exe`）与
`python-docx / openpyxl / python-pptx`：

```bash
cd code/tests/fixtures_upload
python -X utf8 gen_1_basic.py     # 基础三件套 + 文本编码变体
python -X utf8 gen_2_variants.py  # 英文/域代码/大表/改扩展名/手写 RTF
```

产物落在 `fixtures_upload/fixtures/`，按上表改名覆盖即可（脚本里的中文原名是转换时的输入名）。
LibreOffice 转换用独立的无界面进程，不影响已打开的 WPS/Office。
