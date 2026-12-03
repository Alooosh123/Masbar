# إعداد مزوّد Gemini في مِسبار

يدعم Backend الاتصال بـ Gemini عبر واجهة Google المتوافقة مع OpenAI. هذه الواجهة تستخدم مسار Chat Completions ومصادقة Bearer، وهي مختلفة عن طلب GenerateContent الأصلي الذي يستخدم X-Goog-Api-Key وبنية JSON مختلفة.

## إعداد Railway

أضف المتغيرات التالية إلى خدمة backend فقط، ولا تضع المفتاح في React أو أي متغير يبدأ بـ VITE_:

- GEMINI_API_KEY: مفتاح Gemini جديد بعد إلغاء المفتاح الذي سبق نشره في المحادثة.
- GEMINI_BASE_URL: https://generativelanguage.googleapis.com/v1beta/openai
- GEMINI_VISION_MODEL: gemini-3.8-flash
- GEMINI_CHAT_MODEL: gemini-3.8-flash

## اختيار المزوّد

- تحليل الصور فقط: VISION_PROVIDER=gemini، مع إبقاء CHAT_PROVIDER على مزوّده الحالي.
- المحادثة فقط: CHAT_PROVIDER=gemini، مع إبقاء VISION_PROVIDER على مزوّده الحالي.
- التحويل الصوتي على الخادم: مع الإعداد الافتراضي `ASR_PROVIDER=auto` يتفعّل Gemini تلقائيًا عبر `GEMINI_ASR_MODEL=gemini-3.8-flash` عند توفر `GEMINI_API_KEY` (وغياب `OPENAI_API_KEY`)، أو اضبط `ASR_PROVIDER=gemini` صراحةً.
- جميعها: VISION_PROVIDER=gemini و CHAT_PROVIDER=gemini و ASR_PROVIDER=gemini.

يبقى OpenRouter وCohere مدعومين. لا يستبدل هذا التعديل قاعدة المعرفة أو استرجاع RAG؛ يستمر الخادم في جلب المقتطفات من الوثائق، وتمريرها إلى المحادثة وفق تعليمات عدم الثقة وعدم اختراع المصادر. كما تبقى بوابات التأكيد والسلامة والتحقق من المرشحين قائمة كما هي.

## ملاحظات تشغيل

1. المفتاح المرسل في المحادثة يجب إلغاؤه وإنشاء مفتاح جديد في Google AI Studio.
2. لا يُجرى أي طلب باستخدام المفتاح المكشوف.
3. لا يُعتبر وجود المفتاح دليلاً على صلاحيته أو وجود رصيد/حصة؛ يتحقق ذلك باختبار خاص بعد إدخاله في متغيرات Railway.
4. لا تغيّر إعدادات مزوّد الإنتاج قبل إضافة المفتاح الجديد وإجراء اختبار اتصال وصورة ومحادثة.
5. يستخدم المزوّد مسار OpenAI compatibility؛ لا تستخدم معه مسار :generateContent أو ترويسة X-Goog-Api-Key.
