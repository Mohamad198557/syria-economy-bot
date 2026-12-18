# فحص المصادر — 2026-12-19

اختُبر الجلب فعليًا من بيئة العمل في هذا التاريخ. «يعمل» يعني أعاد خلاصة فيها أخبار قابلة للقراءة.

## يعمل ومفعّل

| المصدر | الرابط | ملاحظة الفحص |
|---|---|---|
| سانا | https://sana.sy/feed/ | 150 خبرًا، لكن XML فيه سمة مكررة ووسم HTML قبل الخلاصة؛ البوت يستخرج احتياطيًا بالتعبير النمطي |
| صحيفة الوطن السورية | https://alwatan.sy/feed/ | 30 خبرًا |
| عنب بلدي | https://www.enabbaladi.net/feed/ | 19 خبرًا |
| Syria Direct | https://syriadirect.org/feed/ | 10 أخبار |
| سكاي نيوز عربية — اقتصاد | https://www.skynewsarabia.com/rss/business.xml | 100 خبر |
| الجزيرة نت | https://www.aljazeera.net/aljazeerarss/ | 25 خبرًا |
| روسيا اليوم عربي | https://arabic.rt.com/rss/ | 100 خبر، وانقطع الاتصال مرة أثناء الاختبار فعولج دون إيقاف البوت |
| BBC عربي | https://feeds.bbci.co.uk/arabic/rss.xml | 24 خبرًا |

## لا يعمل أو غير متاح في الفحص (معطّل في sources.json)

| المصدر | ما جُرّب | النتيجة |
|---|---|---|
| CNBC عربية | /rss و/feed و/rss.xml وخريطة الموقع | أعادت صفحة HTML لا خلاصة، وخريطة الموقع بلا مقالات وبتواريخ قديمة؛ لا RSS ظاهر |
| فرانس 24 عربي | https://www.france24.com/ar/rss | رفض 403 من هذه البيئة |
| العربية | https://www.alarabiya.net/rss.xml | 403 |
| اقتصاد الشرق | https://www.asharqbusiness.com/rss | 403 |
| أورينت نت | https://orient-news.net/ar/rss | 403 |
| DW عربي اقتصاد | https://www.dw.com/ar/rss-eco | 404، رابط الكود القديم انتهى |
| رويترز | outboundfeeds RSS | 404، لا RSS عام معروف حاليًا |

قد تعمل بعض الروابط المحجوبة من بيئة أخرى أو بترويسات مختلفة؛ أعد فحصها قبل تفعيلها، ولا تعتمد رابطًا لم يُختبر.
