# مسودة اعتماد سجل قطعة — Grundfos CR 5 Model A (POS-105)

> **تنبيه سلامة:** الملف [grundfos_cr5_model_a_draft_export.json](grundfos_cr5_model_a_draft_export.json) هو **مسودة مبدئية مستخرجة من الكتيب الرسمي** (`verified_from_manual: false`) وممنوع من التفعيل التلقائي حتى استكمال المراجعة والاعتماد البشري من شخصين مستقلين وفق [VERIFIED_KB_REVIEW_AR.md](../VERIFIED_KB_REVIEW_AR.md).

## 1. البيانات المستخرجة ومراجع الصفحات

| البند | القيمة في المسودة | مرجع الكتيب (`96546866 0407`) |
|---|---|---|
| اسم المعدة | `Grundfos CR 5 Model A` | الغلاف + صفحة 2–3 |
| موضع الرسم | `POS-105` (`Shaft seal`, M28) | صفحة 4 و9 و19 |
| عزم شد مانع التسرب (105) | `35 Nm` | القسم 2، صفحة 4 |
| عزم شد براغي التثبيت الثلاثة (113, M5) | `2.5 Nm` | القسم 2، صفحة 4 |
| الأدوات المخصصة | مفتاح `SV2007` (B) + سداسي `SV2012` (J) + مفتاح عزم `SV0269` / `SV0438` | القسم 3، صفحة 5–6 |
| احتياطات ما قبل الفك | فصل الكهرباء، إغلاق صمامات العزل، إزالة الكابل، الانتباه لمركز الثقل | القسم 4.1.1، صفحة 7 |
| خطوات الفك والتركيب | الأقسام 4.2.1 و4.3.1 و4.3.2 وضبط الارتفاع `0.5x` | صفحة 8–9 |

## 2. خطوات الاعتماد قبل الإدخال إلى `data/kb/`

1. طابق **لوحة بيانات المضخة الفعلية** (`Type key`, `Model`, `Product number`) مع صفحات 2–3 من الكتيب، وأدخل مرجعًا داخليًا للأصل في `nameplate_reference` بدل `[REPLACE_WITH_INTERNAL_ASSET_REF]`.
2. تحقق من أن موضع `POS-105` يطابق طقم مانع التسرب الفعلي للمضخة، ومن مقاس براغي المحرك (`pos. 28`) والقارنة (`pos. 9`) في جدول صفحة 4.
3. راجع الخطوات والعزم والتحذيرات بواسطة **مراجع هندسي أول** (`reviewed_by` + `reviewed_at`) ثم **معتمد ثانٍ مستقل** (`approved_by` + `approved_at` + `approval_reference`).
4. غيّر `"verified_from_manual": false` إلى `true` في نسخة محلية (مثلاً تحت `oem_exports/`).
5. شغّل أولاً الفحص الجاف ثم التطبيق:

```powershell
.\.venv\Scripts\python.exe scripts\import_oem_data.py --input .\oem_exports\grundfos_cr5_model_a.json
.\.venv\Scripts\python.exe scripts\import_oem_data.py --input .\oem_exports\grundfos_cr5_model_a.json --apply
```

> **ملاحظة اختبارات المستودع:** اختبارات `backend/tests/test_api_flow.py` و`test_kb_validation.py` و`scripts/smoke_api.py` تتحقق حاليًا من وجود **6 قطع / معدتين** في `data/kb/`. عند إضافة ملف معدة ثالث إلى `data/kb/` في بيئة الإنتاج أو في فرع جديد، يجب تحديث تلك الاختبارات لتعكس الكتالوج المعتمد الجديد.
