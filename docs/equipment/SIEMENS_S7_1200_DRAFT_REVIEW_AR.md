# مسودة اعتماد قطع — Siemens S7-1200 Control Panel

> **تنبيه سلامة:** الملف [siemens_s7_1200_draft_export.json](siemens_s7_1200_draft_export.json) هو **مسودة مبدئية مستخرجة من الدليل الرسمي** (`verified_from_manual: false`) وممنوع من التفعيل التلقائي حتى استكمال مطابقة لوحة البيانات والمراجعة والاعتماد البشري من شخصين مختلفين وفق [VERIFIED_KB_REVIEW_AR.md](../VERIFIED_KB_REVIEW_AR.md).

## 1. القطع والمراجع المستخرجة من دليل Siemens (`A5E02486680-AQ`, `V4.7 12/2024`)

| رقم القطعة | الوصف | المواصفات والمرجع الفعلي في الدليل |
|---|---|---|
| `6ES7214-1AG40-0XB0` | `CPU 1214C DC/DC/DC` | جهد التغذية `20.4–28.8 V DC`، الأبعاد `110×100×75 مم`، الوزن `415 جم`، الاستطاعة `12 W` — صفحات **46–48، 52–55، 1127، 1132، 1138** |
| `6EP1332-1SH71` | `PM 1207 Power Supply` | دخل `120/230 V AC`، خرج `24 V DC / 2.5 A` — صفحات **1267 و1277** (+ احتياطات العزل صفحات **46، 47، 55**) |

## 2. ما ينقص للاعتماد الفعلي (`verified`)
أثناء مراجعتكم للوحة التحكم الفعلية والدليل، يلزم تزويد الحقول الأربع الحقيقية:
1. `nameplate_reference` — مرجع لوحة البيانات الداخلي للمعدة
2. `reviewed_by` — معرّف المراجع الهندسي الأول
3. `approved_by` — معرّف المعتمد الثاني المستقل (مختلف عن الأول)
4. `approval_reference` — رقم/مرجع تذكرة الاعتماد

وعند اكتمالها ووضع `"verified_from_manual": true` في نسخة محلية:
```powershell
.\.venv\Scripts\python.exe scripts\import_oem_data.py --input .\oem_exports\siemens_s7_1200.json
.\.venv\Scripts\python.exe scripts\import_oem_data.py --input .\oem_exports\siemens_s7_1200.json --apply
```
