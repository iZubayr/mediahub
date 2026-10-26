# MediaHub: AlwaysData PostgreSQL va User program

MediaHub oddiy PostgreSQL bilan ishlaydi. Supabase Auth, Storage, Realtime
yoki Supabase SDK kerak emas. Navbat, foydalanuvchilar, admin sozlamalari
va keshlar bitta alohida bazada saqlanadi.

## 1. PostgreSQL

AlwaysData panelida **Databases > PostgreSQL** orqali alohida baza va faqat
shu bazaga `FULL` huquqi bor ilova foydalanuvchisini yarating.

Ushbu hisobning sozlamalari:

- Host: `postgresql-zubayr.alwaysdata.net`, port `5432`.
- Baza va ilova foydalanuvchisi: `zubayr_mediahub`.
- `DATABASE_URL` faqat maxfiy `.env` va Site environment ichida saqlanadi;
  ulanish satri `?sslmode=require` bilan SSL talab qiladi.

Bo‘sh bazada jadvallar dastur ishga tushganda yaratiladi. Mavjud ma’lumotni
ko‘chirishda jadvallar bilan birga sequence qiymatlari va
`mediahub_enqueue_download` funksiyasini ham ko‘chirish zarur. Ishlayotgan
botdan yakuniy nusxa olishdan oldin kiruvchi trafikni to‘xtating va navbatni
tekshiring. Eski bazani yangi nusxa tekshirilmaguncha saqlang.

## 2. Web > Sites > User program

AlwaysData Free yangi **Advanced > Services** konfiguratsiyasiga ruxsat
bermaydi. HTTP server va ichki workerlar bitta **User program** Site sifatida
ishlaydi. Alohida Reverse proxy Site yoki media worker jarayoni kerak emas.

- Site: `1072305`; address: `zubayr.alwaysdata.net`.
- Type: `User program`.
- Command: `/home/zubayr/mediahub/.venv/bin/python -m app.webhook`.
- Working directory: `mediahub`.
- Environment: `.env`dagi ilova sozlamalari; `WEBHOOK_HOST=::` va
  `WEBHOOK_PORT=8101`. Boshqa Site/hisobda **panel ko‘rsatgan portni** ishlating.
- `WORKER_CONCURRENCY=2`: 256 MiB tarifda 2 tagacha media so‘rovi darhol parallel ishlaydi;
  faqat band joylar sonidan oshgan so‘rovlar navbatda turadi. Bo‘sh navbat
  bazadan takror-takror tekshirilmaydi. Restart xavfsizligi uchun har bir
  so‘rov bitta atomar admission yozuvi bilan saqlanadi.
  Bitta foydalanuvchi ham shu 2 ta joydan foydalanishi va qolgan havolalarini
  navbatga qo‘yishi mumkin; eski `MAX_ACTIVE_JOBS_PER_USER` bu yo‘lda ishlatilmaydi.
- Og‘ir audio ishlari uchun bitta umumiy slot: qo‘shiq topish, to‘liq M4A,
  video audiosi bir vaqtda ishlamaydi. Oddiy video oqimlari bu slotni kutmaydi.
- `MUSIC_ENABLED=true`: shaxsiy chatdagi post/Reel videolari ostida
  `🎵 Find music` va `🎧 Video audiosi` tugmalari chiqadi. Alohida `/audio`
  rejimi yo‘q. ShazamIO bepul norasmiy xizmatdan
  foydalanadi, API kaliti va pullik fallback yo‘q. `MUSIC_CONCURRENCY=1`
  va standart `MUSIC_REQUESTS_PER_MINUTE=3` yuklamani cheklaydi. Daqiqalik
  limit admin paneldagi «Qo‘shiq qidirish limiti» orqali 1–10 oralig‘ida
  restartsiz o‘zgartiriladi. «Audio yuklash limiti» (1–30), «Parallel audio
  foydalanuvchilari» (1–4), «Parallel YouTube tayyorlash» (1–4), «Parallel
  audio ishlov berish» (1–4) va «Audio navbati hajmi» (0–100) ham shu panelda.
  Standart navbat 10 ta foydalanuvchini avtomatik kutadi; kutish chegaralangan.
  Qidirish va bevosita audio tugmalarining daqiqalik hisobi alohida.
  256 MiB hosting uchun og‘ir audio slotini 1 qoldiring. `requirements.txt`dagi
  Aiogram/aiohttp pinlarini saqlang: server solishtiruvida 3.30 model importlari
  3.28 ga qaraganda taxminan 54 MiB ko‘proq PSS ishlatgan. Cgroup yashirilganda
  admission butun jarayon daraxtining RSS’ini va 16 MiB xavfsizlik zaxirasini
  hisoblaydi. Ishlayotgan source/fingerprint va FFmpeg worker’lari umumiy
  xotira kuzatuvida cheklanadi. Standart `MUSIC_FULL_VERIFY_IDENTITY=false`
  tezkor rejimi tanilgan qo‘shiq uchun qayta Shazam tekshiruvi qilmaydi.
  `true` qilinsa, ikki fingerprint bitta HTTP client’da navbat bilan yuboriladi.
  Shazam 429 qaytarsa, ko‘pi bilan bitta qisqa qayta urinish bor.
  U ham rad etilsa, xizmat 30 soniyadan bir soatgacha `Retry-After` kutadi;
  qat’iy rejimda shu vaqtda yangi YouTube yuklashi boshlanmaydi. Tezkor rejim
  va tasdiqlangan kesh bu cheklovga bog‘lanmaydi.
  Telegram’ga yuklash
  bu slotni band qilmaydi. Qisqa audioning
  fingerprint’i Shazam’ga yuboriladi; vaqtinchalik fayllar o‘chiriladi.
  Qidirish vazifasi process ichida, tasdiqlangan natija va audio `file_id` keshi
  esa TTL davomida Postgres’da saqlanadi. Restartda uzilgan ish uchun tugmani
  qayta bosing; tugagan ish natijasi qayta ishlatiladi. Startup yangi
  `mediahub_audio_result_cache` jadvalini avtomatik yaratadi; alohida migratsiya
  buyrug‘i yoki servis kerak emas. RAM keshi tez yo‘l bo‘lib qoladi.
  Telegram kechikkan callback tasdig‘ini eskirgan deb rad etsa, tekshirilgan
  shaxsiy chat/karta so‘rovi bajariladi; foydalanuvchi va karta nazorati saqlanadi.
  Python 3.13 uchun `audioop-lts` moslik paketi requirements orqali avtomatik
  o‘rnatiladi; serverdagi Python versiyasini almashtirish talab qilinmaydi.
- `MUSIC_FULL_ENABLED=true`: `Find music` aniqlangan qo‘shiq M4A’sini darhol
  yuboradi; qo‘shimcha natija kartasi yoki Shazam tugmasi yo‘q. Apple katalogi
  talab qilinmaydi. `Video audiosi` bot avatari va avtomatik `@username` oladi.
  Public YouTube, nom/ijrochi va mavjud davomiylik mosligi, 60–600 soniya /
  24 MiB limit, bitta parallel tayyorlash. M4A/AAC qayta kodlanmaydi;
  ichki username yozilgach, butun audio bitta o‘qishda dekodlanadi.
  Qo‘shimcha tanish so‘rovi va WAV namuna faqat ixtiyoriy qat’iy rejimda bor.
  Tezkor rejim aynan bitta studiya nashrini kafolatlamaydi. YouTube qidirish
  va birinchi yuklash ham bitta qisqa workerda bajariladi. Qo‘shimcha JS runtime o‘chiq;
  256 MiB tarifda katta JS jarayoni ishga tushmaydi. Cookie, pullik API va
  proxy kerak emas. Hudud/IP cheklovida xavfsiz xato qaytariladi.
- `STORY_ANONYMOUS_PROVIDER=storysaver`: public story rasm/video barcha
  foydalanuvchilar uchun akkauntsiz olinadi. Chrome, yangi paket yoki API kaliti
  kerak emas. Username StorySaver’ga yuboriladi; bepul web interfeysining
  ishlashi kafolatlanmaydi. 15 soniyalik so‘rov chegarasi, ikki parallel metadata
  so‘rovi, bitta profilga single-flight va 30 soniya/2 MiB umumiy kesh mavjud.
  Rate-limit bo‘lsa qayta urinish to‘foni o‘rniga vaqtinchalik xabar qaytariladi.
  Cookie ishlatish hozir o‘chiq: `INSTAGRAM_COOKIES_FILE=` va
  `INSTAGRAM_STORY_COOKIES_ENABLED=false`. Eski story cookie yo‘li faqat
  alohida yoqilganda adminlarga tegishli; Reel va postlar doim cookiesiz ishlaydi.
- Kutilmagan texnik xatolar yagona `ADMIN_IDS` hisobiga yuboriladi. O‘chirilgan
  yoki olinmaydigan media uchun faqat foydalanuvchiga javob beriladi. Bir nechta admin bo‘lsa,
  `ERROR_NOTIFY_CHAT_ID` bilan bitta oluvchini belgilang. Xabarlar maxfiy
  URL yoki tokenlarni o‘z ichiga olmaydi; takroriy xabarlar cheklangan.
- `.runtime/`dagi process lock bir botning ikkinchi nusxasini to‘xtatadi.
  Keskin uzilish keyingi startda aniqlanadi va egasiga bildiriladi.
- HTTPS yoqilgan, HTTP keshi o‘chirilgan bo‘lsin. Webhook maxfiy kalitini
  saqlang va Telegram update’larini tashlab yubormang.

Site environment qiymatlari `.env`dan ustun keladi. `DATABASE_URL`, `FFMPEG_BINARY` va portni
ikkala joyda bir xil saqlang. Serverga qo‘shimcha bot nusxasini ishga
tushirmang; `--workers 2`, `--reload` yoki polling ishlatmang.

`/dark-chat` boshqa Site tomonidan boshqariladi; MediaHub sozlamalarini
o‘zgartirganda unga tegmang.

## 3. Keyingi deploylar

Serverdagi maxfiy `.env.deploy`:

```env
ALWAYSDATA_API_TOKEN=your_existing_api_token
ALWAYSDATA_ACCOUNT=zubayr
ALWAYSDATA_SITE_ID=1072305
```

Faylga faqat egasi kira olsin (`chmod 600 .env.deploy`); Git’ga qo‘shmang.
`ALWAYSDATA_SITE_ID` eski `ALWAYSDATA_SERVICE_ID`dan ustun keladi. Shu sabab
eski GitHub Service ID siri Site’ni tanlashga xalaqit bermaydi. Site ID
berilmagan eski o‘rnatishlarda Service restart yo‘li ham qo‘llanadi.

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.restart_service --check
bash deploy.sh
```

GitHub Actions uchun SSH sirlari saqlanadi. API sozlamalari `.env.deploy`dan
yoki `ALWAYSDATA_API_TOKEN`, `ALWAYSDATA_ACCOUNT`, `ALWAYSDATA_SITE_ID`
repository secrets orqali olinadi. Bo‘sh optional secrets fayldagi
qiymatlarni bekor qilmaydi. Script aniq webhook Site ekanini tekshiradi,
API orqali restart qiladi va yangi revision bilan health tekshiruvini kutadi.

AlwaysData API orqali alohida deploy qilinadigan commit xabarida `[api deploy]`
belgisi ishlatiladi. GitHub’dagi to‘liq testlar, jumladan ajratilgan PostgreSQL
tekshiruvlari bajariladi; avtomatik SSH deploy takroran ishga tushmaydi.
API deploy testlar muvaffaqiyatli tugagach aniq commit SHA bilan bajariladi.

## 4. Tekshirish va xarajatlar

Server faqat `requirements.txt`dagi runtime paketlarini o‘rnatadi. Mahalliy
testlar va CI uchun `python -m pip install -r requirements-dev.txt` ishlating;
`pytest` paketlari serverdagi bot ishlashi uchun kerak emas. Qo‘shiq fingerprint’i
bevosita `shazamio-core` orqali olinadi; katta `shazamio`, NumPy va pydub
paketlari talab qilinmaydi. Deploy pip yuklash keshi va oldindan kompilyatsiya
qilingan bytecode yaratmaydi; ish vaqtida kerakli bytecode qayta yaratilishi mumkin.

```bash
.venv/bin/python -m app.check_runtime
.venv/bin/python -m app.check_webhook
```

Ikkinchi buyruq HTTPS `/health` va Telegram `getWebhookInfo`ni faqat o‘qiydi;
xabar yubormaydi. `/live` HTTP jarayonni, `/health` esa bazani va workerlarni
tekshiradi. Bu tekshiruv real Instagram mediasini Telegram’ga yuborishni
tasdiqlamaydi; uni alohida bot orqali sinash kerak.

Baza va hisoblash mavjud AlwaysData hisobi resurslaridan foydalanadi. Free
tarifning disk, RAM va CPU chegaralari saqlanadi; joy tugashi yoki yuklama
oshishi pullik tarif talab qilishi mumkin. MediaHub video baytlarini bazaga
saqlamaydi, ammo `/audio` va `Find music` uchun vaqtinchalik disk joyi kerak.

### Audio vositasi va disk joyi

`.env` va Site environment ichida `FFMPEG_BINARY=bundled` bo‘lsin.
`imageio-ffmpeg==0.6.0` platform wheel’i FFmpeg bajaruvchi faylini olib keladi;
alohida `ffmpeg` va `ffprobe` o‘rnatish jonli bot uchun kerak emas.
Paketning faqat Python kodidan iborat wheel’i yetmaydi. Binary yo‘q bo‘lsa,
mos platform wheel’ini qayta o‘rnating:

```bash
.venv/bin/python -m pip install --force-reinstall --only-binary=:all: --no-cache-dir imageio-ffmpeg==0.6.0
```

`bundled` rejimi PATH, Conda yoki `IMAGEIO_FFMPEG_EXE` orqali tashqi
FFmpeg’ga yashirin qaytmaydi. Boshqa nusxa kerak bo‘lsa, `FFMPEG_BINARY`ga
uning to‘liq yo‘lini bering. Eski qo‘lda o‘rnatilgan nusxani o‘chirishdan oldin
yangi sozlama bilan audio ajratishni sinang va boshqa dastur uni
ishlatmayotganini tekshiring. Bazaning zaxira nusxalari va boshqa Site
ma’lumotlarini tozalashga qo‘shmang.

## Ko‘chirish tekshiruvi — 2026-10-21

14 ta jadval, 7 ta foydalanuvchi va 80 ta tarix yozuvi ko‘chirildi. Jadvallarning
satrlar soni va SHA-256 mazmuni, sequence qiymatlari tengligi tekshirildi;
`mediahub_enqueue_download` funksiyasi ham tiklandi. SSL ulanishi, jonli health
va webhook tekshiruvlari o‘tdi. Qabul qilish, faol ish limiti va to‘la navbat
sinovi bitta transaction ichida bajarilib, rollback qilindi; test yozuvi qolmadi.

Zaxira nusxasi serverda, Git katalogidan tashqaridagi maxfiy
`/home/zubayr/.mediahub-db-migration-20261021/` katalogida:
`mediahub-tables.dump`, `functions.sql`, ikkala manifest va oldingi sozlamalar.
Eski Supabase bazasi o‘chirilmagan. Yangi baza yozuv qabul qilganidan keyin
eski ulanishga shunchaki qaytish yangi ma’lumotlarni chetda qoldiradi; bunday
qaytishdan oldin ikkala nusxani zaxiralab, yozuvlarni moslashtirish kerak.

Rasmiy manbalar: [User program](https://help.alwaysdata.com/en/docs/web-hosting/sites/http-servers/user-program/),
[Site API](https://api.alwaysdata.com/v1/site/doc/),
[PostgreSQL ulanishi](https://help.alwaysdata.com/en/docs/technical-specifications/login-details/).

## Botning idle sozlamasi

Webhook botda birinchi tugma bosilganda sovuq start kutmasligi uchun Site
`max_idle_time=0` ishlatiladi. Standart `1800` saytni 30 daqiqa so‘rovsiz
turgach to‘xtatadi. Nol qiymat bu idle stopni o‘chiradi; tashqi nosozlikda
restart kafolatini bermaydi. Kutayotgan jarayon RAM’da qoladi; pullik service
yoki boshqa tarif yoqilmaydi. [AlwaysData idle hujjati](https://help.alwaysdata.com/en/docs/web-hosting/sites/misc/).
