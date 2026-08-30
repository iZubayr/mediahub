# MediaHub

MediaHub — Telegram bot orqali public Instagram Reel, video, rasm va carousel media’larini yuklab beruvchi MVP.

## Hozirgi imkoniyatlar

- Instagram URL validatsiyasi; **bitta xabarda bir nechta havola** yuborilsa,
  har biri mustaqil, alohida rate-limit/navbat orqali qayta ishlanadi;
- public Reel, video, rasm va carousel uchun downloader adapteri —
  `yt-dlp` orqali, `ignore_no_formats_error=True` bilan carousel’dagi har
  bir slaydni alohida qayta ishlaydi; format topilmagan (rasm) slaydlar
  yt-dlp’ning o‘z `thumbnails` ma’lumotidan tiklanadi — carousel’ning
  **barcha** elementlari (Instagram’ning tashqi GraphQL’iga
  murojaat qilmasdan) qaytariladi. Faqat yagona-rasmli post uchun (yt-dlp
  o‘zi "video yo‘q" deb butun so‘rovni rad etganda) `instaloader`, so‘ng
  Open Graph scrape ikkinchi darajali fallback sifatida ishlatiladi;
- har bir yuborilgan media’ning tagyozuvi (caption) ikki qismli: original
  postga yashiringan havola (matni tahrirlanadi, admin panel orqali
  butunlay yoqib/o‘chirib qo‘yish ham mumkin) + pastda oddiy caption matni;
- videolar yuborilishidan oldin to‘liq yuklanadi, FFmpeg bilan tekshiriladi va
  telefonlar uchun H.264 Baseline/AAC-LC MP4 (`faststart`) formatida tayyorlanadi;
  1080p manba 720p’ga tushirilmaydi, qayta kodlash CRF 18 bilan bajariladi;
- rasmlar uchun stream-first Telegram upload (`URLInputFile`), stream ishlamasa
  hajmi cheklangan vaqtinchalik fayl orqali fallback;
- **adminlar uchun story yuklash** — rasm va video, bitta story havolasi yoki
  foydalanuvchining barcha faol storylari; Instagram cookie sessiyasi kerak;
- Postgres (Supabase) asosidagi queue va cheklangan worker pool — Redis kerak emas;
- 100+ parallel so‘rovda queue limit, rate limit va backpressure;
- foydalanuvchi uchun faol job limiti va kunlik limit;
- retry/fallback, timeout, cleanup va xatolik xabarlari;
- barcha media muvaffaqiyatli yuborilgach yuklash holati (`Tayyor`) xabari
  avtomatik o‘chadi; video va foydalanuvchi havolasi saqlanadi. Xato yoki
  qisman yuklash ogohlantirishi qoladi. Telegram o‘chirishga ruxsat bermasa,
  muvaffaqiyat xabari zaxira sifatida qoldiriladi;
- majburiy obuna (force-subscribe) — kanal(lar)ga qo‘shilmagan foydalanuvchi botdan foydalana olmaydi;
- **reply-keyboard admin panel tugmasi** — `/admin` yozish shart emas,
  `/start`dan keyin matn maydoni tepasida doim ko‘rinib turadigan "🛠 Admin
  panel" tugmasi bosilganda panel to‘g‘ridan-to‘g‘ri ochiladi (faqat
  adminlarga ko‘rinadi);
- statistika, broadcast, kanal boshqaruvi, matn va rate-limit tahrirlash —
  bittasi xabar bo‘lib ketmasdan, bitta xabar ichida navigatsiya qilinadi;
- foydalanuvchiga chiqadigan barcha matnlar (salomlashuv, yordam, xato
  xabarlari va h.k.) admin panel orqali kodga tegmasdan tahrirlanadi;
- rate limitlar (daqiqalik so‘rov, foydalanuvchi boshiga faol job, kunlik
  limit, navbat hajmi) `.env`ga tegmasdan admin panel orqali jonli
  o‘zgartiriladi;
- **restartdan himoyalangan navbat**: har bir so‘rov avval Postgres’da
  saqlanadi; standalone rejimda signal kutayotgan workerlarni darhol uyg‘otadi;
- **tezlik optimallashtirishlari**: daqiqalik va kunlik rate-limit
  tekshiruvlari ketma-ket emas, parallel (`asyncio.gather`) bajariladi;
  majburiy obuna bir nechta kanal bo‘lsa, ularning barchasi ham parallel
  tekshiriladi (avval ketma-ket, har biri alohida Telegram so‘rovi edi);
  rate-limit jadvalini tozalash endi har bir xabarda emas, background
  tsiklda (2 daqiqada bir marta) bajariladi; matn/limit/kanal keshlari
  60 soniyagacha uzaytirildi, admin tahrirlasa esa darhol (keshni
  kutmasdan) bekor qilinadi; broadcast xabarlari endi partiya ichida
  parallel yuboriladi (avval bittalab, endi 20 tadan bir vaqtda);
- **bitta process ichida polling + worker** (`app/standalone.py`) —
  alohida webhook Site’siz, faqat bitta Service’da to‘liq ishlaydi;
- worker xato bo‘lsa to‘xtamaydi — har bir tsikl va har bir worker
  supervisor bilan o‘ralgan, muammo faqat log’ga yoziladi;
- baza ulanishi Supabase pooler tomonidan uzilib qolsa, avtomatik bir marta
  qayta uriniladigan `acquire_with_retry` yordamchisi;
- `/health` endpoint (webhook rejimida);
- Telegram webhook va webhook-secret validation.

Story yuklash faqat `ADMIN_IDS` dagi foydalanuvchilar uchun. Cookie hisobiga
ko‘rinmaydigan, o‘chirilgan yoki muddati tugagan kontent yuklanmaydi. Instagram
avtomatik so‘rovlarni cheklashi mumkin; shaxsiy asosiy hisob o‘rniga alohida
hisobdan foydalaning. Cookie faylini hech kimga yubormang va Git’ga qo‘shmang.

### Story va video sozlamalari

Serverda `ffmpeg` va `ffprobe` mavjud bo‘lishi shart (Docker image ichiga
avtomatik o‘rnatiladi). `pip install -r requirements.txt` bu tizim dasturlarini
o‘rnatmaydi. Ishga tushirishdan oldin botning Python muhiti va katalogida:

```bash
python -m app.check_video_tools
```

Bu offline tekshiruv dastur yo‘llari, ishga tushishi, vaqtinchalik katalogga
yozish va haqiqiy video aylantirishni tekshiradi. AlwaysData’da o‘rnatish va
Service sozlash buyruqlari: [deploy yo‘riqnomasining 3.1-bo‘limi](DEPLOY_ALWAYSDATA.md#31-ffmpegffprobe-video-tekshiruvi-xatosi).

```env
INSTAGRAM_COOKIES_FILE=/srv/secrets/instagram-cookies.txt
FFMPEG_BINARY=ffmpeg
FFPROBE_BINARY=ffprobe
VIDEO_PROCESSING_TIMEOUT_SECONDS=180
VIDEO_MAX_RESOLUTION=1080
VIDEO_CRF=18
VIDEO_PRESET=fast
VIDEO_THREADS=1
VIDEO_LOW_MEMORY=true
WORKER_CONCURRENCY=1
STUCK_JOB_TIMEOUT_SECONDS=120
```

Standart sozlama manbadagi tafsilotlarni saqlashga qaratilgan: 1080p gacha,
ko‘pi bilan 30 fps, CRF 18 va `fast` preset. Past o‘lchamli video sun’iy
kattalashtirilmaydi; Instagram bermagan tafsilotlarni tiklash kafolatlanmaydi.
Mobil profilga mos video qayta siqilmaydi. Qayta kodlanadigan videoda
bitrate davomiylik va fayl hajmi limitiga moslanadi; uzun video shu sabab
ko‘proq siqilishi mumkin. Full HD uchun Level 4.0, kichik o‘lchamlarda
Level 3.1 ishlatiladi. Eski telefonda moslik muammosi bo‘lsa
`VIDEO_MAX_RESOLUTION=720` orqali avvalgi o‘lcham chegarasini qaytaring.
CRF 14–28 oralig‘ida: kichik qiymat ko‘proq sifat/hajm talab qiladi;
`VIDEO_PRESET` uchun `veryfast`, `faster`, `fast`, `medium` ruxsat etilgan.
Yuqori sifat tayyorlash vaqtini oshirishi mumkin; serverda timeout bo‘lsa
`VIDEO_PROCESSING_TIMEOUT_SECONDS`ni resurs imkoniyatiga qarab oshiring.

Shared hosting uchun standart rejim xotirani tejaydi: bitta worker, bitta
FFmpeg oqimi, x264 lookahead buferisiz kodlash. 1080p/CRF 18 saqlanadi,
ammo fayl hajmi va tayyorlash vaqti ortishi mumkin. Ko‘proq RAM bo‘lsa
`VIDEO_LOW_MEMORY=false` avvalgi lookahead’ni qaytaradi. Bu hisob RAM
limitiga sig‘ishni kafolatlamaydi: Python, FFmpeg va boshqa xizmatlar ham
xotira ishlatadi. Server logidagi `runtime_settings` haqiqiy faol sozlamalarni,
`video_download_*`, `video_prepare_started`, `video_tool_*`, `video_upload_*`
esa to‘xtash bosqichini ko‘rsatadi; HTTPX INFO logiga imzolangan CDN URL’lari
chiqarilmaydi.

Worker har 20 soniyada ish tirikligini bazaga yozadi. Heartbeat 120 soniya
kelmasa (sozlanadi), har 30 soniyalik tekshiruv uni `interrupted` deb belgilaydi.
Keyingi bo‘sh worker eski holat xabariga uzilish ogohlantirishini yozib,
ishni yakunlaydi. Media avtomatik qayta yuborilmaydi: qaysi fayl Telegram’ga
yetib borganini SIGKILL’dan keyin aniq bilib bo‘lmaydi. Eski, bazaga yozilmagan
fast-path ishining xabar ID’si tiklanmaydi; bunday eski so‘rovni qayta yuborish
kerak. Navbatsiz qolgan eskirgan limit slotlari avtomatik bo‘shatiladi.

Cookie fayli Netscape formatida, amaldagi `sessionid` bilan bo‘lishi kerak.
Bot cookie faylini faqat o‘qiydi; parallel workerlar uni o‘zgartirmaydi.
Docker’da worker uchun faylni read-only volume bilan ulang va konteyner
ichidagi yo‘lni `INSTAGRAM_COOKIES_FILE` ga yozing; tekshiruv uchun bot
konteyneriga ham shu faylni shu yo‘lda ulash kerak. Fayl image’ga kiritilmaydi.

Admin paneldagi **📷 Story yuklash** yoki `/story` yo‘riqnoma va cookie
faylining mavjudligi/muddatini ko‘rsatadi (Instagram sessiyani amalda
qabul qilishini faqat havola yuklanayotganda tekshirish mumkin). Story uchun
avval yt-dlp web transporti, kerak bo‘lsa Instaloader ishlatiladi. Keyin chatga havolani yuboring:

- `https://www.instagram.com/stories/username/123456/` — aynan shu story;
- `https://www.instagram.com/stories/username/` — barcha ko‘rinadigan faol storylar.

Oddiy foydalanuvchilar story yuklay olmaydi; worker navbatdan olganda ham
admin ruxsatini qayta tekshiradi. Highlights bu oqimga kirmaydi.

## Admin panel

`.env` faylida faqat admin ro'yxatini beriladi:

```env
ADMIN_IDS=123456789,987654321
```

`ADMIN_IDS` ro‘yxatidagi Telegram ID’lar botga `/admin` yozganda **yoki**
`/start` dan keyin matn maydoni tepasida doim ko‘rinib turadigan
**"🛠 Admin panel"** tugmasini bosganda tugmali panelni ko‘radi. Tugma —
oddiy reply-keyboard, bosilganda uning matni oddiy xabar sifatida keladi
va bot buni ushlab, panelni to‘g‘ridan-to‘g‘ri ochadi (buyruq yozish yoki
Menu’dagi taklifni tanlab, alohida Yuborish bosish kerak emas). Faqat
adminlarga ko‘rinadi — oddiy foydalanuvchilar bu tugmani ko‘rmaydi.

- **📊 Statistika** — jami/faol/so‘nggi 24 soatdagi foydalanuvchilar soni.
- **📷 Story yuklash** — cookie holati va story havolasi bo‘yicha yo‘riqnoma.
- **📢 Xabar yuborish** — matn so‘raladi, so‘ng barcha (bloklamagan)
  foydalanuvchilarga kichik partiyalarda, Telegram flood-limitidan pastda
  yuboriladi. `TelegramRetryAfter` chiqsa avtomatik kutib qayta urinadi,
  `TelegramForbiddenError` (bot bloklangan) chiqsa foydalanuvchi
  "bloklangan" deb belgilanadi va keyingi broadcast’larda o‘tkazib
  yuboriladi.
- **📡 Majburiy obuna kanallari** — ro‘yxatni ko‘rish, ➕ tugmasi orqali
  kanal qo‘shish, 🗑 tugmasi orqali o‘chirish. Kanal qo‘shishda bot avval
  o‘sha kanalda haqiqatan ham admin ekanini tekshiradi va bo‘lmasa aniq xato
  qaytaradi (shu tufayli keyinroq "majburiy obuna hech kimga ishlamayapti"
  degan holatning oldi olinadi). Ro‘yxat bo‘sh bo‘lsa, tekshiruv butunlay
  o‘chirilgan hisoblanadi — hech kim bloklanmaydi.
- **✏️ Matnlarni tahrirlash** — foydalanuvchiga chiqadigan har bir xabarni
  (salomlashuv, yordam, limit xabarlari, yuklash holati va h.k.) ro‘yxatdan
  tanlab, joriy matnini ko‘rib, ✏️ orqali yangi matn yozib almashtirish yoki
  ↩️ orqali standart matnga qaytarish mumkin. O‘zgarishlar bazada saqlanadi
  va darhol kuchga kiradi — kodni qayta deploy qilish shart emas.
  - Yuklangan har bir media faylning tagyozuvi (caption) ikki qismdan
    iborat va ikkalasi ham alohida tahrirlanadi: **«Caption’dagi havola
    matni»** — original Instagram postiga yashiringan havola sifatida
    tepada chiqadigan matn (masalan «Video havolasi»), bosilganda original
    postga o‘tkazadi; **«Media fayl tagyozuvi (caption)»** — undan pastda,
    oddiy matn sifatida chiqadigan qism. Telegram media (rasm/video)
    caption’ida havola preview ko‘rsatilmaydi (bu Telegram’ning o‘zining
    cheklovi) — faqat bosilganda ochiladi.
- **⚙️ Rate limit sozlamalari** — daqiqalik so‘rov limiti, foydalanuvchi
  boshiga faol yuklashlar soni, kunlik yuklash limiti, va navbat hajmi
  limitini `.env`ga tegmasdan, panel orqali jonli o‘zgartirish. Har bir
  qiymat ruxsat etilgan oralig‘i bilan ko‘rsatiladi; ↩️ orqali `.env`dagi
  standart qiymatga qaytarish mumkin. Bu qiymatlar hozircha admin
  tahrirlagandan keyin darhol (15 soniyalik keshdan so‘ng) kuchga kiradi.
- **🔍 Foydalanuvchilar** — ID, @username yoki ism bo‘yicha qidiruv
  (botga hech bo‘lmasa bir marta yozgan barcha foydalanuvchilar orasidan).
  Topilgan foydalanuvchini **⭐ Ro‘yxatga qo‘shish** bilan «kuzatiladigan»
  qilib belgilash mumkin — shundan keyingina uning yuklagan har bir
  post/reel havolasi va sanasi saqlanadi (**🗂 Tarixni ko‘rish**). Boshqa
  hech bir foydalanuvchining yuklash tarixi saqlanmaydi — bu ro‘yxat
  qasddan kichik va boshqariladigan qolishi uchun (Supabase Free
  tarifida cheksiz o‘sadigan log emas). **📋 Ro‘yxat** — hozir
  kuzatilayotgan barcha foydalanuvchilarni ko‘rsatadi.

Panel ichidagi barcha tugmalar **shu xabarning o‘zini** (`edit_message_text`
orqali) yangilaydi — har bosishda yangi xabar kelib, chatni to‘ldirmaydi.
Eski `/stats` va `/channels` matn-buyruqlari ham qisqa yo‘l sifatida ishlaydi.

## Ishga tushirish

1. Telegram’da bot yarating va token oling.
2. `.env` ichidagi `TELEGRAM_BOT_TOKEN` qiymatini to‘ldiring.
3. Servislarni ishga tushiring:

```powershell
docker compose up --build
```

Health-check:

```text
http://localhost:8080/health
```

## Ishga tushirish rejimlari

Python 3.12 va Postgres (Supabase yoki lokal) kerak bo‘ladi. Redis
umuman ishlatilmaydi.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Standalone (tavsiya etiladi — bitta process, polling + worker)

```powershell
python -m app.standalone
```

Bitta process ichida bot ham xabar qabul qiladi (polling), ham
navbatdagi yuklash vazifalarini bajaradi. Alohida webhook server yoki
Site kerak emas — production’da ham shu rejim tavsiya etiladi (qarang:
`DEPLOY_ALWAYSDATA.md`).

### Ajratilgan polling + worker

```powershell
python -m app.bot
python -m app.worker
```

Ikkita alohida process — bot faqat xabar qabul qilib navbatga qo‘yadi,
worker alohida navbatni ishlaydi. Ko‘p yuklamali sozlashlarda foydali,
lekin ikkita process’ni alohida kuzatish kerak.

## Webhook rejimi

Webhook uchun public HTTPS URL va maxfiy secret kerak:

```env
PUBLIC_BASE_URL=https://your-domain.example
WEBHOOK_PATH=/telegram/webhook
TELEGRAM_WEBHOOK_SECRET=kamida-16-belgidan-iborat-maxfiy-string
```

Ishga tushirish:

```powershell
uvicorn app.webhook:app --host 0.0.0.0 --port 8080
python -m app.worker
```

Telegram webhook faqat HTTPS URL’ga ulanadi. AlwaysData service sozlamalari uchun [DEPLOY_ALWAYSDATA.md](DEPLOY_ALWAYSDATA.md) fayliga qarang.

## Testlar

```powershell
pytest
```

## Muhim arxitektura qarori

Bot process’i faqat URL’ni validatsiya qilib, job’ni Postgres jadvaliga
qo‘shadi (`SELECT ... FOR UPDATE SKIP LOCKED` orqali). Og‘ir downloader va
Telegram upload ishlari worker process’ida bajariladi. Bu 100 ta foydalanuvchi
birdan link yuborganda bot update loop’ining qotib qolishining oldini oladi.

Rasmlar avval `URLInputFile` orqali yuboriladi. Videolar esa cheklangan
buffer bilan vaqtinchalik faylga olinadi: bo‘sh, noto‘liq va HTML/JSON javoblar
rad etiladi. Faqat mobil talablarga mos H.264 Baseline oqimi o‘zgarmasdan
qayta joylanadi. High/Main profil, B-kadrlar, yuqori level, nostandart kadr
tezligi yoki katta o‘lcham qayta kodlanadi: H.264 Constrained Baseline Level
3.1/4.0, B-kadrsiz, ko‘pi bilan 1080p/30 fps. CRF 18 va `fast` preset
mayda tafsilotlarni saqlash uchun tanlangan. Portret yo‘nalishi va tasvir
nisbati saqlanadi, video sun’iy kattalashtirilmaydi. HE-AAC va boshqa ovoz
formatlari AAC-LC 192 kbit/s ga o‘tkaziladi; mos AAC-LC oqimi nusxalanadi.
Qayta kodlash vaqt talab qiladi va fayl hajmini oshirishi mumkin; tayyor
fayl uchun ham hajm limiti tekshiriladi. Tayyor fayl to‘liq dekodlab tekshiriladi,
so‘ng Telegram’ga belgilangan upload timeout bilan yuboriladi va o‘chiriladi.
Video tayyorlash bir processda bittadan bajariladi, bu CPU/RAM yukini cheklaydi.
Uzoq joblar heartbeat bilan yangilanadi, shu sabab ular tasodifan qayta
navbatga olinmaydi. Carousel xatosida boshqa uploadlar to‘xtatilgach fayllar
tozalanadi; kechikkan progress xabari yakuniy holatni almashtirmaydi.

Format bo‘yicha manbalar: [Telegram sendVideo](https://core.telegram.org/bots/api#sendvideo),
[FFmpeg faststart](https://ffmpeg.org/ffmpeg-formats.html#mov_002c-mp4_002c-ismv).
Sifat sozlamalari: [FFmpeg libx264 CRF va preset](https://ffmpeg.org/ffmpeg-codecs.html#libx264_002c-libx264rgb).
Mobil moslik uchun [Android media formatlari](https://developer.android.com/media/platform/supported-formats)
dagi Baseline profil tavsiyalari hisobga olindi. Kompyuterda dekodlanish
telefonning aniq apparat dekoderida ishlashini kafolatlamaydi.

**Worker chidamliligi:** har bir worker tsikli (`queue.claim()` va
`process_job()`) o‘zining try/except bilan o‘ralgan — vaqtinchalik baza yoki
tarmoq xatosi butun worker process’ini o‘ldirmaydi, faqat log yozib, keyingi
tsiklda davom etadi. Bundan tashqari Postgres pool uzoq turgan (idle)
ulanishlarni har 5 daqiqada avtomatik yangilaydi
(`max_inactive_connection_lifetime=300`), chunki Supabase pooler orqali
uzoq vaqt ishlatilmagan ulanish jim uzilib qolishi mumkin.

## Keyingi bosqichlar

- media group uchun optimallashtirilgan yuborish;
- monitoring va alertlar;
- yanada to‘liq integration testlar;
- downloader adapterlarini alohida provider interfeysiga ajratish.

AlwaysData’ga joylashtirish bo‘yicha batafsil ko‘rsatma: [DEPLOY_ALWAYSDATA.md](DEPLOY_ALWAYSDATA.md)
