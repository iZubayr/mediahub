# MediaHub'ni AlwaysData'ga joylashtirish (Supabase Postgres bilan, Redis'siz)

AlwaysData Free/Shared tarifida Redis'ni SSH orqali compile qilish RAM
yetishmasligi tufayli barqaror ishlamaydi (`ld terminated with signal 9`
xatosi shundan). Shu sababli bu versiyada Redis butunlay olib tashlangan va
o'rniga siz allaqachon ishlatayotgan **Supabase Postgres** ishlatiladi:

- Navbat (queue) — `mediahub_jobs` jadvali, `SELECT ... FOR UPDATE SKIP LOCKED`
  orqali (Postgres'dagi standart, ishonchli job-queue patterni).
- Rate limit va foydalanuvchi limitlari — `mediahub_rate_minute`,
  `mediahub_rate_daily`, `mediahub_active_jobs` jadvallari.
- Jadvallar birinchi ishga tushishda avtomatik yaratiladi (`app/db.py`).

Hech qanday qo'shimcha compile, Service yoki Redis kerak emas — faqat ikkita
narsa kerak: **Webhook (Site)** va **Worker (Service)**, ikkalasi ham bitta
Supabase bazasiga ulanadi.

## 1. Supabase tayyorlash

1. Supabase loyihangiz Dashboard > **Project Settings > Database** ga o'ting.
2. **Connection string** bo'limidan **Session pooler** (yoki Transaction
   pooler) manzilini oling — bu manzil `pgbouncer` orqali ishlaydi va ko'p
   qisqa muddatli ulanishlar (bizning holatimizda ideal) uchun mos.
3. Format taxminan shunday bo'ladi:
   ```
   postgresql://postgres.xxxxxxxx:PAROL@aws-0-region.pooler.supabase.com:6543/postgres
   ```
4. Parolni URL-encode qiling agar maxsus belgilar bo'lsa (`@`, `#`, va h.k.).

## 2. Fayllarni serverga yuklash

```bash
cd /home/zubayr
git clone git@github.com:iZubayr/mediahub.git
cd mediahub
```

## 3. Python environment

Dashboard'da **Environment > Python** bo'limidan versiyani 3.12 qiling.

```bash
cd /home/zubayr/mediahub
python -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --pre -r requirements.txt
mkdir -p tmp
chmod 700 tmp
```

`requirements.txt` yt-dlp bilan birga `curl_cffi`ni ham o'rnatadi. Bu
**majburiy**: Instagram'ning hozirgi yt-dlp extractori brauzer/TLS
impersonation ishlatadi. Usiz public post brauzerda ochiq bo'lsa ham serverda
`Instagram sent an empty media response` xatosi chiqishi mumkin. Deploy script
buni virtual muhitning o'zida avtomatik tekshiradi.

Instagram extractor tez-tez o'zgaradigan tashqi API'ga bog'liq bo'lgani uchun
bot `yt-dlp`ning **nightly** relizidan foydalanadi. Bu upstream tavsiya qilgan
kanal bo'lib, Instagram'ga oid tuzatishlar stable relizni kutmasdan keladi.

### 3.1. FFmpeg/ffprobe: video tekshiruvi xatosi

`Video tekshiruvi ishga tushmadi` xabari Python paketlarini emas, tashqi
`ffmpeg` yoki `ffprobe` dasturini ishga tushirishni bildiradi: dastur yo‘q,
yo‘li noto‘g‘ri, bajarish ruxsati yo‘q yoki serverga mos bo‘lmagan build.
**`pip install -r requirements.txt` bu dasturlarni o‘rnatmaydi.**
`ffmpeg-python` kabi Python paketlarini o‘rnatish ham buning o‘rnini bosmaydi.
AlwaysData Public Cloud’da FFmpeg odatda oldindan o‘rnatilmaydi
([rasmiy yo‘riqnoma](https://help.alwaysdata.com/en/development/guides/ffmpeg/)).

Yangi kodni serverga ko‘chirgach, bot ishlaydigan katalog va virtual muhitda:

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.check_video_tools
```

Buyruq `.env`dagi `FFMPEG_BINARY`/`FFPROBE_BINARY` va PATH’ni ko‘rsatadi,
ikkala dasturni ishga tushiradi, `TEMP_DIR` ichida qisqa sinov videosini
yaratib, botning haqiqiy H.264 Baseline/AAC-LC aylantirish va to‘liq dekodlash
oqimidan o‘tkazadi. Token/cookie chiqarmaydi, tarmoqqa yoki bazaga ulanmaydi.
Vaqtinchalik sinov fayllarini o‘zi tozalaydi. Oxirida `OK: ffmpeg + ffprobe...`
va exit code `0` chiqsa, qayta o‘rnatish kerak emas.

`NOT FOUND` chiqsa, avval mavjud dastur yo‘lini tekshiring:

```bash
command -v ffmpeg
command -v ffprobe
```

Ikkalasi topilsa, quyidagi `.env` misoliga o‘sha **to‘liq yo‘llarni** yozing.
Topilmasa, AlwaysData’da `sudo` talab qilmaydigan o‘rnatish kerak. Quyidagi
buyruqlar **Linux x86_64** uchun FFmpeg 9.0 release branch’ining GPL buildini
foydalanuvchi katalogiga o‘rnatadi. Build manbasi
[FFmpeg yuklash sahifasi](https://ffmpeg.org/download.html) ko‘rsatgan
[BtbN](https://github.com/BtbN/FFmpeg-Builds). Unga glibc 2.28+ va Linux 4.18+
kerak. `lgpl` varianti mos emas: unda kerakli `libx264` yo‘q.

```bash
# Faqat mavjud FFmpeg yo‘q bo‘lsa bajaring.
(
set -eu
test "$(uname -m)" = x86_64 || { echo 'Bu build faqat x86_64 uchun'; exit 1; }
mkdir -p "$HOME/ffmpeg"
cd "$HOME/ffmpeg"
archive=ffmpeg-n9.0-latest-linux64-gpl-9.0.tar.xz
base=https://github.com/BtbN/FFmpeg-Builds/releases/download/latest
curl -fL --retry 3 --connect-timeout 15 --max-time 600 "$base/$archive" -o "$archive"
curl -fL --retry 3 --connect-timeout 15 --max-time 60 "$base/checksums.sha256" -o checksums.sha256
grep -F "  $archive" checksums.sha256 > selected.sha256
sha256sum -c selected.sha256
# Botga faqat shu ikki dastur kerak; ffplay va hujjatlar disk kvotasini sarflaydi.
tar -xJf "$archive" --strip-components=1 --wildcards '*/bin/ffmpeg' '*/bin/ffprobe'
chmod +x bin/ffmpeg bin/ffprobe
bin/ffmpeg -version
bin/ffprobe -version
rm -- "$archive" checksums.sha256 selected.sha256
)
```

SHA256 tekshiruvi o‘tmasa, arxivni ochmang; yuklash vaqtida yangi build
chiqqan bo‘lishi mumkin, qayta yuklab tekshiring. Disk kvotasida arxiv va
ochilgan dasturlar uchun yetarli bo‘sh joy bo‘lishi kerak. Bu buyruqlar
`.env`ni o‘zgartirmaydi va botni qayta ishga tushirmaydi.

`.env`ni fayl tahrirlagichida oching:

```bash
nano /home/zubayr/mediahub/.env
```

`/home/zubayr/mediahub/.env`da quyidagi kalitlarni **yangilang** (ikkinchi
nusxasini qo‘shmang; account nomingiz boshqa bo‘lsa yo‘lni moslang):

```env
FFMPEG_BINARY=/home/zubayr/ffmpeg/bin/ffmpeg
FFPROBE_BINARY=/home/zubayr/ffmpeg/bin/ffprobe
VIDEO_PROCESSING_TIMEOUT_SECONDS=180
TEMP_DIR=/home/zubayr/mediahub/tmp
VIDEO_MAX_RESOLUTION=1080
VIDEO_CRF=18
VIDEO_PRESET=fast
```

Nano’da **Ctrl+O**, **Enter**, keyin **Ctrl+X** bilan saqlang va chiqing.
Yuqoridagi `KEY=value` qatorlarini oddiy terminalga yozish `.env` faylini
o‘zgartirmaydi; `export` ham restart qilingan AlwaysData Service sozlamasini
doimiy saqlamaydi. Shu sabab qiymatlar aynan faylga yozilishi kerak.

Bu sifat sozlamalari koddagi standart qiymatlar hamdir: `.env`ga kiritilmasa
ham qo‘llanadi. 1080p manba o‘lchami saqlanadi, past o‘lchamli video sun’iy
kattalashtirilmaydi. Eski telefonda Full HD ishlamasa
`VIDEO_MAX_RESOLUTION=720` qiling. Qayta kodlash ko‘proq vaqt olishi mumkin;
server CPU limiti va `VIDEO_PROCESSING_TIMEOUT_SECONDS`ni hisobga oling.

Yana `.venv/bin/python -m app.check_video_tools` ni bajaring. Tekshiruvdan
o‘tgach, **Advanced > Services** orqali `mediahub` standalone service’ni
(webhook rejimida worker service’ni) restart qiling. SSH va Service muhiti
farq qilishi mumkin; shu sabab `.bashrc`dagi PATH o‘rniga `.env`da to‘liq
yo‘llar ishlatiladi. Service working directory’si ham
`/home/zubayr/mediahub` bo‘lsin. SSH tekshiruvi Service’dagi natijani
kafolatlamaydi; restartdan keyin bitta video havolasi bilan tekshiring.

`deploy.sh` ham endi restartdan oldin shu to‘liq tekshiruvni bajaradi.
Python uchun `ModuleNotFoundError` chiqsa yoki Python bog‘liqliklari
yetishmasa, o‘shandagina mavjud `.venv` ichida
`.venv/bin/python -m pip install --pre -r requirements.txt` kerak bo‘ladi;
virtual muhitni o‘chirib qayta yaratish shart emas.

### 3.2. Arxiv ochishda `Disk quota exceeded` chiqsa

Bu disk kvotasi to‘lganini bildiradi, Python paketlari xatosi emas. Agar
avvalgi to‘liq arxiv ochish buyrug‘i `bin/ffplay` yoki hujjatlarda to‘xtagan
bo‘lsa, `ffmpeg`/`ffprobe` allaqachon to‘liq ochilgan bo‘lishi mumkin.
`set -e` sabab oldingi buyruqning yakuniy arxiv tozalashi bajarilmagan.
Quyidagi tiklash buyrug‘i aynan yuqoridagi o‘rnatish katalogi uchun:

```bash
(
set -eu
cd /home/zubayr/ffmpeg
# Faqat botga kerak bo‘lmagan, shu arxivdan ochilgan player olib tashlanadi.
rm -f -- bin/ffplay
if ! (bin/ffmpeg -version >/dev/null 2>&1 && bin/ffprobe -version >/dev/null 2>&1); then
    # Zarur dastur ham chala qolgan bo‘lsa, mavjud arxivni tekshirib tiklaymiz.
    sha256sum -c selected.sha256
    tar -xJf ffmpeg-n9.0-latest-linux64-gpl-9.0.tar.xz \
        --strip-components=1 --wildcards '*/bin/ffmpeg' '*/bin/ffprobe'
fi
chmod +x bin/ffmpeg bin/ffprobe
bin/ffmpeg -version
bin/ffprobe -version
# Ikkala dastur ishlagandan keyingina yuklangan arxiv o‘chiriladi.
rm -f -- ffmpeg-n9.0-latest-linux64-gpl-9.0.tar.xz checksums.sha256 selected.sha256
echo 'OK: FFmpeg va ffprobe ishladi; yuklangan arxiv tozalandi.'
)
```

Bu `.env`, cookie, baza yoki bot kodini o‘chirmaydi. Disk xatosi takrorlansa,
hisob kvotasida joy bo‘shating yoki kvotani oshiring; kerakli loyiha fayllarini
tasodifiy o‘chirmang. Dasturlardan tashqari video yuklash va konvertatsiya
uchun ham bo‘sh joy kerak — bir paytda manba va tayyor fayl saqlanadi.
Keyin 3.1-bo‘limdagidek `.env`ni **fayl sifatida** tahrirlang,
`python -m app.check_video_tools` bilan tekshiring va Service’ni restart qiling.

### 3.3. `SIGKILL` va Telegram’da qolib ketgan yuklash xabari

`uncaught signal SIGKILL` — jarayon tashqaridan majburan to‘xtatilgan.
Bu `requirements` xatosi yoki oddiy FFmpeg timeout emas. RAM limiti ehtimoliy
sabab, ammo shu logning o‘zi OOM’ni isbotlamaydi; AlwaysData panelidagi RAM
limiti, foydalanish grafigi va processlarni tekshiring. Account’da boshqa
xizmatlar ham xotira ishlatishi mumkin. Service to‘xtasa AlwaysData uni
[avtomatik qayta ishga tushiradi](https://help.alwaysdata.com/en/docs/web-hosting/services/).

Yangi kodni serverga ko‘chiring, keyin `.env` faylini ochib quyidagilarni
yangilang (terminalga oddiy `KEY=value` yozish yetarli emas):

```env
WORKER_CONCURRENCY=1
VIDEO_THREADS=1
VIDEO_LOW_MEMORY=true
STUCK_JOB_TIMEOUT_SECONDS=120
VIDEO_MAX_RESOLUTION=1080
VIDEO_CRF=18
VIDEO_PRESET=fast
```

FFmpeg’ning dekoderi, filtrlari, encoderi va tekshirish bosqichlari cheklangan;
x264 lookahead buferi o‘chirilgan. Bu sifat uchun tanlangan 1080p/CRF 18’ni
saqlab, RAM sarfini kamaytiradi. Faqat FFmpeg’ning mahalliy Windows sinovida
eng yuqori xotira 306.9 → 105.7 MiB bo‘ldi; bu Linux yoki butun account
uchun o‘lchov emas. RAM baribir yetmasa `VIDEO_MAX_RESOLUTION=720` ni sinash
yoki hisob RAM imkoniyatini oshirish kerak bo‘lishi mumkin.

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.check_video_tools
```

`OK` bo‘lgach **Advanced > Services** orqali restart qiling. Logda
`runtime_settings workers=1 video_threads=1 low_memory=True` ko‘rinishi kerak.
`video_download_finished`, `video_prepare_started`, `video_tool_started/finished`,
`video_upload_started/finished` bosqichlari qayerda to‘xtaganini ko‘rsatadi.

Endi har bir ish avval Postgres’da saqlanadi. Worker 20 soniyada heartbeat
yozadi. 120 soniya heartbeat bo‘lmasa, har 30 soniyalik tekshiruv uni uzilgan
deb belgilaydi; keyingi bo‘sh worker eski statusni xato xabariga almashtiradi.
Xabarni ko‘rsatish vaqti worker bandligi hamda Telegram/baza mavjudligiga ham
bog‘liq. Uzilgan media avtomatik qayta yuklanmaydi: bu dublikat va takroriy
OOM aylanishidan saqlaydi. Foydalanuvchi kerakli havolani qayta yuboradi.

**Eski versiya cheklovi:** navbatga yozilmagan fast-path ishida chat/status
ID’si yo‘qolgan bo‘lsa, eski “Yuklanmoqda” xabarini avtomatik topib bo‘lmaydi.
Yangi kod o‘sha ishlarning eskirgan limit slotlarini bo‘shatadi, lekin eski
so‘rovni davom ettira olmaydi. Yangilashdan keyin havolani qayta yuboring.

## 4. `.env` sozlamalari

```env
TELEGRAM_BOT_TOKEN=YANGI_TOKEN_BOTFATHERDAN
DATABASE_URL=postgresql://postgres.xxxxxxxx:PAROL@aws-0-region.pooler.supabase.com:6543/postgres

PUBLIC_BASE_URL=https://zubayr.alwaysdata.net
WEBHOOK_PATH=/telegram/webhook
TELEGRAM_WEBHOOK_SECRET=kamida-16-belgili-tasodifiy-string
WEBHOOK_HOST=0.0.0.0
WEBHOOK_PORT=8080

MAX_QUEUE_SIZE=500
WORKER_CONCURRENCY=1
POLL_INTERVAL_SECONDS=1.5
STUCK_JOB_TIMEOUT_SECONDS=120

REQUESTS_PER_MINUTE=10
MAX_ACTIVE_JOBS_PER_USER=2
DAILY_DOWNLOAD_LIMIT=100

MAX_MEDIA_SIZE_MB=50
DOWNLOAD_TIMEOUT_SECONDS=120
UPLOAD_TIMEOUT_SECONDS=180
RETRY_ATTEMPTS=2
TEMP_DIR=/home/zubayr/mediahub/tmp
FFMPEG_BINARY=/home/zubayr/ffmpeg/bin/ffmpeg
FFPROBE_BINARY=/home/zubayr/ffmpeg/bin/ffprobe
VIDEO_PROCESSING_TIMEOUT_SECONDS=180

# Admin story yuklashi uchun kerak; ayrim public havolalarda ham ishlatiladi.
# Netscape formatidagi cookie faylini git project ichida EMAS, private joyda saqlang.
INSTAGRAM_COOKIES_FILE=/home/zubayr/.secrets/mediahub-instagram-cookies.txt

ADMIN_IDS=your_numeric_telegram_id
```

**Story yuklash faqat `ADMIN_IDS`dagi foydalanuvchilar uchun.** Admin paneldagi
**📷 Story yuklash** yoki `/story` cookie holati va havola yo‘riqnomasini
ko‘rsatadi. Amaldagi Instagram cookie sessiyasi kerak; cookie hisobiga
ko‘rinmaydigan, o‘chirilgan yoki muddati tugagan story yuklanmaydi. Oddiy
foydalanuvchilarning story so‘rovlari rad etiladi.

Cookie sozlanmasa public post/Reel/carousel anonim yuklanadi. Ayrim public
havolalarda Instagram login talab qilishi mumkin. `INSTAGRAM_COOKIES_FILE`ni
**alohida bot akkaunti**ning Netscape-format cookie fayliga sozlang (shaxsiy
asosiy akkauntingiz emas):

```bash
mkdir -p /home/zubayr/.secrets
chmod 700 /home/zubayr/.secrets
# cookie faylini SSH/SFTP orqali shu joyga yuklang
chmod 600 /home/zubayr/.secrets/mediahub-instagram-cookies.txt
```

Cookie faylini GitHub, `.env` qiymati yoki chatga yubormang. Instagram bunday
sessiyani vaqt o'tib bekor qilishi mumkin; shunda faylni yangilash kerak bo'ladi.

Majburiy obuna kanallari endi `.env`da emas — bot ishga tushgach, Telegram'da
o'zingizga (admin sifatida) yozing:

```
/addchannel @your_channel_username
```

yoki yopiq kanal uchun uning `-100...` bilan boshlanuvchi ID'sini yuboring.
Kanalni qo'shishdan oldin **botni o'sha kanalga admin qilib qo'shing** —
bot buni tekshiradi va admin bo'lmasa xato qaytaradi (shu bilan keyinchalik
"hamma foydalanuvchi bloklanib qoladi" degan holatning oldi olinadi).

Boshqa buyruqlar:
- `/channels` — hozirgi ro'yxatni ko'rish
- `/removechannel N` — `/channels` ro'yxatidagi N-raqamli kanalni o'chirish

`ADMIN_IDS`ni bilish uchun Telegram'da @userinfobot'ga yozing — u sizga raqamli ID'ingizni beradi.

```bash
chmod 600 /home/zubayr/mediahub/.env
```

**Muhim:** yuqoridagi token bir marta chatda ochiq yozilgan edi — uni
BotFather'da (`/revoke` yoki yangi token so'rash) albatta almashtiring, keyin
faqat shu `.env` faylida saqlang.

`WORKER_CONCURRENCY=1` — RAM cheklangan hosting uchun boshlang‘ich qiymat.
Navbatdagi so‘rovlar saqlanadi; parallelizmni faqat haqiqiy RAM/CPU
iste’moli o‘lchangandan keyin oshiring.
Agar Supabase bazasida ulanish limitiga tegib qolsangiz (Free tarifda odatda
~60 ulanish), buni pasaytiring yoki pooler manzilini albatta ishlatganingizga
ishonch hosil qiling.

## 5. Botni ishga tushirish — ikkita variant

### Variant A: Bitta Service (tavsiya etiladi)

Bu — eng barqaror variant. Webhook uchun alohida Site kerak emas, faqat
**bitta** Service — bot ham xabar qabul qiladi (polling orqali), ham
media yuklaydi, bittasi ichida.

Dashboard > **Advanced > Services > Add a service**:

- Name: `mediahub`
- Command:
  ```
  /home/zubayr/mediahub/.venv/bin/python -m app.standalone
  ```
- Working directory: `/home/zubayr/mediahub`

Bu bilan Site umuman kerak emas — agar avval Site sozlagan bo'lsangiz,
uni o'chirib qo'yishingiz mumkin (Dashboard > Web > Sites > o'chirish).

**Nega bu tavsiya etiladi:** AlwaysData'da Site (HTTP orqali ishlaydigan,
webhook uchun kerak bo'lgan process) ba'zan kutilmagan tarzda to'xtab
qolishi yoki qayta ishga tushmasdan qolib ketishi kuzatilgan — bu holda
webhook orqali kelgan Telegram xabarlari umuman qabul qilinmay qoladi, va
buni faqat qo'lda tekshirib bilib olish mumkin. Service turi esa
AlwaysData tomonidan avtomatik qayta ishga tushiriladi, va polling
rejimida bot Telegram serveriga o'zi ulanib turadi — HTTP orqali tashqi
so'rov qabul qilish shart emas.

**Farqi:** polling'da xabarlar bir necha soniya kechikish bilan kelishi
mumkin (webhook'dagi kabi zudlik bilan emas), lekin oddiy foydalanish
uchun bu sezilarli emas.

### Variant B: Webhook (Site + Service alohida)

Agar baribir webhook rejimini xohlasangiz:

Dashboard > **Web > Sites > Add a site**:

- Address: `zubayr.alwaysdata.net`
- Type: `User program`
- Command:
  ```
  /home/zubayr/mediahub/.venv/bin/uvicorn app.webhook:app --host $IP --port $PORT
  ```
- Working directory: `/home/zubayr/mediahub`

`$IP` va `$PORT`ni AlwaysData avtomatik beradi, o'zgartirmang.

Dashboard > **Advanced > Services > Add a service**:

- Name: `mediahub-worker`
- Command:
  ```
  /home/zubayr/mediahub/.venv/bin/python -m app.worker
  ```
- Working directory: `/home/zubayr/mediahub`

## 6. Tekshirish

SSH orqali baza ulanishini tekshiring:

```bash
cd /home/zubayr/mediahub
. .venv/bin/activate
python -c "
import asyncio
from app.config import Settings

async def check():
    import asyncpg
    settings = Settings()
    conn = await asyncpg.connect(settings.database_url)
    print(await conn.fetchval('SELECT 1'))
    await conn.close()

asyncio.run(check())
"
```

`1` chiqsa — ulanish ishlayapti.

Keyin:
- **Variant A (standalone)** — Dashboard > **Advanced > Processes >
  Services** bo'limidan `mediahub` holatini kuzating (loglarida
  `database_pool_ready` va aiogram polling xabarlari ko'rinishi kerak).
- **Variant B (webhook)** — `https://zubayr.alwaysdata.net/health`
  javobida `"database": "ok"` va `"mode": "webhook"` chiqishi kerak;
  `mediahub-worker` Service holatini alohida kuzating.
- Ikkalasida ham: Telegram'da botga `/start`, so'ng public Instagram Reel
  havolasini yuboring.

## 7. 100 kishilik yuklama haqida eslatma

- Navbat va limitlar endi Redis emas, Supabase orqali ishlaydi — bu biroz
  sekinroq (har so'rov tarmoq orqali Supabase'ga boradi), lekin AlwaysData
  Free/Shared'da ancha barqaror, chunki hech narsa compile qilinmaydi va
  RAM'ga bog'liq emas.
- Agar keyinchalik yuklama sezilarli oshsa (masalan minglab foydalanuvchi),
  o'shanda alohida VPS'ga o'tib, haqiqiy Redis qo'shish mantiqan to'g'ri
  bo'ladi — lekin 100 kishi uchun bu arxitektura yetarli.
- `STUCK_JOB_TIMEOUT_SECONDS` — agar worker ishlab turgan paytda qulab tushsa
  yoki qayta ishga tushsa, "processing" holatida qolib ketgan joblar shu
  heartbeat kelmagan muddatdan keyin uzilgan deb belgilanadi va foydalanuvchiga
  xabar beriladi. Video avtomatik qayta yuborilmaydi.

## 8. Ehtimoliy xatolar

- Video yuborish uchun `ffmpeg` va `ffprobe` serverda o‘rnatilgan bo‘lishi
  kerak. `.venv/bin/python -m app.check_video_tools` bilan tekshiring; PATH’da
  bo‘lmasa `.env` da `FFMPEG_BINARY` va `FFPROBE_BINARY` ni to‘liq yo‘lga
  sozlang. O‘rnatish: yuqoridagi **3.1-bo‘lim**.
- Story uchun Netscape cookie faylini serverning maxfiy katalogiga joylang,
  `.env` da `INSTAGRAM_COOKIES_FILE` ni o‘sha serverdagi yo‘lga sozlang.
  Mahalliy Windows yo‘li serverda ishlamaydi. Cookie faylini Git’ga qo‘shmang.
  Admin `/story` bilan fayl/sessiya holatini tekshirishi mumkin. Cookie
  yangilanganda uni keyingi so‘rov avtomatik qayta o‘qiydi.

- `RuntimeError: DATABASE_URL is not configured` — `.env` fayli topilmayapti
  yoki bo'sh; working directory to'g'riligini tekshiring.
- `too many connections` (Supabase xatosi) — pooler manzilidan
  foydalanayotganingizni tekshiring (`:6543` porti, `:5432` emas), yoki
  `WORKER_CONCURRENCY`ni kamaytiring.
- `ModuleNotFoundError` — `.venv` faollashtirilmagan yoki
  `pip install -r requirements.txt` bajarilmagan.
- `You need to log in` — cookie muddati tugagan yoki hisobga kontent
  ko‘rinmayapti. Cookie faylini yangilang va hisobning kirish ruxsatini tekshiring.
- Worker ishlamayapti — Service loglarini va Supabase bazasidagi
  `mediahub_jobs` jadvalini tekshiring (`SELECT * FROM mediahub_jobs;`).

## Rasmiy hujjatlar

- AlwaysData Python: https://help.alwaysdata.com/en/docs/web-hosting/languages/python/configuration/
- AlwaysData Services: https://help.alwaysdata.com/en/docs/web-hosting/services/
- Supabase Database connection: https://supabase.com/docs/guides/database/connecting-to-postgres
