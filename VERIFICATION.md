# Rust versiyasini tekshirish

## 2026-12-20 — Rust va Python sinovlari

- Windows x64 va Linux x64 (WSL) tizimlarining har birida bir xil 1346 ta Rust testi o‘tdi. Ulardan 1312 tasi yangi, 34 tasi avvalgi sinovlar. To‘liq tekshiruvda hech bir test o‘tkazib yuborilmadi.
- Rust 1.100.1 va PostgreSQL 18 bilan `cargo test --locked --offline -- --include-ignored` bajarildi. `cargo fmt --check` va `cargo clippy --locked --offline --all-targets -- -D warnings` ham ikkala tizimda o‘tdi.
- Python `33a884f` nusxasini qayta tekshirishda Windows’da 1312 ta test o‘tdi. Windows o‘tkazib yuborgan ikki test Linux’da alohida o‘tdi.
- [Batafsil hisobot](TESTS.md) sinovlar ro‘yxati, aniqlangan xatolar, mahalliy tezlik o‘lchovi va tekshirilmagan imkoniyatlarni tavsiflaydi. Serverdagi xizmat o‘zgartirilmadi.

## 2026-12-14: deploydan keyingi regressiya sinovlari

- AlwaysData'da Python `e31c0e5` qayta ishga tushirildi. PostgreSQL
  zaxiradan qaytarilmadi; Rust tuzatishlari serverga yuborilmadi.
- `Dd1GcxHMJyQ` Reel fayli H.264/AAC va 720×1280, lekin Telegram
  eski xabarda 320×320 ko'rsatgan. Xuddi shu ochiq videoni asl o'lchami va
  davomiyligi bilan bir marta alohida Telegram sinoviga yuborganda,
  Telegram 720×1280 va 73 soniyani tasdiqladi. Rust o'lchamni mavjud
  MP4 sarlavha tekshiruvidan oladi; yangi so'rov yoki transkod qo'shilmagan.
- Admin menyusida callback va qiymat saqlanishi avvalgi xabarni yangilaydi.
  Ajratilgan PostgreSQL va Telegram mo'ljallagichida 26 ta test o'tdi.
- `probe-bench` sinovida yangi jarayonda manbani topish: yuborilgan Reel
  8.014 s, ikkinchi ochiq Reel 5.529 s, share havolasi 6.740 s. Bir
  jarayondagi takrorlarda manba keshi 1 ms dan kam, CDN'dan dastlabki
  baytlar javobi alohida o'lchandi. Bu Telegramgacha vaqt emas.
  Alohida Windows sinovida Telegram'ga 11.2 MiB yuklash 19.6 s bo'ldi.
- StorySaver so'rovni rad etdi. InSnoop ochiq BBC News storislarini
  qaytardi, `bookvlog_s` va `itcommunityuzb` uchun faol storis qaytmadi.

## Anonim storis va auditoriya cheklovi — 2026-12-14

InSnoop anonim provayderi orqali faol BBC News storisi aniq ID bilan
tekshirildi. Media HTTP 200 qaytardi. `itcommunityuzb` profili ochiq,
provayder 2026-12-14 dagi sinovda faol storis ro‘yxatini bo‘sh qaytardi.
Bu natija boshqa vaqtda faol storis mavjudligini istisno qilmaydi.

`DgZOY8Wt-LU` postiga Instagram auditoriya cheklovini qaytardi. Mustaqil
servisdagi video manzili 360×640 JPEG muqovaga yo‘naltirdi. Haqiqiy video
topilmagani uchun muqova media sifatida qabul qilinmadi. Avvalgi xabar
cheklovni asossiz ravishda yosh cheklovi deb atagan. Endi xabar Instagram
qaytargan auditoriya cheklovini bildiradi. Bu postning anonim yuklanishi
tasdiqlanmagan.

2026-12-14 dagi qo‘shimcha anonim sinovda `yt-dlp` 2026.12.12 ham shu
auditoriya cheklovini qaytardi. Instagram embed sahifasi video manzilini
bermadi. Instagramfix 360×640 JPEG muqovaga yo‘naltirdi. ig.tools esa
xavfsizlik tekshiruvini talab qildi. Natijada ushbu post uchun tekshirilgan
anonim video manbai topilmadi va botga tasdiqlanmagan fallback qo‘shilmadi.

Kiri’dagi `cargo test --locked` 23 ta testdan muvaffaqiyatli o‘tdi.
PostgreSQL talab qiladigan bitta test ushbu sinovda bajarilmadi.

Windows x64, Rust 1.100.1, PostgreSQL 18 va FFmpeg bilan `cargo test --locked -- --include-ignored` 22 ta testni bajardi. Integratsion test alohida sxema va mahalliy Telegram API modeli bilan ishlaydi. `cargo clippy --locked --all-targets -- -D warnings` ham o‘tdi.

Ochiq Reels sinovida `Da7QuGHMIRa` uchun yt-dlp 2026.06.09 umumiy login yoki limit xatosini qaytardi. 2026.08.19 da 12 ta format topildi. Rust dasturi audio trekli MP4 tanladi va CDN bo‘lak so‘roviga HTTP 206 qaytardi.

Storis va yoshga oid ruxsat sinovlari mahalliy javoblar bilan bajarildi. Instagram hamda StorySaver ochiq storis so‘rovlarini chekladi. Haqiqiy sessiya, Telegram’ga jonli yuborish, Shazam/YouTube orqali to‘liq qo‘shiq yuborish va AlwaysData deploy tekshirilmadi. Docker Compose konfiguratsiyasi tekshirildi, Docker xizmati ishlamagani uchun image yig‘ilmadi.

Quyidagi yozuvlar avvalgi versiya tarixi. Joriy buyruqlar [README](README.md) da.

## Kesh poygasi va DB log xarajatlari auditi — 2026-10-28

- Post/Reel, eski audio va story keshidan olingan `file_id` rad etilganda
  invalidation endi faqat aynan shu ID'ni o‘chiradi. Telegram javobini kutish
  vaqtida boshqa so‘rov tasdiqlab saqlagan yangi ID saqlanib qoladi.
  Tekshiruv va o‘chirish bitta shartli DELETE bilan atomik bajariladi;
  qo‘shimcha DB so‘rovi yoki write retry qo‘shilmadi.
- INFO darajasida tezkor DB so‘rovlarining DEBUG logi uchun SQL normalizatsiyasi,
  regex va SHA-256 hisoblashlari bajarilmaydi. DEBUG, `DATABASE_QUERY_LOG_ALL`,
  sekin so‘rov va xato diagnostikasi hamda argumentlarni yashirish saqlandi.
  Bir jarayondagi 7 juft o‘lchovda 100 000 chaqiruv medianasi 0.2696 s dan
  0.0238 s ga tushdi (11.3 baravar). Bu faqat log tayyorlash CPU xarajati;
  butun bot yoki production latency ko‘rsatkichi emas. Natija:
  `artifacts/audit-20261028/query-logging-benchmark.json`.
- README va admin limit izohlaridagi olib tashlangan RAM rad etishi,
  worker'ni xotira sababli to‘xtatish va 50 ms monitor haqidagi eskirgan
  matnlar joriy kodga moslandi. RAM asosidagi cheklov qayta qo‘shilmadi.
- 8 ta yangi regressiya holati va worker yo‘llaridagi 3 ta qo‘shimcha
  tekshiruv qo‘shildi. Tuzatishdan oldin tanlangan regressiyalar 7 holatda
  yiqildi; tuzatishdan keyingi tanlangan tekshiruv: **13 passed**.
- Yakuniy Windows/Python 3.12.10 suite:
  `.venv\Scripts\python.exe -m pytest -q -rs --durations=15` →
  **1312 passed, 2 skipped, 11 warnings**, 86.72 s.
  `TEST_DATABASE_URL` alohida loopback `mediahub_test` PostgreSQL 18.6 bazasiga
  yo‘naltirildi; har DB testi tasodifiy alohida sxemadan foydalandi.
  Natija: `artifacts/audit-20261028/pytest-windows.txt`.
- Yakuniy WSL Linux/Python 3.13.15 suite: **1299 passed, 15 skipped,
  1 warning**, 39.62 s, exit 0. Natija:
  `artifacts/audit-20261028/pytest-linux-confirmed.txt`.
  Windows'dagi 2 skip Linux flock/process-tree testlari; ular Linux'da o‘tdi.
  Linux'dagi 15 skip Windows lock testi va tizim FFmpeg/ffprobe talab qiluvchi
  14 fixture testi; shu fixture'lar Windows'da o‘tdi.
- Windows warninglari mavjud `aiohttp.multipart.unread_data()` deprecation'i.
  Linux warningi katta webhook body 413 bilan erta rad etilganda HTTPX ASGI
  test transportidagi `ByteStream.__aiter__` cleanup'iga tegishli.
  Tracemalloc bilan alohida qaytarildi: 3 test o‘tdi, ajratilgan iterator
  `httpx/_transports/asgi.py:122` dan keladi. Bu warning oldingi
  `artifacts/bugfix-audit-20261027/linux-pytest.txt` yozuvida ham mavjud.
  U yashirilmadi; production'dagi HTTP so‘rovlar tekshiruvi sifatida talqin qilinmaydi.
- `compileall`, Windows va Linux paketlarining `pip check` tekshiruvi,
  `app.check_runtime`, `bash -n deploy.sh` va `git diff --check` o‘tdi.
  Testlar tugaganda qolgan test sxemalari va boshqa DB ulanishlari 0 edi;
  dalil: `artifacts/audit-20261028/database-cleanup.json`.
- Production bazasi ishlatilmadi. Push/deploy/restart, haqiqiy Instagram,
  YouTube/Shazam yoki Telegram yetkazishi bajarilmadi.

# Umumiy xatolar auditi va tiklash himoyasi — 2026-10-27

- Ishga tushishda exclusive process guard olingach, oldingi jarayonning
  media va shu botga tegishli webhook `processing` ishlari darhol
  `interrupted` holatiga o‘tkaziladi. Holat fayli clean bo‘lsa ham eski
  lease chatning keyingi xabarlarini timeoutgacha to‘sib turmaydi.
  Webhook payload’i tozalanadi, bajarilgan handler qayta ijro qilinmaydi.
- Shutdown tiklangan ish claim qilingandan keyin sodir bo‘lsa,
  `requeue_unstarted` uning interrupted holatini saqlaydi. Keyingi worker
  avval yuborilgan bo‘lishi mumkin bo‘lgan mediani yana yuklamaydi.
- Buzilgan yoki kutilmagan JSON turidagi runtime marker startup’ni
  `AttributeError` bilan to‘xtatmaydi; faqat haqiqiy `clean: true` toza
  chiqish hisoblanadi. Windows’da ham bitta botga ikkinchi jarayonning
  kirishi byte-range lock bilan cheklangan.
- Admin limitini saqlashda baza/tarmoq xatosi kiritish holatini
  yo‘qotmaydi. Admin qiymatni qayta yubora oladi; noaniq natijali write
  avtomatik qayta bajarilmaydi.
- Extractor fallback, thumbnail recovery va resolve cache loglaridan
  foydalanuvchi URL’i, shortcode va tracking parametrlari chiqarildi.
  Texnik bosqich, xato turi, elementlar soni va vaqt diagnostikasi saqlandi.
- PostgreSQL parallel limit testlari bir daqiqa/kun shartini boshqariladigan
  soat bilan tekshiradi. Haqiqiy soat almashishiga bog‘liq beqarorlik
  tuzatildi; daqiqa almashganda kunlik kredit saqlanishi alohida sinaldi.
- 23 ta yangi parametrli regressiya holati qo‘shildi. Yakuniy mahalliy
  `.venv\Scripts\python.exe -m pytest -q -rs`: **1318 passed, 2 skipped,
  14 warnings**, 87.00 s. PostgreSQL 18.6 WSL’da alohida loopback
  `mediahub_test` bazasi va har testning alohida sxemasi bilan ishlatildi;
  production bazasi va credential’lari ishlatilmadi. To‘liq natija:
  `artifacts/bugfix-audit-20261027/pytest.txt`.
- Ikki skip Windows’dagi Linux flock/process-tree testlariga tegishli.
  Haqiqiy alohida jarayonlar bilan exclusion va lock release Windows
  hamda Linux’da qo‘shimcha tekshirildi. 14 warning `aiohttp` multipart
  ichidagi mavjud `unread_data()` deprecation’iga tegishli.
- `compileall`, `pip check`, `app.check_runtime`, `git diff --check`
  o‘tdi. Vaqtinchalik PostgreSQL tekshiruvdan keyin to‘xtatildi.
  Push/deploy/restart va haqiqiy Telegram yuborish bajarilmadi;
  production mavjudligi va telefondagi yetkazish tasdiqlanmaydi.

# Havola arxivini olib tashlash va matnlar paneli — 2026-10-26

- Foydalanuvchini kuzatuvga qo‘shish, havola tarixini yozish va tarixni
  ko‘rish funksiyalari olib tashlandi. Eski callbacklar hech qanday DB
  amalini bajarmaydi. Startup migratsiyasi eski archive/watch jadvallarini
  ulardagi yozuvlar bilan o‘chiradi; yangi bazada ular yaratilmaydi.
- Retry/fallback loglaridagi manba havolasi chiqarilishi olib tashlandi.
  Bajarilgan navbat ishlarining o‘chirilishi va ishlangan webhook payload’i
  tozalanishi saqlangan. Texnik kesh va foydalanuvchi hisoblagichlarining
  haqiqiy chegaralari yangi `PRIVACY.md` va README’da ochiq ko‘rsatilgan.
- Matnlar Umumiy, Video va yuklash, Qo‘shiq, Video audiosi, Majburiy
  obuna bo‘limlariga ajratildi. Eskirgan audio rejimi tahrirlari olib
  tashlandi; qo‘shiq aniqlanmagan/mos to‘liq audio topilmagan xabarlari
  haqiqiy bot handlerlarida sozlanadigan matnlarga ulandi.
- Uzun preview va saqlash tasdig‘i Telegram limitidan oshmaydi; to‘liq
  matn UTF-16 uzunligini hisobga olib bo‘laklanadi. Noto‘g‘ri placeholder
  yoki uzunlikni tahrir oynasini qayta ochmasdan tuzatish mumkin.
- Regressiyalar avval muvaffaqiyatsiz qaytarildi: hardcoded not-found,
  bo‘limlar yo‘qligi, katta/emoji/HTML belgili preview limiti. Yakuniy
  mahalliy suite **1253 passed, 43 skipped, 12 warnings**. Yangi ikkita
  skip alohida loopback PostgreSQL’da bajariladigan migratsiya va matn
  roundtrip sinovlari; ular production sirlarini ishlatmaydi.
- Native PostgreSQL, Linux admin/delivery sinovlari, API deploy, arxiv
  jadvallari yo‘qligi va boshqa saqlangan matnlar saqlanganining dalillari
  `artifacts/privacy-texts-20261026`da alohida qayd etiladi. Telegramga
  haqiqiy test xabari yuborilmaydi.

# Qo‘shiq workerini qisqa muddat qayta ishlatish — 2026-10-26

- Qo‘shiq natijasi/fayl keshidan mustaqil ravishda anonymous YouTube
  client va isolated worker qayta ishlatiladi. 8 soniya idle, 8 buyruq,
  bekor qilish, javob hajmi va xotira himoyasi bilan cheklangan.
- Xotira talabi faqat haqiqatan mavjud idle worker uchun yangi process
  zaxirasini takror qo‘shmaydi. Boshqa audio ishiga joy kerak bo‘lsa idle
  worker yopiladi. Faol worker xotira kuzatuvi va process-group stop ostida.
- Parallel tayyorlash limiti 1 dan katta bo‘lsa eski mustaqil worker yo‘li
  saqlanadi. Natijalar, fayllar yoki autentifikatsiya sessiyasi keshi qo‘shilmadi.
- Range orqali parallel yuklash va YouTube sahifa so‘rovlarini qisqartirish
  variantlari sinovda barqaror foyda bermadi; yakuniy kodga kiritilmadi.
- Serverdagi kichik A/B: oldingi yangi processlar 1.786–3.261 s, qayta
  ishlatilgan workerning keyingi uchta keshsiz yuklashi 1.363–1.691 s.
  Fayllar SHA-256 bo‘yicha teng, worker RSS 44–46 MiB atrofida. Bu ikkita
  public manbadagi kichik namuna, foydalanuvchi latency/p95 kafolati emas.
- Yakuniy mahalliy suite: **1258 passed, 41 skipped, 10 warnings**;
  `compileall`, `pip check`, `git diff --check` o‘tdi. Skiplar uchun native
  Linux va production kabi to‘liq app importli provider/RAM tekshiruvi,
  API deploy va aniq revision health natijalari
  `artifacts/latency-ram-20261026`da alohida saqlanadi. Telegramga test
  xabari yuborilmaydi; haqiqiy telefon yetkazilishi alohida dalil talab qiladi.

# Bo‘sh serverdagi noto‘g‘ri audio xotira rad etilishi — 2026-10-25

- Production `/health` 0 ta faol media/update ishi va bo‘sh navbat bilan
  `python_rss_mb=204.9` ko‘rsatdi. `7104b15` loglarida `full_music:memory`
  bo‘yicha 4 ta rad etish bor. Eski yashirin-cgroup tekshiruvi `204.9 + 56`
  MiB’ni 256 MiB bilan solishtirib, fayl yuklanishidan oldin rad etgan.
- Alohida server diagnostikasi to‘liq webhook importlari va dispatcher bilan,
  trimdan so‘ng 192.1 MiB RSS / 177.9 MiB PSS ko‘rsatdi. Bu production
  jarayonining ichki PSS o‘lchovi sifatida taqdim qilinmaydi.
- Ko‘rinadigan cgroup hisoblagichi ustun. U yashirilsa PSS + SwapPss va
  bounded worker zaxirasi ishlatiladi; PSS o‘qilmasa RSS fallback saqlanadi.
  RSS’dagi umumiy kutubxona sahifalarini yangi worker zaxirasiga takror
  qo‘shish sababli bo‘sh serverni rad etish tuzatildi. Haqiqiy xotira bosimi,
  parallel slot zaxiralari va 256 MiB fallback budjeti himoyasi saqlandi.
- `/health`da `audio_memory` o‘lchash usuli, ishlatilgan xotira, dastur
  budjeti va headroom’ni qaytaradi. Rad etishda xavfsiz sonli diagnostika
  loglanadi; credential yoki media URL chiqarilmaydi.
- Regressiya testi avval eski kodda yiqildi. Yakuniy lokal suite:
  **1137 passed, 39 skipped, 14 warnings**; `pip check`, `compileall`,
  `git diff --check` o‘tdi. Production kabi isitilgan jarayonda jonli
  YouTube → M4A → ikkita Shazam tekshiruvi dalili deploydan so‘ng alohida
  saqlanadi; bu hujjat o‘z-o‘zidan Telegram’ga real audio yetkazilganini bildirmaydi.

# Audio navbati, jonli Settings va qo‘shiq ko‘rinishi — 2026-10-25

- Band umumiy slot endi qabul qilingan so‘rovni darhol rad etmaydi: FIFO
  navbat, foydalanuvchi bo‘yicha bitta rezerv va kutish muddati mavjud.
  Standart: 1 ta bajarilayotgan + 10 ta kutayotgan foydalanuvchi.
- `/admin` → «Rate limit sozlamalari»da qidirish (1–10/min), bevosita
  audio yuklash (1–30/min), parallel foydalanuvchilar (1–4), YouTube
  tayyorlash (1–4), umumiy og‘ir audio ishlari (1–4) va navbat (0–100)
  boshqariladi. Saqlash/reset navbatdagi ishlarni restartsiz uyg‘otadi;
  limitni kamaytirish bajarilayotgan ishlarni bekor qilmaydi.
- Qidirish va bevosita audio tugmalari alohida daqiqalik hisobga ega.
  Find music’dan keyingi avtomatik audio bitta qidirish urinishiga kiradi.
  To‘lgan navbat va takroriy bosish qo‘shimcha urinish sarflamaydi.
- YouTube’ning 12 ta yengil qidirish natijasi nom, ijrochi, kanal va
  mavjud davomiylikka qarab saralanadi; ko‘pi bilan 3 ta nomzod yuklanadi.
  Ikkita mustaqil audio namunasi bitta kichik workerda parallel Shazam
  so‘rovlari bilan tekshiriladi. Aniq recording ID va davomiylik tekshiruvi,
  M4A/AAC remux hamda butun audio dekodlanishi saqlandi.
- Telegram’ga yuklash og‘ir audio/YouTube tayyorlash slotlarini ushlab
  turmaydi. Xotira tekshiruvi boshqa band slotlar uchun ham yangi child
  jarayon zaxirasini hisoblaydi. Standart kichik hosting uchun og‘ir slot 1.
- Qo‘shiq audio sifatida bot avatari bilan yuboriladi. Nomi `Qo‘shiq - Ijrochi`;
  caption: shu nom, qo‘shiq topilgan Instagram URL’i yashirilgan «Manba havolasi», `ㅤ` qatori,
  haqiqiy bot username’i (`@hubm_bot`). Birinchi va cached audio ko‘rinishi
  bir xil. Avatar olinmasa, audio yuborilishi davom etadi.
- Qo‘shiq fayli keshi Instagram havolasiga bog‘lanmaydi: birinchi, cached
  va parallel single-flight yuborishlar har bir so‘rovning o‘z Instagram
  manbasini captionga qo‘yadi. Audio nomi `Qo‘shiq - Ijrochi`, metadata
  ijrochisi bot username’i bo‘lib qoladi; manbada YouTube fallback yo‘q.
- YouTube xatolarining faqat xavfsiz kategoriya/statusi loglanadi;
  umumiy bot tekshiruvi/429 bo‘lsa, qolgan videolar bekorga yuklanmaydi.
- Yakuniy `.venv\Scripts\python.exe -m pytest -q`: **1132 passed,
  39 skipped, 14 warnings**. 38 ta PostgreSQL testi uchun alohida
  `TEST_DATABASE_URL` yo‘q va lokal Docker engine ishga tayyor bo‘lmadi;
  1 ta Linux flock testi Windows’da bajarilmadi. `pip check`, `compileall`,
  `app.check_runtime` va `git diff --check` ham o‘tdi.
- Jonli public YouTube qidiruvi natija qaytardi. Bir odatiy Python
  sinovida 3,321,233 baytli audio yuklandi; izolyatsiyalangan to‘liq yo‘l
  va alohida yangi yt-dlp versiyasi sinovlari tarmoq timeoutiga uchradi.
  Jonli qidirish → tekshirish → Telegram audio yetkazish va tezlik foizi
  tasdiqlanmadi. Vaqtinchalik lokal media fayllar o‘chirildi.
- AlwaysData API orqali site va serverdagi `9c7b14e32d33` revisioni o‘qildi.
  SSH autentifikatsiyasi ishlamadi; vaqtinchalik read-only diagnostika
  vazifalari olib tashlandi. Production process RSS/loglarining to‘liq
  dalili olinmadi; `/health` urinishida timeout kuzatildi. Production DB
  o‘zgartirilmadi; haqiqiy Telegram audio yuborish bajarilmadi. Bu dalillar
  deploydan oldingi tekshiruvga tegishli; joylashtirishdan so‘ng aniq
  revision bilan HTTPS health, webhook va server loglari alohida tekshiriladi.

# /audio rejimi — 2026-10-21

- Menyuga `/audio` qo‘shildi. Shaxsiy chatda yoqilgach, keyingi havolalar
  MP3 sifatida yuboriladi; manba havolasi va admin sozlagan caption saqlanadi.
  Rasmlar va ovozsiz videolar audio o‘rniga yuborilmaydi. Oddiy video keshi
  audio so‘rovlarini chetlab o‘tmaydi.
- Rejim, buyruq xabari va Stop tugmali xabar ID’lari Postgres’da saqlanadi.
  Stop faqat o‘zining joriy sessiyasini o‘chiradi va ikkala xabarni o‘chiradi.
  Keyingi linklar odatiy media bo‘ladi; navbatga qabul qilingan ish esa
  topshirilgan paytdagi rejimni saqlaydi.
- Audio ishlari manbani cheklangan hajmda vaqtincha diskka yozadi,
  FFmpeg orqali MP3 tayyorlaydi va ish yakunida fayllarni tozalaydi.
  `imageio-ffmpeg==0.6.0` standart wheel’i FFmpeg’ni o‘zi bilan olib keladi;
  mavjud tizim FFmpeg’i yoki `FFMPEG_BINARY` ham ishlaydi. Oddiy media
  oqim orqali yuborilishda davom etadi.
- `.venv\Scripts\python.exe -m pytest -q`: **658 passed, 24 skipped**.
  Haqiqiy lokal FFmpeg/ffprobe bilan yaratilgan video → MP3 sinovida
  faqat bitta audio yo‘lagi va nol video yo‘lagi tasdiqlandi. Lokal HTTP
  manba → audio ajratish → soxta Telegram yuklash oqimida ham haqiqiy MP3
  baytlari, caption va fayllar tozalanishi tekshirildi.
- PGlite’da yangi jadval va eski jobs jadvali migratsiyasi, sessiya
  yaratish/almashtirish/Stop, audio navbati va rollback bo‘yicha **9 ta**
  haqiqiy SQL tekshiruvi o‘tdi. Bu bitta sessiyali lokal baza;
  ko‘p sessiyali PostgreSQL integratsiya testlari alohida baza berilmagani
  sabab bajarilmadi. `compileall`, `pip check`, `git diff HEAD --check` o‘tdi.
- Lokal MP3 sinovlari mavjud tizim FFmpeg’i bilan bajarildi. Yangi paket
  wheel’ini lokalga yuklash tarmoq/DNS uzilishlari sabab tugamadi; paketning
  ichki FFmpeg nusxasi bu kompyuterda sinovdan o‘tkazilmadi. Deploy vaqtida
  yangilangan `requirements.txt` o‘rnatilishi kerak.
- Bu o‘zgarishlar uchun push, server deploy yoki jonli Telegram/Instagram
  audio yuborish bajarilmadi.

# Instagram videolaridagi ovoz tekshiruvi — 2026-10-20

- Berilgan `DYLJswpTdaz` va `Dbog9GhMYRA` Reellarining yangi manba
  fayllari haqiqiy Instagram CDN’dan yuklab tekshirildi. Ikkalasida H.264
  video va HE-AAC audio bor; FFmpeg dekodlashda mos ravishda o‘rtacha
  `-17.1 dB` va `-15.3 dB` ovoz qayd etdi. Bu mahalliy tekshiruvda
  foydalanuvchidagi ovozsiz nusxa qayta hosil bo‘lmadi; HE-AAC muammoning
  tasdiqlangan sababi deb olinmadi.
- `acodec` noma’lum bo‘lgan yuqori sifatli format endi tasdiqlangan
  ovozli formatdan ustun turmaydi. MP4 audio yo‘lagi haqiqiy `moov/trak/mdia/hdlr`
  tuzilmasidan, cheklangan HTTP Range so‘rovlari orqali tekshiriladi.
  Metadata chegarasi 512 KiB / 8 so‘rov; qisqa tarmoq timeoutlari va
  monotonic vaqt budjeti mavjud. FFmpeg, ffprobe va disk fayllari botning
  ishlash jarayoniga qo‘shilmadi.
- Ovoz yo‘lagi yo‘q bo‘lsa, boshqa tayyor format, keyin public postning
  yangi cookiesiz IPv4 nusxasi tekshiriladi. Tiklab bo‘lmasa, ovozsiz
  format yuborilmaydi. `acodec=none` belgisi originalning ataylab
  ovozsizligini isbotlamaydi; avvalgi istisno olib tashlandi.
  Audio tekshiruvi noaniq bo‘lsa, oldingi stream yo‘li saqlanadi.
- Telegram video keshi faqat audio yo‘lagi tekshirilgan fayl uchun yoziladi.
  Kesh kaliti versiyalandi: eski tekshirilmagan `file_id` nusxalari
  yangi tekshiruvni chetlab o‘tmaydi. Bazaga migratsiya kerak emas.
- Yangi probe ikkala haqiqiy CDN fayli uchun `has_audio=True` qaytardi.
  Ulangan bazadagi eski kesh kalitlarida bu ikki video topilmadi;
  foydalanuvchiga yetib borgan ovozsiz Telegram fayli solishtirilmadi.
- `.venv\Scripts\python.exe -m pytest -q`: **627 passed, 24 skipped**.
  `compileall`, `pip check`, `app.check_runtime`, `git diff --check` o‘tdi.
  PostgreSQL integratsiya testlari uchun alohida test bazasi berilmagan.
- Bu lokal kod va jonli Instagram manbasi tekshiruvi. Serverga deploy,
  Telegram orqali video yuborish va foydalanuvchining iPhone/kompyuterida
  yakuniy ijro tekshiruvi bajarilmadi.

## AlwaysData serverida qayta tekshiruv — 2026-10-20

- Foydalanuvchi deploy qilgan `a44ccc9a3e2d78ca88132852ad6d21508bd23883`
  revision Service 28018 logidan tasdiqlandi. `e497fc44-b8d9-4ddc-9040-cba1d5544187`
  ishida `has_audio=False`dan keyin 465947 baytli fayl yuborilgan va ish
  muvaffaqiyatli deb yakunlangan. Sabab: `acodec=none` uchun noto‘g‘ri istisno.
- SSH web-terminal ochilmadi. Mavjud admin sessiyasi orqali Job 35539’da
  bir martalik marker bilan cheklangan diagnostika bajarildi. Bot jarayoni,
  uning kodi, cookie fayli va production baza o‘zgartirilmadi. Diagnostika
  faqat maxfiy bo‘lmagan format belgilari va tekshiruv natijalarini yozadi.
- 19:43 +0200 server sinovida `Dbog9GhMYRA`ning tanlangan 1080×1920 VP9
  DASH faylida audio yo‘q edi. Shu authenticated javobning o‘zidagi
  `890455660802978v-0` progressive 720×1280 MP4 faylida audio borligi
  haqiqiy MP4 yo‘laklaridan tasdiqlandi, garchi metadata `acodec=none` bo‘lsa ham.
  IPv4 bilan authenticated tekshiruv ham shu natijani berdi; anonymous
  IPv4 javobidagi tekshirilgan video formatlarda audio topilmadi.
- Tiklashdagi ikki urinish chegarasi yuqori o‘lchamli DASH formatlariga
  sarflanib, ovozli progressive faylga yetib bormagan. Endi bir xil audio
  darajasida progressive format DASH’dan oldin tekshiriladi; urinishlar
  soni oshirilmagan. Boshqa formatga o‘tganda eski `format_id` meros olinmaydi.
- Regressiya testi aynan serverdagi yuqori sifatli VP9 DASH variantlari
  va noto‘g‘ri `none` belgisidagi ovozli progressive nusxa holatini qamraydi.
- 19:50 +0200 server sinovida yakuniy to‘rtta metod alohida diagnostika
  jarayonida bajarildi: **ikkala Reelda ham `has_audio=True`**, ovozsiz
  tanlov almashtirildi, yangi Instagram extraction urinishlari **0** bo‘ldi.
  Serverda FFmpeg mavjud emas va bu tuzatish uni talab qilmaydi.
  Diagnostika job’i yakunda pauzaga qo‘yildi; qayta so‘rovlar marker bilan
  ham to‘silgan. Dalil: `artifacts/audio-diagnostics/server-audio-verification.txt`
  va shu katalogdagi PNG. Bu bosqich hali ishlayotgan bot deploy’i yoki
  Telegram/iPhone ijrosining yakuniy tekshiruvi emas.
- Yakuniy lokal suite: **633 passed, 24 skipped**, 12 ta mavjud aiohttp
  deprecation ogohlantirishi. PostgreSQL testlari alohida `TEST_DATABASE_URL`
  yo‘qligi sabab o‘tkazib yuborilgan; deploy workflow ularni PostgreSQL 16’da
  bajaradi. `compileall`, `pip check`, `app.check_runtime`, `git diff --check`
  ham o‘tdi.

# Concurrency, DB va cache optimizatsiyasi — 2026-09-01

- Standart media workerlar `1 → 2`, webhook update workerlar `2 → 4` qilindi.
  Pool barcha parallel manbalarni hisoblab avtomatik o‘lchanadi; mahalliy
  konfiguratsiyada `min=2, max=20`.
- Minute/daily limitlar bitta atomik DB chaqiruviga birlashtirildi;
  `mediahub_jobs` aktiv slotlar uchun canonical jadval bo‘ldi. User upsert
  faqat ma'lumot o‘zgarganda yozadi, queue count uchun to‘liq qatorlar
  Python’ga olib chiqilmaydi.
- Force-sub a'zolik natijasi qisqa TTL bilan, Instagram resolve natijasi
  single-flight bilan, muvaffaqiyatli bitta media esa Telegram `file_id`
  bilan keshlanadi. Noto‘g‘ri `file_id` avtomatik o‘chirilib oddiy
  resolve/upload yo‘liga qaytadi.
- Pool kutishi/saturation, worker saturation, resolve bosqichlari va cache
  hitlar loglanadi. Sekin/xatoli DB querylar doim ko‘rinadi; barcha querylarni
  INFO’da o‘lchash faqat vaqtinchalik `DATABASE_QUERY_LOG_ALL=true` bilan
  yoqiladi, aks holda idle polling log diskini to‘ldirmaydi.
- `.venv\\Scripts\\python.exe -m pytest -q`: **444 passed, 23 skipped**.
  `compileall`, `pip check`, `app.check_runtime` va `git diff --check` o‘tdi.
- Supabase hostname `eu-west-3` (Paris) poolerini ko‘rsatadi; AlwaysData ham
  Paris infratuzilmasida. Shu joylashuv bo‘yicha katta mintaqalararo RTT
  ehtimoli tasdiqlanmadi.
- GitHub Actions `2020189` uchun test va deploy’ni muvaffaqiyatli tugatgan,
  lekin 2026-09-01 yakuniy tekshiruvda jonli `/health` va `/live` ikkalasi
  ham Apache `503` qaytardi. AlwaysData umumiy statusi sog‘lom; Service
  logisiz aniq sababni aytib bo‘lmaydi. Server restart qilinmadi va yangi
  mahalliy tuzatishlar avtomatik deploy qilinmadi.

## Avvalgi tekshiruvlar

# Webhook JSON tuzatishi — 2026-08-31

- Production logidagi `PydanticSerializationError` mahalliy aiogram 3.31.0 /
  Pydantic 2.13.5 bilan qayta hosil qilindi: `link_preview_options`ning
  kelmagan maydonlariga qo‘shilgan `Default` obyektlari JSON bo‘la olmaydi.
- Inbox endi `exclude_unset=True, by_alias=True` bilan faqat kirgan
  maydonlarni saqlaydi. Aniq berilgan `false`/`null`, Telegram `from` aliasi,
  noma’lum yangi JSON maydonlari va botga qayta bog‘lash saqlanadi.
- Preview’li message/reply/callback/edited_message uchun 12 ta roundtrip
  testi va HTTP → haqiqiy inbox → DB mock yo‘li uchun regressiya testi qo‘shildi.
- `python -m pytest -q`: **309 passed**. `compileall` va `git diff --check` o‘tdi.
- Jonli `check_webhook` faqat GET/health tekshiruvlarini bajardi: HTTPS,
  embedded workerlar va ro‘yxatdan o‘tgan URL mos. Tekshiruv paytida 1 ta
  Telegram update kutayotgan edi, oldingi delivery error qaydi mavjud.
- Serverga kod joylashtirilmadi, webhook o‘zgartirilmadi, xabar yuborilmadi.
  Yangi dependency, FFmpeg, secret almashtirish yoki DB migratsiyasi kerak emas.

## Avvalgi tekshiruvlar

# Webhook migratsiyasi tekshiruvi — 2026-08-31

- `python -m pytest -q`: **296 passed**. Mahalliy `.env` testlarga kiritilmagan;
  jonli botga xabar yuborish va webhook ro‘yxatini o‘zgartirish bajarilmagan.
- Webhook kaliti, buzilgan/katta JSON, baza/navbat xatosida 503,
  commit tugamasidan 200 bermaslik va takroriy update’lar test qilindi.
- Boshlangan update bekor qilinganda uzilish holatini saqlash, handlerni
  avtomatik qayta ishlatmaslik va bir chat uchun umumiy tartib kaliti tekshirildi.
- Bitta media worker + ikkita update handler + maintenance vazifalari
  bir processda ishga tushishi; shutdown’da hammasi tugagach bot/baza
  yopilishi, webhook o‘chirilmasligi test qilindi. SIGHUP SIGTERM’ga
  yo‘naltiriladi, AlwaysData restarti uvicorn graceful shutdown’idan o‘tadi.
- Startup/migratsiya xatosida pool/session yopilishi tekshirildi.
- Eski polling va alohida worker buyruqlari endi ishga tushmaydi.
- Deploy helper faqat ko‘rsatilgan, yoqilgan webhook Service’ni restart
  qilishga ruxsat beradi. Eski build yoki noto‘g‘ri webhook URL health
  tekshiruvini yiqitadi. Bular HTTP mocklari bilan tekshirildi.
- PostgreSQL parseri 13 ta schema/query matnini tekshirdi. Jonli bazada
  yangi jadval yaratilmagan; migratsiya birinchi server startup’da bajariladi.
  Bu parser tekshiruvi jonli PostgreSQL integratsiya testi o‘rnini bosmaydi.
- `pip check`, `compileall`, `git diff --check`, `bash -n deploy.sh` o‘tdi;
  README’dagi 2 va deploy yo‘riqnomasidagi 5 Bash blokining sintaksisi tekshirildi.
- Mahalliy `python -m app.check_runtime`: webhook + stream konfiguratsiyasi OK.
  Serverdagi Service/Site konfiguratsiyasi, TLS va resurs sarfi tekshirilmagan.
- Media oqimi, admin story, status o‘chishi va media navbati avvalgi
  testlardan ham o‘tdi. aiohttp multipart parserining deprecation
  ogohlantirishlari bor, test xatosi yo‘q.
- Serverga deploy, yangi API token yaratish, jonli `setWebhook`, jonli
  Telegram yuborish, monitoring yaratish va telefonda ijro sinovi bajarilmadi.

## Avvalgi tekshiruvlar (tarixiy)

Quyidagi eski rejim va test sonlari migratsiyadan oldingi holatni aks ettiradi.

# Stream rejimi tekshiruvi — 2026-08-31

- `python -m pytest -q`: **257 passed**. Jonli Telegram/Instagram so‘rovlari
  va bazaga yozishlar bajarilmadi; testlarda mahalliy `.env` o‘qilmaydi.
- Ikki loopback HTTP endpoint bilan haqiqiy aiogram multipart sinovi o‘tdi:
  2 MiB media to‘liq kelmasidan uzatish boshlandi; yuborilgan baytlarning
  SHA-256’i manba bilan bir xil. Diskka media yozilmadi. Bu telefon ijrosi
  yoki AlwaysData tezligi/RAM o‘lchovi emas.
- Bo‘laklar 64 KiB’dan oshmasligi, iste’molchi kutganda manba oxirigacha
  oldindan o‘qilmasligi, bekor qilishda ulanish yopilishi tekshirildi.
- HTML/JSON, bo‘sh, qisman, noto‘liq, siqilgan va limitdan katta HTTP
  javoblar rad etiladi. Manifest o‘rniga mavjud to‘liq media tanlanadi.
  Video kadrlarini/kodekni tekshirish va konvertatsiya runtime’dan olib tashlangan.
- Video, foto va hujjat xatosidan keyin disk fallback yoki konvertatsiya
  yo‘q. Noma’lum natijali Telegram xatosi avtomatik qayta yuborilmaydi;
  aniq flood-limit rad javobiga qayta urinish umumiy deadline bilan cheklangan.
- Admin story ruxsatlari, status o‘chishi, durable navbat, heartbeat va
  restart tiklanishi mavjud regressiya testlarida saqlangan.
- `check_runtime` va eski `check_video_tools`ning standart chaqiruvi
  **OK**: stream, workers=1, recovery=120; FFmpeg talab qilinmaydi.
  Token/baza mavjudligi tekshirildi, ularning amal qilishi tarmoqda tekshirilmadi.
- `pip check`, `compileall`, `git diff --check` va `bash -n deploy.sh` o‘tdi.
- Multipart sinovida o‘rnatilgan aiohttp kutubxonasidan 14 ta
  `unread_data()` deprecation ogohlantirishi chiqdi; testlar muvaffaqiyatli.
- Serverga deploy, jonli Telegram yuborish va telefonda ijro tekshiruvi
  bajarilmadi. Manbaning mobil moslik muammosi stream rejimida tuzatilmaydi.

## Avvalgi konvertatsiya rejimi tekshiruvlari (tarixiy)

Quyidagi eski FFmpeg natijalari yangi botning ishlash yo‘li emas.
`app.video` faqat offline utilita sifatida qolgan; bot uni import qilmaydi.

# Tekshiruv — 2026-08-31

- `python -m pytest -q`: **222 passed**. Testlar mahalliy `.env` va haqiqiy
  cookie/tokenlarni o‘qimaydi.
- `python -m pip check`: bog‘liqlik xatolari yo‘q.
- `python -m compileall -q app`, `git diff --check`, `bash -n deploy.sh`: o‘tdi.
- Telegram `getMe` ishladi. Webhook sozlanmagan; polling ishga tushirilmadi,
  ishlab turgan botga xalaqit berilmadi va Telegram’ga test xabari yuborilmadi.
- Postgres `SELECT 1` va navbat jadvali mavjudligi tekshirildi; baza
  ma’lumotlari o‘zgartirilmadi.
- Mahalliy cookie yo‘li tuzatildi. Faylda muddati tugamagan `sessionid` bor;
  cookie qiymatlari natijaga chiqarilmadi, fayl o‘zgartirilmadi.
- Haqiqiy [Instagram test Reel](https://www.instagram.com/reel/Chunk8-jurw/)
  yuklab olindi va MP4 fayli to‘liq dekodlandi: H.264, 5 soniya, 1.86 MB.
  Vaqtinchalik fayllar tekshiruvdan keyin o‘chirildi.
- Generatsiya qilingan H.264/AAC va VP9/Opus videolar tekshirildi: natija
  H.264/AAC MP4, ovoz va davomiylik saqlangan, `moov` video ma’lumotidan
  oldinda (`faststart`). Bo‘sh, buzilgan, noto‘liq, HTML va limitdan katta
  fayllar yuborilmaydi.
- Story rasm/video, aniq ID bo‘yicha tanlash, barcha faol storylar, admin
  ruxsati, navbatdagi ruxsatni qayta tekshirish, cookie xatolari va ikkala
  extractor mahalliy testlarda tekshirildi.
- `python -m app.check_video_tools`: mahalliy Windows muhitida **OK**.
  Haqiqiy FFmpeg/ffprobe, vaqtinchalik katalog, H.264 Baseline/AAC-LC
  konvertatsiya va to‘liq dekodlash tekshirildi. Bu server holatini tasdiqlamaydi.
- Holat xabari faqat barcha fayllar yuborilgach o‘chishi, kechikkan progress
  yangilanishlari bekor qilinishi, qisman yuklash/xato xabarlari saqlanishi
  va Telegram o‘chirishni rad etsa yuborilgan media muvaffaqiyatli hisoblanishi
  API mocklari bilan tekshirildi. Jonli Telegram xabarlari o‘chirilmadi.
- Yo‘q/bajarilmaydigan/noto‘g‘ri arxitekturadagi dastur va noto‘g‘ri `TEMP_DIR`
  holatlari test qilindi. Diagnostika maxfiy xato tafsilotlarini chiqarmaydi.
- AlwaysData va FFmpeg/BtbN rasmiy manbalari ko‘rildi. Deploy yo‘riqnomasidagi
  barcha 8 Bash blokining sintaksisi tekshirildi. Linux o‘rnatish buyruqlari
  serverda bajarilmadi; ular foydalanuvchi o‘rnatishi uchun tayyorlandi.

## Cheklovlar

Jonli `instagram` akkaunti story sinovida Instagram web extractor uchun
login talabi, Instaloader uchun `429` cheklovi qaytdi. Shuning uchun story
Instagram’dan Telegram’gacha jonli tasdiqlanmadi. Amaldagi story havolasi va
Instagram qabul qiladigan cookie sessiyasi bilan yana tekshirish kerak;
cookie faylidagi kelajakdagi muddat sessiya bekor qilinmaganini kafolatlamaydi.

Serverga deploy yoki ishlab turgan botni restart qilish bajarilmadi.
Serverda FFmpeg/ffprobe va serverga mos cookie yo‘li kerak.

## Telefonda qotadigan Reel — Da7QuGHMIRa (avvalgi 720p/CRF 22 sozlamasi)

Foydalanuvchi bergan [Reel](https://www.instagram.com/reel/Da7QuGHMIRa/)
aynan yuklab tekshirildi. Instagram bu tekshiruvda H.264 High Level 3.1,
B-kadrli 720×1280/30 fps video va HE-AAC ovoz berdi. Avvalgi kod faqat
`h264` va `yuv420p` ni tekshirgan, natijada ushbu profil va HE-AAC ovoz
o‘zgarmasdan qolgan. Endi telefonlar uchun konservativ profil ishlatiladi.

Tayyor mahalliy fayl: `artifacts/Da7QuGHMIRa-mobile.mp4`.

| Xususiyat | Yangi natija |
| --- | --- |
| Video | H.264 Constrained Baseline, Level 3.1 |
| B-kadrlar | 0 |
| O‘lcham va tezlik | 720×1280, 30 fps |
| Kadrlar | 1318 |
| Ovoz | AAC-LC, 48 kHz, stereo |
| Davomiylik | 43.954 soniya |
| Hajm | 14.23 MiB |
| MP4 boshlanishi | `moov` bloki `mdat` dan oldin |
| PTS/DTS | Ikkalasi ham izchil o‘sadi; eng katta kadr oralig‘i 33.334 ms |
| Harakat tekshiruvi | Har soniyadan olingan 44 kadrning hash qiymatlari turlicha |

H.264 High yoki HE-AAC mavjudligi o‘z-o‘zidan telefon nosozligining qat’iy
isboti emas; zamonaviy telefonlar ko‘pincha ularni qo‘llaydi. Telegram oldin
yuborgan fayl boshqa Instagram variantidan olingan bo‘lishi ham mumkin.
Tayyor video to‘liq dasturiy dekodlandi, ammo foydalanuvchining aniq
telefonida hali sinov o‘tkazilmadi. Yakuniy tasdiq — tayyor faylni o‘sha
telefonda ochish. Diagnostika media fayllari `artifacts/` ichida, Git’dan
chiqarilgan.

## Sifatni saqlash — 1080p/CRF 18 yangilanishi

- Standart sozlama: `VIDEO_MAX_RESOLUTION=1080`, `VIDEO_CRF=18`,
  `VIDEO_PRESET=fast`. Manba kattalashtirilmaydi, ko‘pi bilan 30 fps.
- Full HD qayta kodlanishi 1080p’ni saqlashi, `VIDEO_MAX_RESOLUTION=720`
  bilan avvalgi chegaraga qaytishi haqiqiy FFmpeg testidan o‘tdi.
  H.264 Constrained Baseline, B-kadrsiz, Level 3.1 yoki 4.0 ishlatiladi.
- Mobil talablarga mos Full HD video qayta siqilmasligi video oqimining
  SHA256 qiymatini solishtirib tasdiqlandi.
- 1 MiB hajm chegarasidagi sinov videosi ovozi va to‘liq davomiyligi bilan
  sig‘di. Bitrate uchun audio, konteyner va boshlang‘ich bufer zaxirasi bor;
  oxirgi hajm va to‘liq dekodlash tekshiruvi ham saqlangan.
- Foydalanuvchining avval yuklangan 43.95 soniyalik Reel’i yangi sozlamada
  qayta tayyorlandi. Mahalliy tayyorlash va tekshirish 22.62 soniya oldi;
  serverdagi tezlik boshqacha bo‘lishi mumkin.

| Ko‘rsatkich | Avvalgi sozlama | Yangi sozlama |
| --- | --- | --- |
| Asl manbaga nisbatan SSIM (1 ga yaqinroq — o‘xshashroq) | 0.987921 | 0.992556 |
| Fayl hajmi | 14.23 MiB | 24.39 MiB |
| O‘lcham / tezlik | 720×1280 / 30 fps | 720×1280 / 30 fps |
| Video profil / ovoz | Baseline 3.1 / AAC-LC | Baseline 3.1 / AAC-LC |

Yangi fayl: `artifacts/Da7QuGHMIRa-quality.mp4`. Manbaning o‘zi 720p;
1080p ga sun’iy kattalashtirilmadi. SSIM asl manbadan kamroq yo‘qotish
borligini ko‘rsatadi, manbada bo‘lmagan tafsilotlar tiklanganini bildirmaydi.
Taqqoslash skripti va natija: `artifacts/quality-check/verify_quality.py`,
`artifacts/quality-check/report.json`. Telefonning o‘zida tekshirilmagan.

## SIGKILL va yo‘qolgan yuklashlar

Foydalanuvchi server logida Python standalone jarayoni `SIGKILL` bilan
to‘xtab, qayta ishga tushgani ko‘rindi. RAM limiti ehtimoliy sabab; hisobning
RAM grafigi/OOM dalili bo‘lmagani uchun aynan RAM deb qat’iy tasdiqlanmagan.

- Bazaga read-only tranzaksiyada qaraldi: o‘sha paytda navbat bo‘sh,
  navbat yozuvisiz faol ish slotlari soni **2** edi. Baza o‘zgartirilmadi.
  Eski in-memory fast path chat/status ID’larini navbatga yozmagan.
- Yangi kodda barcha ishlar avval navbatga yoziladi. Uyg‘otish signali
  qo‘shimcha worker ochmasdan mavjud workerlarni ishga tushiradi.
- 120 soniya heartbeat bo‘lmagan ishlar `interrupted` holatiga o‘tadi;
  tekshiruv 30 soniyada bir ishlaydi. Worker uzilish ogohlantirishini yozadi,
  fayllarni avtomatik qayta yubormaydi. Eski navbatsiz slotlar tozalanadi.
- Graceful shutdown tugallanmagan ishni muvaffaqiyatli deb o‘chirmaydi.
  Polling to‘xtaganda workerlar tozalanishi kutiladi, shundan keyin baza yopiladi.
- Queue’ning 5 ta SQL so‘rovi haqiqiy Postgres’da `prepare` orqali sintaksis
  va parametr turlari uchun tekshirildi; UPDATE/DELETE bajarilmadi.
- Tiklanish, original status ID, takroran yubormaslik, shutdown,
  worker uyg‘otilishi va FFmpeg signal xatosi regressiya testlaridan o‘tdi.
- Bir xil 3 soniyalik 1920×1080/30 fps manbada Windows FFmpeg subprocess
  peak working set o‘lchandi: **306.9 → 105.7 MiB**. Tayyorlash vaqti
  2.70 → 4.45 soniya, hajm 3,791,354 → 5,193,522 bayt bo‘ldi. Bu FFmpeg
  sarfi; Python/akkauntning jami RAM sarfi yoki Linux uchun kafolat emas.
  Sifat sozlamalari 1080p/CRF 18 bo‘lib qoldi; lookahead o‘chirildi,
  decoder/encoder/filter oqimlari chegaralandi.
- Skript/natija: `artifacts/memory-check/verify_memory.py`,
  `artifacts/memory-check/report.json`; tarmoq ishlatilmadi.
- Mahalliy `.env`da workers=1, video_threads=1, low_memory=true,
  recovery=120 qiymatlari o‘rnatildi. Server `.env` fayli o‘zgartirilmadi;
  serverga deploy/restart yoki Telegram xabarlarini o‘zgartirish bajarilmadi.

Yangi kod oldingi fast-path ishining allaqachon yo‘qolgan status ID’sini
tiklay olmaydi. Serverga kod/sozlamalar yangilangach, o‘sha havolani qayta
yuborish kerak. RAM limiti yetishmasa, pastroq o‘lcham yoki kattaroq RAM
kerak bo‘lishi mumkin. Low-memory rejimida oldingi SSIM taqqoslash sonlari
aynan takrorlanishi kafolatlanmaydi; ular o‘sha paytdagi eski rejim o‘lchovidir.

## Webhook va `/start` kechikishi — 2026-08-31

- Jonli `/live` va `/health` HTTP 200 berdi; webhook/stream/embedded holati
  tasdiqlandi, Telegram pending update soni 0 edi. Build revision `dev`
  bo‘lgani uchun serverdagi aniq commit aniqlanmadi. Telegram’da avvalgi
  delivery error qaydi bor; uning hozir faol ekanligi tasdiqlanmadi.
- Iliq HTTP ulanishida uch o‘lchov: `/live` 147/166/169 ms, `/health`
  553/1098/623 ms. Median farq 457 ms. Bu health yo‘lining qo‘shimcha
  kutishiga dalil, lekin tarmoq tebranishi bor va bu Service → baza uchun
  alohida o‘lchov emas.
- Lokal `.env` pooler hududi `ap-south-1`; workstation’dan uchta `SELECT 1`
  409/338/340 ms oldi. Server `.env` qiymatlari o‘qilmadi. Bu sonlar
  AlwaysData’dan bazaga kechikish sifatida talqin qilinmasligi kerak.
- Yangi `/health`dagi `database_ms` aynan Service’da pool olish, `SELECT 1`
  va ulanishni pool’ga qaytarish vaqtini o‘lchaydi. `app.check_webhook`
  buni HTTPS va checker → Telegram vaqtlaridan alohida chiqaradi.
- Inbox admission 6 → 4, bo‘sh inbox claim 4 → 1, media claim 4 → 1,
  muvaffaqiyatli daily counter 3 → 1 SQL/transaction amaliga kamaydi.
  Bunda `BEGIN`/`COMMIT` sanalgan, pool va protokol xarajatlari kirmagan;
  bu serverdagi end-to-end tezlashish koeffitsiyenti emas.
- `python -m pytest -q`: **317 passed**, aiohttp’ning mavjud 14 ta
  `unread_data()` deprecation ogohlantirishi. Yangi testlar bo‘sh inbox
  lock olmasligi, probe’dan keyin boshqa worker olgan ish qayta
  berilmasligi, bir amalli claim va interruption holatini tekshiradi.
- Production kodidan olingan SQL’lar PGlite xotira bazasida bajarildi:
  **30 assertion** — dedup, to‘la navbatdagi duplicate, chat tartibi,
  boshqa chat/bot, interrupted holati va kunlik limitda ortiqcha count
  yozilmasligi. Skript: `artifacts/sql-performance/verify.mjs`.
  PGlite bir ulanishli; ko‘p DB sessiyali race/load testi bajarilmadi.
- 5 ta yangi SQL so‘rovi mavjud Supabase sxemasiga qarshi read-only
  transaction ichida `prepare` qilindi: sintaksis va parametr turlari
  qabul qilindi. INSERT/UPDATE/DELETE so‘rovlari u yerda bajarilmadi.
- Ushbu tekshiruvda bot xabarlari yuborilmadi, webhook o‘zgartirilmadi,
  production ma’lumotlari o‘zgartirilmadi. Kod lokalda; deploy/restart
  bajarilmadi. End-to-end tezlikni yangi kod serverga chiqqach o‘lchash kerak.

## GitHub Actions deploy tuzatishi — 2026-08-31

- GitHub run `33368470550` logida pull va runtime tekshiruvi muvaffaqiyatli;
  `.env.deploy`dagi restart sozlamalari yetishmagani/invalidligi sabab exit 1.
  GitHub’da faqat uchta SSH secret borligi tekshirildi (qiymatlar o‘qilmadi).
- Workflow endi testlardan keyin aynan run commitidagi `deploy.sh`ni oladi.
  Script tanlangan SHA’ga fast-forward qilib o‘zini qayta ochadi; eski script,
  main’dan oldinda ketgan checkout yoki boshqa commit bilan davom etmaydi.
  Dirty checkout o‘chirilmaydi; reset/clean ishlatilmaydi.
- Optional ALWAYSDATA GitHub Secrets qo‘llanadi, bo‘sh env qiymatlari serverdagi
  `.env.deploy`ni to‘sib qo‘ymaydi. Xatoda faqat sozlama nomi yoki API operation
  va HTTP status chiqadi; token va API response body chiqmaydi.
- `grep -q`/pipefail noto‘g‘ri xatosi bartaraf qilindi; revision marker atomik
  yoziladi va marker yozilmasa restart qilinmaydi. Shell/YAML LF bilan saqlanadi.
- **360 test o‘tdi**, jumladan haqiqiy Bash va disposable Git repos bilan
  18 deploy testi. Ular haqiqiy server, API yoki pip ishlatmaydi. Bash syntax
  va `git diff --check` ham o‘tdi. aiohttp deprecation ogohlantirishlari mavjud.
- AlwaysData panelida Service `28018` enabled va uning command’i aynan
  `/home/zubayr/mediahub/.venv/bin/python -m app.webhook` ekanligi tasdiqlandi.
  Token yaratishdan oldin platforma 2FA talab qildi; autentifikatsiya kodlari
  o‘qilmadi yoki saqlanmadi.

## Jonli video logi va keyingi cache o‘zgarishi — 2026-08-31

- Foydalanuvchi token yaratish va GitHub Secrets’ga saqlashga ruxsat berdi.
  `33374613930` run’ining 2-urinishi muvaffaqiyatli bo‘ldi; jonli `/health`
  `154cf47ed5b7afcaeafc1fa38a5d3758d7e2cec5` revision’ini qaytardi.
  Telegram pending updates 0, Service → baza o‘lchovlari 407/421/415 ms.
- Shu revision’dagi oxirgi video 8,162,416 bayt, `partial=False`, completed.
  Saqlash/navbat/handler 5.516 s, media aniqlash 0.738 s, tayyorlash 0.110 s,
  manbadan o‘qish + Telegram upload/tasdiq 0.827 s: jami 7.191 s.
  Bu serverdagi persistence boshlanishidan upload tasdig‘igacha; foydalanuvchi
  Telegram ilovasidagi to‘liq vaqt emas. Yangi jarayon logida xato topilmadi.
- `queue_wait_ms` transaction-start vaqtini ham oladi. Masalan 953 ms
  ko‘rsatilgan job’da enqueue tugashi → worker claim atigi 259 ms bo‘lgan;
  shu sabab bu qiymatlar yuqoridagi bosqichlarga qayta qo‘shilmaydi.
- Cache uchun lokal fake-DB taqqoslashida bir vaqtdagi 10 ta sovuq matn
  o‘qishi 10 → 1 SELECT bo‘ldi; 60 s ichidagi 10 ta o‘zgarmagan foydalanuvchi
  murojaati 10 → 1 yozuv bo‘ldi. Bu so‘rovlar soni, production tezlik nisbati
  emas. Yangi/ismi o‘zgargan foydalanuvchi yozuvi hali ham darhol bajariladi.
- Cache testlari parallel refresh, admin edit/read poygasi, pool ajratilishi,
  cache eviction, TTL, xato/cancel va qayta urinishni tekshiradi. Production
  foydalanuvchi ma’lumotlari testlar uchun o‘zgartirilmaydi.
- AlwaysData panelida Free 1 GB disk/256 MB RAM/0.25 CPU va 30 kunlik limit
  ogohlantirishi ko‘rindi. Grafikda qisqa CPU cho‘qqilari bor, doimiy yuqori
  yuk ko‘rinmadi. Bu aynan video so‘rovidagi kechikish CPU sababli degani emas.
- Navbat va faol joy endi bitta funksiyada saqlanadi: ikki transactiondagi
  8 SQL/transaction amali va ikki pool olish o‘rniga bitta funksiya chaqiruvi.
  Natija noaniq qolsa, saqlangan ish/joy o‘chirilmaydi va avtomatik retry yo‘q.
- Funksiya SECURITY INVOKER; faqat egasiga EXECUTE qoladi. Shu funksiyadagi
  PUBLIC, default API roli va grant zanjirlari olib tashlanadi; boshqa
  funksiya, jadval va default ruxsatlari o‘zgartirilmaydi.
- Yakuniy lokal suite: **413 passed, 19 skipped**, aiohttp’dan 14 ta mavjud
  deprecation ogohlantirishi. PostgreSQL testlari lokal alohida test bazasi
  yo‘qligi sabab o‘tkazib yuborildi; CI endi PostgreSQL 16 bilan ularni ham
  ishga tushiradi va muvaffaqiyatsiz bo‘lsa deploy’ni boshlamaydi.
- Yangi SCHEMA PGlite xotira bazasida **18 SQL/ACL assertion**dan o‘tdi:
  limitlar, ikkinchi INSERT xatosida rollback, default/explicit EXECUTE’ni
  yopish, jadval ruxsati bor boshqa rolni rad etish va idempotency. Bu
  bitta ulanishli tekshiruv; parallel sessiyalar isboti CI testlariga tegishli.

## Umumiy xatolarni tuzatish — 2026-10-12

- Admin paneldagi kanal o‘chirish tugmasi o‘zgaruvchan ro‘yxat tartibi o‘rniga
  kanalning baza ID’sidan foydalanadi. Eski tartib-raqamli tugmalar ro‘yxatni
  yangilaydi. Orqaga qaytish va buyruqlar kutilayotgan matn kiritishni bekor
  qiladi; shaxsiy chatdagi broadcast’ni guruh xabari ishga tushirmaydi.
- Noto‘g‘ri limit, ID, URL va matn shablonlari handler’ni yiqitmaydi.
  Admin panelda ism, kanal nomi, URL va matn ko‘rinishidagi HTML belgilar
  xavfsiz chiqariladi. Kirib bo‘lmaydigan eski callback xabarlari tekshiriladi.
- Majburiy obuna keshi pool va bot bo‘yicha ajratilgan. Parallel refresh va
  admin tahriri poygasida eski ma’lumot qayta keshlanmaydi; restricted holati
  haqiqiy a’zolikni tekshiradi. Yopiq kanal uchun ishlaydigan taklif havolasi
  talab qilinadi; raqamli ID bilan qo‘shilgan ochiq kanal username havolasidan
  foydalanadi. Admin tahrirlagan obuna matni qo‘llanadi.
- Open Graph video muqovasini va bir media’ning boshqa ko‘rinishini qo‘shimcha
  slayd qilib yubormaydi. Instaloader’ning kechikkan metadata xatosi keyingi
  fallback’ga o‘tadi. Mavjud ovozli format tanlanadi va boshqa formatning
  eski hajm/o‘lcham ma’lumoti meros olinmaydi. Extractor loglarida xom
  diagnostika va maxfiy URL/cookie qiymatlari yashiriladi.
- Status matnini bazadan o‘qib bo‘lmasa standart matn ishlatiladi; yuborilgan
  media muvaffaqiyatsiz deb yozilmaydi. Accept-Encoding registrdan qat’i
  nazar almashtiriladi. File-cache SQL’da yangilanadigan satr parallel
  tozalashdan chiqarildi (bu oldini oluvchi tuzatish; satr yo‘qolishi takrorlanmadi).
- Baza yordamchisi context body’ni qayta ishga tushirishga urinmaydi;
  health’dagi xavfsiz o‘qish yangi ulanishda qayta bajariladi. Kunlik limit
  hisoblagichlari cheksiz yig‘ilmaydi: joriy UTC kuni va oldingi ikki kun
  saqlanadi. Noto‘g‘ri polling/listener sozlamalari erta rad etiladi.
- Cache va retention SQL PGlite xotira bazasida bajarib tekshirildi. Bu
  bitta ulanishli tekshiruv; ko‘p sessiyali PostgreSQL natijasi emas.
- Yakuniy `.venv\Scripts\python.exe -m pytest -q`: **552 passed, 24 skipped**,
  16 ta mavjud aiohttp deprecation ogohlantirishi. 24 ta PostgreSQL testi
  `TEST_DATABASE_URL` berilmaganligi sabab o‘tkazib yuborildi; Docker daemon
  ham ishga tushmagan. Boshlang‘ich natija 449 passed, 23 skipped edi.
- `pip check`, `compileall`, `app.check_runtime` va `git diff --check` o‘tdi.
  `check_runtime` faqat mahalliy sozlamalarni tekshiradi, ulanishni isbotlamaydi.
- O‘zgarishlar lokal. Jonli Instagram/Telegram orqali media yuborish,
  production baza o‘zgarishi, push, deploy va server restart bajarilmadi.

## Story cache va bot tekshiruvi — 2026-10-22

- Story metadata va tayyor media natijalari parallel bir xil so‘rovlarda
  bitta extraction/probe orqali olinadi. Standart `STORY_CACHE_TTL_SECONDS=30`,
  chegarasi 0–300 soniya; 0 qayta ishlatishni o‘chiradi. Qisman natija
  resolve cache’ga saqlanmaydi; shutdown umumiy extraction tasklarini yopadi.
- Aniq story ID uchun Telegram `file_id` bazada saqlanadi. Username havolasi
  joriy ro‘yxatni aniqlab, har bir story ID’sini alohida qayta ishlatadi.
  Public/admin sessiyasi, bot tokeni va audio varianti alohida kalitlarga ega.
  Worker ruxsatni cache’dan oldin tekshiradi. Faylning ma’lum haqiqiy muddati
  yoki qisqa cache muddati tugasa nusxa qayta yuborilmaydi; cache hit muddati
  uzaytirilmaydi. Muddati noma’lum story file_id’si bazaga saqlanmaydi.
- Yangi story ID eski profil cache’ida yo‘q bo‘lsa profil bir marta yangilanadi.
  yt-dlp `id`ni shortcode sifatida qaytargani sabab numeric story PK alohida
  saqlanadi. StorySaver videolari ham cheklangan audio probe’dan o‘tadi,
  shuning uchun ovozi tasdiqlangan videolar ham file cache’dan foydalanadi.
- Yaroqsiz file_id faqat tegishli story uchun bekor qilinadi; boshqa yuborilgan
  storylar takror uzatilmaydi. Natijasi noaniq network upload avtomatik qayta
  yuborilmaydi. Cache read/write/invalidation 2 soniya bilan chegaralangan;
  cache bazasi xatosi oddiy oqim orqali yuborishni buzmaydi.
- `expires_at` ustuni va indeksi idempotent migratsiya bilan qo‘shiladi.
  Story yozishdagi qisqa TTL oldingi 24 soatlik post cache’ini tozalamasligi
  tekshirildi. Production bazasiga migratsiya ushbu ish davomida bajarilmadi.
- Yakuniy `.venv\Scripts\python.exe -m pytest -q`: **745 passed, 38 skipped,
  11 warnings**, 71.11 s. Skip qilingan tekshiruvlar orasida mahalliy alohida
  PostgreSQL bazasi talab qilinadigan testlar va platforma/tool talablari bor;
  Docker daemon ishlamayapti. Ogohlantirishlar aiohttp multipart deprecation’i.
  `pip check`, `compileall`, `app.check_runtime`, `git diff --check` o‘tdi.
- Yangi lokal HTTP testida haqiqiy aiogram birinchi storyni multipart oqimida,
  ikkinchisini `file_id` orqali yubordi: metadata 1 marta, media 1 marta
  o‘qildi, ikkala yuborish bajarildi, baytlar solishtirildi. Bu loopback test;
  haqiqiy foydalanuvchiga Telegram xabari yuborilmadi.
- Production kodidan olingan SQL PGlite’da bajarildi: eski sxema migratsiyasi,
  TTL/expiry, public/session ajratilishi, expired row refresh/prune va eski
  postlarni saqlash o‘tdi. Bu bitta DB sessiyasi; haqiqiy PostgreSQL concurrency
  natijasi emas. Skriptlar `artifacts/sql-performance/*story-cache*` ichida.
- Read-only jonli `/health`, Telegram webhook va HTTPX `getMe` tekshiruvlari
  o‘tdi; pending update 0, oxirgi service → DB tekshiruvi 2 ms. Shu kompyuterdan
  aiogram `getMe` tekshiruvi `TelegramNetworkError` berdi; HTTPX orqali ayni
  bot identifikatori tekshirildi. Lokal HTTP aiogram testi yuqorida alohida.
- Alohida public StorySaver probe’da NASA video storysi olindi: ovozi
  tekshirildi, **302 690 bayt** to‘liq oqimda o‘qildi. Birinchi aniqlash
  3131.94 ms, qayta aniqlash 0.079 ms, media o‘qish 2285 ms. Bu lokal resolve
  cache o‘lchovi; haqiqiy Telegram upload vaqti emas. Sozlamadagi provider
  o‘zgartirilmadi. Natija `artifacts/story-cache-live-result.json` ichida.
- O‘zgarishlar lokal: commit/push/deploy/restart bajarilmadi. Jonli botga
  yangi kod chiqarilmadi va haqiqiy Telegram’ga media yuklash tekshirilmadi.

## Inline rejim — 2026-10-22

- `inline_query` handler va webhook subscription avtomatik qo‘shildi.
  Oddiy `/start`, `/audio`, story, admin panel va yuklash handlerlari saqlangan.
  Inline javoblar personal, Telegram query cache’i 0; obuna va minute/daily
  limitlar har bir yaroqli inline havolasi uchun tekshiriladi.
- Alohida cookiesiz downloader faqat public media aniqlaydi. Tayyor Telegram
  file_id publicligi tekshirilgach ishlatiladi; admin sessiyasi orqali olingan
  story cache’i o‘qilmaydi. Carousel elementlari alohida tanlanadi.
- Yangi JPEG/MP4 uchun serverdan oqim orqali o‘qiladigan qisqa muddatli
  imzolangan relay URL’lari yaratiladi. Metadata public CDN manzili va ruxsat
  etilgan User-Agent/Referer’dan iborat; bot tokeni va cookie URL’da yo‘q.
  Imzo, muddat, host/scheme/port tekshiriladi, HTTP redirect kuzatilmaydi.
  Imzolangan URL restartdan keyin ham o‘z qisqa muddati ichida ishlaydi.
- RAM’da eng ko‘pi 256 ta relay yozuvi va 256 ta private-fallback yozuvi;
  2 ta parallel lookup va 2 ta parallel relay. Inline javob uchun kutish 5 s,
  yakunlanmagan lookup o‘z joyini ish tugaguncha egallab turadi. Fayl diskka
  yozilmaydi; JPEG 5 MB, video joriy media limiti bilan cheklangan.
- Tashqi yoki ichki private URL relay qilinmaydi. 404/502 javoblari manba
  diagnostikasini oshkor qilmaydi. Oqim tugashi, xato va uzilishda HTTP
  ulanishi hamda semaphore joyi bo‘shatiladi. Preview uchun mavjud bot avatari
  yoki loyihadagi 1275 baytli haqiqiy JPEG ishlatiladi.
- «Botda yuklash» fallback’i foydalanuvchiga bog‘langan qisqa /start parametri
  orqali odatiy tekshiriladigan yuklash yo‘liga o‘tadi. Yangi `inline_help`
  matni admin paneldan tahrirlanadi. Oldin tahrirlangan help almashtirilmadi.
- Mahalliy to‘liq suite: **775 passed, 38 skipped, 11 warnings**, 90.65 s.
  30 ta yangi inline testi; `pip check`, `compileall`, `git diff --check`
  va `app.check_runtime` o‘tdi. Mahalliy skip’lar avvalgi muhit cheklovlari.
- BotFather sozlamasini foydalanuvchi yoqdi; read-only Telegram `getMe`
  `@hubm_bot` uchun `supports_inline_queries=true` qaytardi.
- Bu bo‘limdagi raqamlar deploydan oldingi tekshiruv. GitHub Actions,
  serverdagi revision va Telegram orqali haqiqiy relay tekshiruvi natijalari
  alohida deploy hisobotida qayd etiladi.

## Inline preview va so‘rov kechikishi (2026-10-22)

- Video muqovasi yt-dlp, Instaloader, Open Graph va public story metadata’sidan
  saqlanadi. Inline preview bot avatarini olmaydi; muqova topilmasa statik JPEG
  ishlatiladi. Optional preview xatosi oddiy video yuklanishini to‘xtatmaydi.
- Muqova faqat ruxsat etilgan public CDN’dan, redirectsiz olinadi: har biri
  512 KiB, RAM keshi jami 4 MiB, 2 ta parallel so‘rov. Imzolangan URL restartdan
  keyin ham muqova manzilini tiklaydi. HEAD noto‘g‘ri Content-Length bermaydi.
- Inline so‘rovlar oddiy xabarlar inbox’ini kutmaydi: 150 ms debounce,
  foydalanuvchining faqat oxirgi so‘rovi, jami 32 ta task, eski update retry’si
  yangi matnni almashtirmaydi. Majburiy obuna middleware’i saqlangan.
- Bir foydalanuvchi/havola uchun 60 soniyada bitta limit tekshiruvi; davom
  etayotgan tekshiruv cancellation’dan ajratilgan va tasklar soni chegaralangan.
  Turli havolalar va foydalanuvchilar alohida hisoblanadi.
- Javob kutishi 8 s; timeout bo‘lsa «Hali tayyorlanmoqda — botda yuklash»
  ko‘rsatiladi. Media oqimi band bo‘lsa 5 s gacha joy kutiladi. Har bir qisqa
  URL’ning fetch budjeti 16 ta, muddati yaqinlashgan URL qayta yaratiladi.
- Inline result ID media manzili va slaydiga bog‘liq: boshqa havolalar bir xil
  `1` ID’sini ishlatmaydi; tracking parametri esa ID’ni almashtirmaydi.
- Mahalliy to‘liq suite: **787 passed, 38 skipped**, 99.94 s. Keyingi optional
  thumbnail guard’lari alohida extractor/inline suite’da ham tekshiriladi.
  `pip check`, `compileall`, `git diff --check`, `app.check_runtime` o‘tdi.
- GitHub Actions va production relay tekshiruvi deploydan keyin alohida
  hisobotga yoziladi; Telegram client’dagi haqiqiy inline tanlash bu mahalliy
  testlarning o‘zi bilan tasdiqlanmaydi.

## Guruh inline natijasining yo‘qolishi (2026-10-22)

- Server logida 6 ta yangi inline `UnsupportedMedia` va bo‘sh natijalar
  kuzatildi. Egasining oxirgi muvaffaqiyatli yuklangan havolasi bilan anonim
  inline yo‘li qayta sinalganda, 4380.92 ms’da «Instagram bu videoning ovozli
  nusxasini bermadi» xatosi takrorlandi. Ovoz tekshiruvi tayyor Telegram fayli
  keshidan oldin to‘xtayotgan edi. Xom havola va file_id hisobotga chiqarilmadi.
- `AudioUnavailable` alohida `UnsupportedMedia` turi qilindi. Faqat anonim
  public metadata muvaffaqiyatidan keyingi shu xato uchun avvalgi ovozli
  Telegram videosi qayta ishlatiladi. Kesh bo‘lmasa, faqat tasdiqlangan shu
  public URL odatiy ovoz tekshiriladigan resolver’da tiklanadi. Private/login
  xatolari bu yo‘lga kirmaydi; yangi ovozsiz fayl yuborilmaydi.
- Public metadata dalili eng ko‘pi 30 s, chegaralangan RAM’da saqlanadi;
  takroriy kesh hit’i uning muddatini uzaytirmaydi. Tiklash ham 2 ta inline
  aniqlash chegarasiga kiradi. Oddiy downloader’ni uning egasi yopadi.
- Aniq public story uchun muddati tekshirilgan `public:` file_id keshi avval
  o‘qiladi; username story ro‘yxati yangidan aniqlanadi. Session scope keshiga
  o‘tilmaydi. Oddiy va inline yo‘l bitta anonim public story provider keshini
  ishlatadi; Instagram cookie konteyneri ulashilmaydi.
- Inline logiga chat turi va URL yashirilgan Telegram xato sababi qo‘shildi.
- Mahalliy to‘liq suite: **798 passed, 38 skipped**, 119.21 s. Keyingi public
  audio tiklash yo‘li va chegaralari alohida regression testlar bilan qoplandi.
  CI va jonli guruhga mos inline API tekshiruvi alohida deploy hisobotiga yoziladi.

- Yakuniy tartib: anonim metadata → tayyor Telegram fayli → zarur bo‘lsagina
  ovoz tekshiruvi. `metadata_only` faqat inline’ning alohida anonim downloader’ida
  yoqiladi; odatiy yuklash ovoz tekshiruvini saqlaydi. Shu sabab tayyor ovozli
  faylni ishlatishdan oldin ovozsiz CDN nusxasi tekshirilmaydi. Metadata keshi va
  odatiy tekshirilgan resolver keshi alohida instance’larda qoladi.

## Inline tezligi (2026-10-22)

- To‘liq havola uchun 150 ms debounce olib tashlandi. Tugallanmagan matnda
  debounce va foydalanuvchining faqat oxirgi so‘rovini ishlash saqlanadi.
- Anonim metadata downloader faqat Instagram extractor’ini yuklaydi;
  `instagr.am` aliaslari Instagram canonical host’iga normallashtiriladi.
  Odatiy yuklash va mustaqil fallback zanjiri o‘zgarmaydi.
- Keshda bo‘lmagan yangi videoda avval tanlangan MP4’ning ovoz treki tekshiriladi.
  Ovoz bor bo‘lsa, metadata qayta olinmaydi. Ovozsiz nusxada mavjud tiklash yo‘li
  ishlaydi. Tekshirilgan natija keshi jami 256 tagacha media metadata saqlaydi,
  muddati public dalil yoki haqiqiy story muddatidan oshmaydi.
- Tekshirish va tiklashlar bir xil 2 ta parallel ish chegarasidan foydalanadi.
  Natija nusxalari alohida: boshqa so‘rov cached media’ni mutatsiya qilmaydi.
- Muvaffaqiyatli post javobi Telegram’da 5 s gacha `is_personal=True` bilan
  keshlanadi. Muddati public tekshiruv dalilidan oshmaydi; bo‘sh javoblar va
  story natijalari Telegram keshi uchun 0 s bo‘lib qoladi.
- Mahalliy to‘liq suite: **815 passed, 38 skipped**, 108.23 s.
  `pip check`, `compileall`, `git diff --check`, `app.check_runtime` o‘tdi.
  Jonli tezlik va Telegram tekshiruvi deploy hisobotiga alohida yoziladi.

## Downloader ogohlantirishining xato turi (2026-10-22)

- Production logida bitta `all_fallbacks_exhausted` hodisasi topildi:
  yt-dlp bo‘sh Instagram media javobidan keyin qayta uringan, Instaloader va
  Open Graph ham natija bermagan; jami 3692 ms. Server va database sog‘lom,
  oddiy worker `job_failed` hodisasi yo‘q edi.
- Owner alert handler traceback bo‘lmagan ERROR loglarga oldin avtomatik
  `RuntimeError` deb yozar edi. Endi downloader haqiqiy exception klassini
  `fault_type` sifatida beradi. Traceback mavjud bo‘lsa, haqiqiy exception
  ustuvor; turi ma’lum bo‘lmagan ERROR log `LoggedError` deb belgilanadi.
- Exception matni, havola va diagnostika Telegram bildirishnomasiga
  ko‘chirilmaydi. Deduplication, limit va fon orqali yuborish saqlangan.

## Inline qidiruv va muqova kechikishi (2026-10-22)

- O‘zgarishdan oldingi server o‘lchovi: yangi public metadata + tayyor
  Telegram video natijasi 1397.71 ms, takroriy natija 2.64 ms; muqova
  150978 bayt va CDN’dan birinchi olish 18.37 ms. Bu Telegram ilovasida
  foydalanuvchiga ko‘rinish vaqtining to‘liq o‘lchovi emas.
- Inline uchun cookiesiz yt-dlp ulanishlari ko‘pi bilan ikkita bo‘sh
  sessiyada saqlanadi; har biri bir vaqtning o‘zida bitta thread’ga beriladi.
  Xato bergan yoki 60 soniya ishlatilmagan sessiya yopiladi. Owner session
  bu pool’ga tushmaydi, metadata/public proof muddati o‘zgarmagan.
- Inline tarmoq bosqichlari uchun timeout 4 soniya, yt-dlp yashirin
  retry’lari o‘chirilgan; oddiy yuklashning timeout va retry’lari saqlangan.
  Bu sekin ulanishlar inline slotlarni egallab turish vaqtini kamaytiradi.
- Inline eng kichik kamida 240px muqovani tanlaydi; asl media sifati
  saqlanadi. Muqova olish audio tekshiruvi bilan bir vaqtda boshlanadi,
  parallel Telegram so‘rovlari bitta CDN so‘roviga birlashadi. Fon ishlari,
  kutayotgan yuklashlar, baytlar va takroriy xatolar chegaralangan.
- Muvaffaqiyatli post uchun shaxsiy Telegram cache 25 soniyagacha,
  har doim qolgan public proof muddatidan qisqa. Story va bo‘sh natijalar
  Telegram’da cache qilinmaydi. Muqova HTTP cache ham signed ticket
  muddatidan oshmaydi.
- Mahalliy to‘liq suite: **825 passed, 38 skipped**, 123.06 s.
  Windows’da Linux/PostgreSQL muhitiga tegishli tekshiruvlar skip bo‘lgan;
  GitHub Actions PostgreSQL bilan to‘liq tekshiradi.

## Keshsiz inline videoning birinchi qidiruvi (2026-10-23)

- Oldingi production logida bitta natijali inline javob 3686 ms bo‘lgan.
  Muqova hajmini kamaytirish bu video aniqlanishidagi kutishni o‘lchamaydi.
  Keshni o‘chirib, production’dagi oddiy downloader bilan aynan shu yo‘l
  tekshirildi: ikki video 1992.59 va 1644.09 ms; ikkinchisida ovozli
  nusxaga o‘tish yana 854.20 ms metadata so‘rovini qo‘shgan.
- Inline public metadata ichidagi ko‘pi bilan ikkita muqobil MP4’ni har
  bir video bilan saqlaydi; jami bitta natijada 32 ta nomzoddan oshmaydi.
  Birinchi nusxa ovozsiz bo‘lsa, bor nomzodlar haqiqiy MP4 audio tekshiruvidan
  o‘tadi. Ovozli nusxa topilsa, ikkinchi Instagram metadata so‘rovi kerak emas.
  Topilmasa, mavjud audio recovery va public-proof talabi saqlangan.
- Webhook tayyor bo‘lgach va bo‘sh `@bot` so‘rovida bitta anonim sessiya
  fonda tayyorlanadi. Bu hech qanday post yoki owner cookie’ni o‘qimaydi;
  periodic Instagram so‘rovi yo‘q. Tayyorlash xatosi botni to‘xtatmaydi,
  so‘rov uning tugashini ko‘pi bilan 250 ms kutadi.
- Anonim sessiyaning bo‘sh turish muddati 60 soniyadan 10 daqiqaga uzaydi;
  public metadata/proof va story expiry muddatlari o‘zgarmagan. Video
  qidiruvi, audio tekshiruvi va haqiqiy Telegram yetkazilishi alohida
  tekshiriladi; ovozsiz fayl tezlik uchun tasdiqlangan deb olinmaydi.
- Mahalliy to‘liq suite: **830 passed, 38 skipped**, 102.95 s;
  o‘zgargan yo‘l bo‘yicha 156 ta test ham o‘tdi. `compileall` va
  `git diff --check` o‘tdi. Jonli keshsiz yetkazish deploydan keyin tekshiriladi.

## Webhook uyg‘onishi va to‘liq carousel tekshiruvi (2026-10-23)

- Tiklash jarayoni uzilib qolgan webhook yozuvlarini `interrupted` holatiga
  o‘tkazgach, uxlab turgan workerlarni uyg‘otadi. Tiklangan yozuv bo‘lmasa,
  ortiqcha uyg‘otish yo‘q; eski yozuvlarni tozalashdagi xato oldin bajarilgan
  tiklash bildirishnomasini yo‘qotmaydi.
- Bazaga yozilganidan keyin javobi yo‘qolgan webhook qayta kelganda ham
  workerlar uyg‘onadi. `update_id` bo‘yicha deduplication saqlangan;
  avval bajarilgan handler qayta ishga tushirilmaydi.
- Bajarilgan yoki hozir ishlanayotgan takroriy webhook workerlarni qayta
  uyg‘otmaydi: status mavjud admission SQL javobida olinadi, qo‘shimcha query
  yuborilmaydi. Bu takrorlar paytida ortiqcha navbat tekshiruvlarini kamaytiradi.
- Extractor carousel ichida `None`, bo‘sh yoki noto‘g‘ri element qaytarsa,
  qolgan slaydlar to‘liq natija deb qabul qilinmaydi va resolve keshiga
  yozilmaydi. Oddiy yuklash va inline metadata yo‘li bir xil tekshiruvdan o‘tadi.
- README’dagi standart media worker soni koddagi 10 qiymatiga moslandi;
  mavjud `.env` sozlamalari o‘zgartirilmadi.
- Tuzatishdan oldin yangi regression testlarning 9 ta holati xato berdi.
  Tuzatishdan keyin tegishli suite: **135 passed**. To‘liq suite:
  **841 passed, 39 skipped, 4 warnings**, 145.22 s. `pip check`,
  `compileall`, `app.check_runtime` va `git diff --check` o‘tdi.
- 38 ta PostgreSQL testi `TEST_DATABASE_URL` berilmagani uchun, bitta
  Linux `flock` testi Windows muhiti sabab o‘tkazib yuborildi. Docker daemon’ga
  ham ulanib bo‘lmadi. Yangi PostgreSQL regression testi CI uchun qo‘shildi;
  mahalliy natija haqiqiy PostgreSQL ishlashini tasdiqlamaydi.
- Push, deploy, server restart va jonli Instagram/Telegram yetkazish
  bajarilmadi. O‘zgarishlar mahalliy ishchi katalogda qoldi.

### Deploy oldidan tezlik tekshiruvi

- Takroriy bajarilgan webhooklar bo‘yicha yangi test: ketma-ket 10 ta
  takrorda worker faqat dastlabki bo‘sh navbatni bir marta tekshiradi;
  qo‘shimcha worker query yo‘q. Navbatdagi/interrupted takror uyg‘otishi
  saqlangan, status uchun alohida SQL so‘rovi qo‘shilmadi.
- Yakuniy lokal suite: **842 passed, 39 skipped, 10 warnings**, 163.59 s.
  PostgreSQL va Linux tekshiruvlari uchun CI natijasi alohida olinadi.

## Audio tezligi va restartdan keyingi kesh (2026-10-25)

- Qo‘shiqni tanish natijasi, tekshirilgan YouTube audiosi va video audiosi
  `mediahub_audio_result_cache` jadvalida TTL bilan saqlanadi. Media baytlari
  saqlanmaydi. Kalitlar versiya, bot va yozuv/video identifikatoriga bog‘langan;
  qo‘shiqning katalog nashri va ma’lum davomiyligi ham ajratiladi.
- Yaroqli audio kesh band tayyorlash navbatini kutmaydi. Bir xil video audiosi
  uchun parallel so‘rovlar bitta tayyorlash va birinchi uploadni bo‘lishadi,
  so‘ng har bir chat o‘z caption/reply bilan tasdiqlangan `file_id`ni oladi.
  Bekor qilingan oxirgi kutuvchi vaqtinchalik fayl/jarayonni tozalaydi.
- Katta Telegram videosida cheklangan prefix’dan to‘liq 12 soniyalik namuna
  olinadi. Mos kelmasa, eski to‘liq yuklash yo‘li qoladi. Response generatori
  normal tugashda ham, bekor qilishda ham yopilishi test bilan tekshirildi.
- M4A’ga mos audio paketlari nusxalanadi; shu FFmpeg jarayonidagi null decode
  buzilgan paketlarni aniqlaydi. Boshqa kodeklar MP3 192k yo‘liga o‘tadi.
  Buzilgan AAC, hajm limiti, cancellation va asl metadata tozalanishi tekshirildi.
- Kesh query 0.5 s bilan chegaralangan; vaqtinchalik nosozlikda 5 s tanaffus
  va oddiy tayyorlash yo‘li ishlaydi. Expiry indeksi va cheklangan 64 qatorli
  tozalash bor. Bosqich loglarida credential/source URL yoki query matni yo‘q.
- Yangi holatlar avval muvaffaqiyatsiz test bilan qaytarildi, keyin tuzatildi:
  restartdan keyingi audio/tanish natijasi, single-flight va buzilgan AAC.
- Yakuniy mahalliy suite: **1152 passed, 40 skipped, 9 warnings**, 114.13 s.
  `compileall`, `pip check`, `app.check_runtime`, `git diff --check` o‘tdi.
- Haqiqiy dastur SQL’i bilan bir sessiyali, vaqtinchalik PGlite’da **13 ta
  tekshiruv** o‘tdi: idempotent migratsiya, JSON payload, TTL, namespace/bot
  kaliti, eskirgan qatorni yangilash, bounded pruning va invalidation.
  Native PostgreSQL testlari uchun loopback `TEST_DATABASE_URL` berilmagan;
  Docker daemon mavjud emas. PGlite natijasi ko‘p sessiyali PostgreSQL sinovi emas.
- `python scripts/benchmark_audio.py --duration 120 --rounds 3` bilan faqat
  mahalliy audio tayyorlash o‘lchandi: MP3 median **0.692 s**, M4A copy + audio
  tekshiruvi **0.162 s**, **4.28x**. AAC paketlarining SHA-256 natijasi teng,
  chiqish dekodlanadi. Bu YouTube/Shazam/Telegram yoki production latency emas.
  Hisobot: `artifacts/audio-optimization-20261025/benchmark.json`;
  SQL natijasi: `artifacts/audio-optimization-20261025/sql-result.json`.
- Push/deploy, server restart, jonli provider va telefon tekshiruvi bajarilmadi.
  O‘zgarishlar mahalliy ishchi katalogda tayyor; yangi jadval keyingi startup’da
  mavjud schema migratsiyasi orqali avtomatik yaratiladi. Yangi paket yoki
  pullik servis qo‘shilmadi, mavjud `.env` fayllari o‘zgartirilmadi.

## Qo‘shiq tayyorlashning ketma-ket ishlarini kamaytirish (2026-10-25)

- `ae9ee46` server logidagi bitta jonli so‘rovda tanish va manba olish ~1 s,
  to‘liq audio yetkazish ~13 s bo‘lgan; navbatda kutish 0 ms. YouTube qidirish
  1846 ms, yuklash 2847 ms, remux/tekshiruv 1201 ms, fingerprintlar 2350 ms,
  Telegram upload 2328 ms bo‘lgan. Bu bitta so‘rovning o‘lchovi.
- Qo‘shiq topilgach ayni progress xabari nom/ijrochi bilan yangilanadi. Yangilash
  parallel, ikki soniyada cheklangan; kechikkan edit audio yuborishni ushlamaydi,
  yakuniy xatoni yoki progress o‘chirilishini keyin almashtirmaydi.
- YouTube flat qidirish, saralash va birinchi mos M4A yuklash bitta `-I -S`
  worker/client’da bajariladi. Qo‘shimcha kutib turuvchi worker yo‘q. Dastlabki
  manba rad etilsa, qolganlari avvalgidek ketma-ket tekshiriladi; jami 3 ta.
  HTTP 429/bot tekshiruvida ortiqcha nomzodlar sinab ko‘rilmaydi.
- Tayyor M4A’ni to‘liq dekodlash va ikkita WAV namuna olish bir FFmpeg ishida
  bajariladi. AAC paketlari o‘zgarmaydi; ikki mustaqil recording-ID tekshiruvi,
  butun fayldagi buzilish, davomiylik/hajm chegaralari saqlangan. FFmpeg
  jarayonlari 4 → 2. Multi-output progress o‘rniga framecrc PCM sanog‘i ishlaydi;
  aynan 600 soniyalik AAC’dagi kichik oxirgi freym padding’i ham tekshirildi.
- Kechikkan eski fayl ID xatosi yangi tasdiqlangan nusxani RAM/bazadan o‘chirishi
  va qayta yuklashni boshlashi test bilan qaytarildi va tuzatildi. Invalidation
  rad etilgan `file_id`ga bog‘langan. Noaniq upload xatosida qayta yuborish yo‘q.
- To‘liq mahalliy suite: **1167 passed, 40 skipped, 8 warnings**, 175.67 s.
  Tegishli 131 ta test, `compileall`, `pip check`, `git diff --check` ham o‘tdi.
- `scripts/benchmark_full_music.py` eski/yangi yo‘lni alohida jarayonlarda
  solishtiradi: vaqt, Linux FFmpeg CPU/peak RSS, jarayonlar soni va AAC paketlari
  tengligi. Mahalliy test faqat tayyorlash bosqichini o‘lchaydi; tarmoq va
  Telegram vaqtlari unga kirmaydi. Server/native PostgreSQL va jonli manba
  tekshiruvi API deploy jarayonida alohida bajariladi.
- Birinchi Linux sinovida 600 s chegarasi uchun sine-wave AAC fixture yaratish
  30 s test muddatiga sig‘madi; bot kodi ishga tushishidan oldin sinov to‘xtadi.
  Chegara fixture’i CPU sarfi kamroq bo‘lgan silent AAC’ga o‘tkazildi va faqat
  shu test generatoriga 90 s ruxsat berildi. Botning runtime muddatlari o‘zgarmadi.

## Find music bosilganda jarayonning to‘xtashi (2026-10-26)

- Autentifikatsiyalangan AlwaysData API: Free hisobda 256 MB RAM / 0.25 CPU.
  Haqiqiy sayt logida audio/YouTube worker ishga tushgandan keyin takroriy
  `exited spontaneously with return code N/A` bor. Kernel loglari yopiq;
  bu yozuvning o‘zi OOM-killni qat’iy isbotlamaydi.
- Bir xil native Python/Pydantic bilan callback modelini ham validatsiya qilib
  o‘lchandi: Aiogram 3.30 app-import PSS 180611 KiB, 3.29 154440 KiB,
  3.28 124912 KiB. Aiogram 3.28.0 va unga mos aiohttp 3.13.5 mahkamlandi.
  Python assertion’larini o‘chiradigan optimizatsiya yoqilmadi.
- PSS past bo‘lsa ham 180 MiB parent + 80 MiB child’ga yana ish berish xatosi
  testda qaytarildi. Yashirin cgroup’da fallback barcha bolalarning RSS’ini
  hisoblaydi, 16 MiB zaxira qoldiradi. Cgroup ko‘rinsa u asosiy manba qoladi.
- Ishlayotgan source/fingerprint/remux worker’i 50 ms RSS kuzatuviga ega;
  chegaraga yaqinlashganda o‘z process group’i to‘xtaydi va band javobi qaytadi.
  Kuzatuvchi sahifa jadvallarini o‘qimaydi va ish tugaganda bekor qilinadi.
- TaskGroup ichidagi provider xatosining faqat turi/statusi saqlanadi;
  URL, fingerprint va xato matni chiqarilmaydi. Memory busy recognition’da
  ham xavfsiz band javobiga o‘giriladi.
- Mahalliy to‘liq suite: **1173 passed, 41 skipped, 10 warnings**, 109.83 s.
  Bitta yangi skip Linux `/proc` child hisobi; u serverda tekshiriladi.
  `compileall`, `pip check`, `git diff --check` o‘tdi. Native testlar, bot
  importlari bilan haqiqiy provider ishlovi va HTTP/revision tekshiruvi
  deploy oldi/keyingi jarayonda alohida qayd etiladi.

## Har tomonlama qayta tekshirish va resurs optimizatsiyasi (2026-10-26)

- Boshlang‘ich AlwaysData `/health`: revision `4fb18eb`, database 2 ms,
  PSS 136.8 MiB / RSS 151.6 MiB; deploydan keyingi stop va memory-stop 0.
- Native offline client o‘lchovi: oddiy Instagram client 1744 extractor,
  1.002 s, taxminan 6.7 MiB qo‘shimcha RSS ishlatgan. Faqat Instagram
  client’i 1 extractor, 0.220 s, taxminan 0.1 MiB qo‘shimcha RSS ishlatgan.
  Bu faqat client yaratish bosqichi, umumiy yuklash tezligi emas.
- Oddiy Instagram, audio retry va explicit story extraction kerakli yagona
  extractor bilan ishlaydi. Metadata/session/cookie va fallback tartibi saqlanadi.
- Batch fingerprint ikkita HTTP client o‘rniga bitta client ishlatadi.
  Quyidagi 429 tuzatishidan keyin so‘rovlar ketma-ket yuboriladi.
  Javoblar alohida tekshiriladi; timeout, 256 KiB javob limiti,
  redirect/proxy taqiqlari va cancellation saqlangan. Noto‘g‘ri
  batch namunasi TLS client yaratilishidan oldin rad etiladi.
- Xotira kuzatuvi umumiy context manager’ga olindi: to‘liq audio worker’i,
  video audiosi va recognition sample FFmpeg’i ham shu siyosatga kiradi.
  Bosimda MP3 fallback yo‘q, cancellation asl semantikasini saqlaydi.
- 7 ta yangi holat/regression: cheklangan oddiy/story extractor’lari,
  bitta client’ning success/error cleanup’i, invalid sample oldi nazorati,
  FFmpeg memory stop va ortiqcha MP3 fallback yo‘qligi. 5 ta yangi nuqson
  avval muvaffaqiyatsiz test bilan qaytarildi.
- Mahalliy suite: **1180 passed, 41 skipped, 12 warnings**, 104.80 s.
  `compileall`, `pip check`, `git diff --check` o‘tdi. To‘liq native testlar,
  alohida loopback PostgreSQL concurrency sinovlari va provider/HTTP/API
  deploy natijalari `artifacts/comprehensive-audit-20261026`da qayd etiladi.

## Birinchi bosishdagi callback va Shazam 429 (2026-10-26)

- Haqiqiy `9f1f89e` logida bitta idle stop, keyingi startupdan keyin
  `webhook_update_failed ... TelegramBadRequest` bor. Yangi versiya ostida
  `exited spontaneously` va memory worker stop qayd etilmagan.
- YouTube tayyorlash 1.99–2.80 s; asosiy yangi xato ikki fingerprint
  tekshiruvida `HTTPStatusError status=429`. Bu foydalanuvchining botdagi
  daqiqalik limitiga tegishli emas. Keyingi urinishda fingerprint muvaffaqiyatli
  tugagan; tashqi xizmatning javobi o‘zgaruvchan.
- Callback tasdig‘ining faqat `query is too old` / `query ID is invalid`
  holati xavfsiz yutiladi; validatsiya, egalik, bir foydalanuvchiga bitta ish,
  limitlar va boshqa Telegram xatolarining asl xatti-harakati saqlanadi.
- Shazam so‘rovlari bir TLS client’da ketma-ket; faqat 429 uchun ko‘pi bilan
  bitta, 0–2 s kutadigan retry. Davomli 429 ota jarayonda 30–3600 s tanaffus
  qiladi, yangi YouTube ishlovini oldindan to‘xtatadi. Tayyor kesh ishlaydi.
- Restart ogohlantirishi oldingi jarayon va hozirgi tugma so‘rovini farqlaydi;
  haqiqiy unclean shutdown qaydi va tiklash mexanizmi saqlanadi.
- Regressiyalar avval muvaffaqiyatsiz qaytarildi: eskirgan callback valid
  audio ishini yo‘qotishi, parallel provider burst, 429’dan keyin takroriy
  worker. Provider kutish muddati tugashi, cached audio, karta egasi nazorati
  va boshqa Telegram xatolari ham alohida tekshiriladi.
- Mahalliy to‘liq suite: **1189 passed, 41 skipped, 7 warnings**, 129.06 s;
  undan keyin qo‘shilgan provider cooldown tiklanishi testi ham o‘tdi.
  `compileall`, `pip check`, `git diff --check` o‘tdi. Native to‘liq test va
  API deployning aniq revision natijasi artifacts hisobotida saqlanadi.

## Tanlangan tezkor qo‘shiq audiosi (2026-10-26)

- Yangi haqiqiy log: YouTube 1.99 s, fayl tekshiruvi 0.95 s, ikki fingerprint
  2.59 s; birinchi nomzod rad etilgach yana yuklash/tekshirish bo‘lgan va
  keyingi fingerprint 429 qaytargan. Server to‘xtamagan. Qo‘shiq oldindan
  tanilgan bo‘lsa ham qayta tanish tezlik va muvaffaqiyatni cheklagan.
- Foydalanuvchi tezkor usulni tanladi: nom, ijrochi va ma’lum davomiyligi
  mos audio; qo‘shimcha Shazam tekshiruvisiz. Standart sozlama endi
  `MUSIC_FULL_VERIFY_IDENTITY=false`. Ixtiyoriy `true` eski qat’iy usulni saqlaydi.
- Metadata mezonlari workerda yuklashdan oldin va ota jarayonda tekshiriladi.
  Butun fayl dekodlanishi, hajm/davomiylik, process/memory/cancellation
  nazorati saqlangan. Tezkor rejim WAV va tanish workerini yaratmaydi.
- Qat’iy/tezkor fayl keshi alohida; oldingi qat’iy fayl tezkor rejimda ham
  ishlatiladi, teskari yo‘l yo‘q. Eskirgan Telegram file_id ikkala nusxadan
  faqat shu ID sharti bilan chiqariladi. Studiyadagi aynan bir nashr kafolati yo‘q.
- Yangi 12 ta sinov: band providerga qaramasdan yuborish, metadata mezonlari,
  workerning oldindan rad etishi, keshlar, 60/600 s haqiqiy AAC dekodlash.
  600 s chegarada AAC padding xatosi avval qaytarilib, tuzatildi.
- Mahalliy to‘liq suite: **1202 passed, 41 skipped, 15 warnings**, 93.79 s.
  `compileall`, `pip check`, `git diff --check` o‘tdi. Aynan oxirgi Find music
  so‘rovi uchun native vaqt/xotira va API deploy kvitansiyasi
  `artifacts/recognition-root-cause-20261026`da saqlanadi.
- Server qidiruvi ikki eski tanilgan trekka faqat boshqa ijrochilarni qaytardi;
  bu mos natija yo‘qligi bo‘lib, band provider emas. `no_match` alohida
  javobga o‘tkazildi; topilgan nom/ijrochi to‘liq fayl topilmasa ham saqlanadi.
  `(feat. Drake)` va `ft. Drake` farqi kabi dekoratsiyalar asosiy nomni
  noto‘g‘ri rad etmasligi uchun tezkor so‘rov va moslikda normallashtiriladi.
# RAM bo‘yicha oldindan rad etishni olib tashlash — 2026-10-28

- Qo‘shiq aniqlash, to‘liq qo‘shiq va video audiosi RAM o‘lchovi yoki
  taxminiy child zaxirasi sababli rad etilmaydi. Ishlayotgan audio
  jarayonini RAM sababli to‘xtatadigan 50 ms kuzatuv ham olib tashlandi.
- `/health`dagi `audio_memory` faqat diagnostika; `enforced=false`.
- Avvalgi holat testda takrorlandi: 207 MiB RSS va 56 MiB zaxira
  `FullMusicBusy` qaytargan. O‘zgartirishdan keyin shu tayyorlash/yuborish
  testi o‘tdi; uchala audio oqimi va ishlayotgan child yuqori xotira
  ko‘rsatkichlarida davom etishi ham tekshirildi.
- Lokal: **1259 passed, 47 skipped**; `compileall`, `pip check`,
  `app.check_runtime`, `git diff --check` o‘tdi. PostgreSQL/Linux talab
  qiladigan o‘tkazib yuborilgan testlar va jonli Telegram audio yetkazilishi
  ushbu lokal natija bilan tasdiqlanmaydi.
- Deploy dalillari `artifacts/ram-limit-removal-20261028/`da alohida saqlanadi.
