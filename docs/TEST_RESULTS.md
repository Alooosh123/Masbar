# نتائج التحقق والاختبارات — مِسبار

**آخر تحديث للوثيقة:** 3 ديسمبر 2026  
**المستودع:** https://github.com/Alooosh123/Masbar  
**فرع الإصلاح:** `repair-stale-scripts-docs-latency`  
**طلب الدمج:** [PR #50](https://github.com/Alooosh123/Masbar/pull/50)  
**بيئة الاختبار المؤكدة:** GitHub Actions / Ubuntu Linux runner، Docker Compose، Python 3.12، Node.js 22.

> **تنبيه مهم:** هذا التقرير يفصل نتائج CI الفعلية عن الاختبارات التي لم تُشغّل بعد. نتائج 64/64 و34/34 في النسخة الأقدم من هذا الملف تاريخية وتخص تدفقًا سابقًا كان يفتح LOTO ويعرض خطوة وعزمًا تجريبيًا؛ لا تمثل السلوك الحالي ولا تُستخدم كدليل قبول.

---

## 1. النتائج المؤكدة في CI

التشغيل [46971711886](https://github.com/Alooosh123/Masbar/actions/runs/46971711886) على commit `4ba7ccff2f834216ee2af1dadc77b4b34fdce466` اكتمل بنجاح، وأظهر:

| الفحص | النتيجة الفعلية |
|---|---|
| Backend pytest | **200 passed in 6.42s** |
| Frontend TypeScript / production build | SUCCESS |
| Docker Compose configuration | SUCCESS |
| Docker production images | SUCCESS |
| Backend + Frontend runtime smoke | SUCCESS |
| Same-origin `/health` عبر Nginx | SUCCESS |
| Same-origin `/api/v1/equipment` عبر Nginx | SUCCESS |
| إنشاء جلسة عبر واجهة Frontend | SUCCESS |
| إعادة تشغيل Backend واستعادة الجلسة وسجل التدقيق | SUCCESS |
| Backend UID | `10001` |
| Backend root filesystem | read-only |

هذا التشغيل أثبت البناء والتكامل الأساسي واستعادة الجلسة. لم يشغّل Chrome E2E، ولم يثبت الاتصال الحقيقي بمزوّد خارجي.

التشغيل الأحدث [46973358885](https://github.com/Alooosh123/Masbar/actions/runs/46973358885) على commit `8f9c39231bb4b65982f8001607fc1c2130bfbc55` اكتمل أيضًا بنجاح:
- Backend: **200 passed in 7.38s**.
- Frontend production build: SUCCESS.
- Docker image build/runtime smoke: SUCCESS.
- فحص `py_compile` للسكربتات `smoke_api.py` و`e2e_chat.py` و`measure_latency.py`: SUCCESS.
- `scripts/smoke_api.py`: PASS، ورفض صريح لـ LOTO والخطوات، والامتناع عن قيمة العزم التجريبية.
- `scripts/measure_latency.py`: اشتغل بنجاح، وتخطى identify/chat لعدم وجود مفاتيح مهيأة في بيئة CI، وتخطى BM25 لعدم وجود فهرس؛ لم ينشئ أرقام زمن غير مقاسة.

لا يشمل هذا التشغيل تنفيذ Chrome E2E كاملًا، ولا اتصالًا حيًا بمزود AI خارجي.

## 2. اختبار API للسلوك الآمن الحالي

تم تحديث `scripts/smoke_api.py` لإجراء السيناريو التالي ضد Backend عامل:

1. قراءة `/health` والتحقق من أن الكتالوج يحتوي 6 سجلات ضمن عائلتي معدات.
2. إنشاء جلسة على `Caterpillar C15 ACERT`.
3. تحديد سجل موجود `312-5620` والتحقق أن حالته sample، وأنه لم يُؤكد بعد، وأنه لا توجد خطوة أو إجراء متاح.
4. تأكيد الفني لهوية القطعة مع إبقاء `procedure_available=false` ومنع عرض الخطوات.
5. التأكد من رفض تأكيد LOTO برمز `safety_not_verified`.
6. التأكد من رفض خطوة الصيانة برمز `procedure_not_verified` لأن مصدر الإجراء غير معتمد.
7. سؤال العزم والتحقق من الامتناع وعدم تسريب `45` أو `SENR9834`.
8. فحص سجل التدقيق للتأكد من تسجيل حدث التعرف، وتأكيد الهوية، وحجب بوابة السلامة.
9. التأكد من رفض رقم قطعة غير موجود.

أُضيف تشغيل السكربت إلى Docker CI. أول تشغيل بعد إضافته كشف أن الاختبار يتوقع `loto_required` عند طلب الخطوة، بينما التطبيق يحجبها قبل ذلك باستخدام الرمز الأقوى `procedure_not_verified`. تم تصحيح assertion ليطابق الحارس الفعلي دون تغيير منطق السلامة.

**النتيجة الفعلية في التشغيل الأحدث:** التشغيل [46973358885](https://github.com/Alooosh123/Masbar/actions/runs/46973358885) اكتمل بحالة SUCCESS. أظهر سجل Docker:
- `[PASS] Current sample-data safety flow completed successfully.`
- `[PASS] Identification confirmed; LOTO, steps, and sample torque stayed blocked.`
- طلب LOTO أعاد HTTP 409 مع `safety_not_verified`.
- طلب الخطوة أعاد HTTP 409 مع `procedure_not_verified`.
- سجل التدقيق شمل `component_identified` و`part_confirmed` و`safety_gate_blocked_unverified_source` و`torque_abstained_unverified_source`.
- سجل التدقيق شمل أيضًا `torque_abstained_unverified_source`، بما يؤكد تسجيل الامتناع عن العزم التجريبي.
- في التشغيل الأحدث: Backend **200 passed in 7.38s**، وFrontend build وDocker runtime smoke وpy_compile وقياس التخطي نجحت.
  
هذا يثبت التدفق الخادمي الآمن للبيانات التجريبية داخل Docker، وليس أداء VLM حقيقيًا أو اختبار واجهة Chrome على كاميرا فعلية.

## 3. اختبارات أخطاء مزود الرؤية

أُضيفت `backend/tests/test_vision_provider_errors.py` لاختبار الحالات التالية:

| حالة المزود | الرمز المتوقع |
|---|---|
| HTTP 401 | `vision_provider_auth_failed` |
| HTTP 403 | `vision_provider_access_denied` |
| HTTP 404 | `vision_model_not_found` |
| HTTP 429 | `vision_provider_rate_limited` |
| HTTP 503 | `vision_provider_unavailable` |
| Timeout | `vision_provider_timeout` |
| Empty/invalid response | `vision_provider_invalid_response` |

تتحقق الاختبارات من أن أخطاء المزوّد تعود كأخطاء خدمة برسائل آمنة ولا تكشف محتوى الصورة أو تفاصيل المزود الخام، وأن `no_match` يظل امتناعًا آمنًا وليس خطأ اتصال.

## 4. سلوك الواجهة بعد تأكيد الهوية

تم تحديث عرض بطاقات الجلسة حتى تظهر لوحة إيقاف السلامة فور تأكيد الفني هوية قطعة غير معتمدة:

- تعرض الواجهة تحذيرًا حرجًا واضحًا.
- لا تُنشأ قائمة LOTO وهمية.
- لا يظهر زر تأكيد العزل للبيانات غير المعتمدة.
- لا تظهر بطاقة خطوة صيانة.
- لا تظهر قيمة عزم من بيانات sample.

تم بناء الواجهة واختبار البناء في CI؛ لم يُنفذ اختبار يدوي عبر متصفح على جهاز المستخدم ضمن هذا التشغيل.

## 5. اختبار المتصفح E2E

تم تحديث `scripts/e2e_chat.py` ليختبر التدفق الحالي بدل سيناريو الصيانة التجريبي القديم:

- التقاط صورة الاختبار وعرض المعاينة.
- طلب تأكيد المستخدم للصورة قبل إرسالها.
- إرسال الصورة إلى مسار تحديد سجل ضمن الكتالوج.
- تأكيد الفني لهوية القطعة.
- التحقق من ظهور إيقاف السلامة غير المعتمد.
- التحقق من عدم وجود قائمة LOTO أو إجراء/خطوة.
- السؤال عن العزم والتحقق من الامتناع وعدم عرض أي قيمة sample.
- الاحتفاظ بقيود الكاميرا والميكروفون الوهميين في التقرير.

**الحالة:** السكربت محدث، لكن لم يتم تسجيل تشغيل E2E جديد لهذا التدفق في Chrome. لا تستخدم نتيجة 34/34 القديمة كدليل على هذا السيناريو.

## 6. أداة قياس زمن الاستجابة

أُضيفت `scripts/measure_latency.py` لقياس:

- Identify عبر VLM إذا أظهر `/health` وجود إعداد مزود الرؤية.
- Ask عبر مزود المحادثة إذا أظهر `/health` وجود إعداد مزود المحادثة.
- Manual search عبر BM25 إذا كان فهرس الكتيبات محمّلًا والبحث متاحًا ولا تتطلب البيئة جلسة لم يزودها السكربت.

إذا كان المفتاح غير مهيأ، يتخطى السكربت استدعاء المزود ويذكر ذلك في جدول القياس. مؤشرات `vision_ready` و`chat_ready` تعني وجود إعداد المفتاح فقط، ولا تثبت نجاح الاتصال الفعلي.

**الحالة:** الأداة أُضيفت واجتازت التجميع والتشغيل في CI. أثبت التشغيل [46973358885](https://github.com/Alooosh123/Masbar/actions/runs/46973358885) أنها تتخطى identify/chat عند غياب مفاتيح المزوّد، وتتخطى BM25 عند غياب الفهرس. لم تُشغّل على بيئة مزود حقيقية، لذلك لا توجد أرقام Latency خارجية موثقة في هذا التقرير.

## 7. قيود بيئة CI وما لم يتم إثباته

إعداد Backend في CI يستخدم:

- `VISION_PROVIDER=mock`
- `CHAT_PROVIDER=off`
- `DEMO_MODE=true`
- `MANUAL_SEARCH_ENABLED=false`

بالتالي، نجاح CI يثبت منطق التطبيق، اختبارات الأخطاء المحاكية، البناء، ووساطة API واستعادة الجلسات. لا يثبت:

1. نجاح اتصال Cohere أو Gemini أو OpenRouter في Railway.
2. نجاح تحليل صورة حقيقية من هاتف أو معدة صناعية.
3. نجاح المحادثة العامة عبر مزود حقيقي.
4. وجود كتيبات مفهرسة في بيئة الإنتاج أو إمكانية البحث فيها؛ عدد المستندات/المقاطع يعتمد على فهرس التشغيل.
5. صحة إجراءات صيانة أو قيم عزم أو LOTO؛ جميع سجلات الكتالوج الحالية sample.
6. كاميرا أو ميكروفون فعليين أو جودة ASR/TTS على هاتف المستخدم.
7. زمن استجابة VLM أو Chat فعليًا.

## 8. حالة الكتالوج وقواعد السلامة

- العدد الحالي: **6 قطع / عائلتا معدات**.
- السجلات الحالية كلها `sample`.
- لا توجد بيانات صيانة تشغيلية معتمدة لهذه السجلات.
- لا تُستخدم قيمة `45 N·m` أو مرجع `SENR9834` من تقارير الاختبار التاريخية كقيمة تشغيلية حالية.
- لا يوجد Caterpillar 320D في الكتالوج الحالي، ولا تتم إضافته ضمن إصلاحات التوثيق أو الاختبار.
- التعرف البصري مرشح يحتاج مراجعة الفني، ولا يعني اعتماد بيانات الصيانة.

## 9. إعادة تشغيل الاختبارات محليًا

من جذر المستودع:

```powershell
# Backend tests
cd backend
..\.venv\Scripts\python.exe -m pytest -q

# ارجع إلى جذر المشروع وشغّل Backend وFrontend
cd ..
.\.venv\Scripts\python.exe scripts\smoke_api.py --base-url http://127.0.0.1:8010

# E2E: يتطلب Chrome والـ backend والـ frontend عاملين
.\.venv\Scripts\python.exe scripts\e2e_chat.py

# Latency: يتطلب مزودًا مهيأً وفهرسًا إذا أريد قياسهما
.\.venv\Scripts\python.exe scripts\measure_latency.py --base-url http://127.0.0.1:8010 --runs 5
```

لا تستبدل نتيجة أي أمر بنتيجة تشغيل سابق، ولا تسجل قياسات المزود أو E2E ناجحة إلا من مخرجات التشغيل الفعلية.

## 10. حالة الإنتاج

- رابط الواجهة: https://frontend-production-9dd137e1.up.railway.app
- دمج PR #50 بنجاح عبر squash commit `ba11ee2800bf8dd9938320c118fcab1fadafcc89`.
- نشر Backend: Railway deployment `eebb2f82-dd8c-40cb-bb3d-03807de66158` — SUCCESS، Online، replica واحدة.
- نشر Frontend: Railway deployment `4bbaefeb-9bd6-4069-857e-96d5175352fb` — SUCCESS، Online، replica واحدة.
- آخر source commit مستخدم في النشرين `16b038e493b33b2254de2c3dc33cfcbad6dc7cb9` ويحتوي commit الدمج أعلاه.
- فحص صحة Frontend في Railway أصبح `/` لاختبار Nginx والواجهة دون الاعتماد على جاهزية Backend؛ فحص Backend يظل `/health`. تمرير `/health` العام من Nginx إلى Backend ما زال متاحًا.
- بيئة Railway production تعرض خدمتين Online، دون تحذيرات أو أخطاء حرجة في آخر فحص.
- رابط الواجهة العام: https://frontend-production-9dd137e1.up.railway.app
- لا يثبت نجاح Railway deployment وحده أن مزود الرؤية أو المحادثة يستجيب.

## 11. قرارات المالك والقيود المتبقية

1. اختيار نمط الوصول للعرض: رابط عام مع rate limiting، أم تسجيل دخول ببيانات مشتركة.
2. اختيار LICENSE؛ لا يُضاف ملف LICENSE حتى يقرر المالك.
3. تأكيد حقوق معالجة واستخدام كتيبات Siemens وGrundfos والتحقق من أي سجل قطعة حقيقي قبل اعتماده.
4. تنفيذ اختبار كاميرا وميكروفون على هاتف فعلي وتسجيل فيديو العرض.
5. مراجعة ملف PDF النهائي واعتماد أي تعديل عليه؛ هذه المهمة لم تعدل ملف PDF الأصلي.
