# MediaHub'ni AlwaysData'ga joylashtirish (Supabase Postgres bilan, Redis'siz)

Bu versiya AlwaysData Free uchun yengil uzatishni ishlatadi:
**Instagram → kichik tarmoq buferlari → Telegram**. Video diskka
saqlanmaydi, to‘liq fayl RAM’da yig‘ilmaydi va FFmpeg ishga tushmaydi.
Bot va worker uchun bitta `app.standalone` Service tavsiya etiladi.

Navbat va limitlar Supabase Postgres’da saqlanadi; Redis kerak emas.
Jadvallar birinchi ishga tushishda avtomatik yaratiladi (`app/db.py`).
Python, extractor va boshqa xizmatlar baribir RAM ishlatadi; bu rejim
hosting limitlariga sig‘ishni kafolatlamaydi.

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
```

`requirements.txt` yt-dlp bilan birga `curl_cffi`ni ham o'rnatadi. Bu
**majburiy**: Instagram'ning hozirgi yt-dlp extractori brauzer/TLS
impersonation ishlatadi. Usiz public post brauzerda ochiq bo'lsa ham serverda
`Instagram sent an empty media response` xatosi chiqishi mumkin. Deploy script
buni virtual muhitning o'zida avtomatik tekshiradi.

Instagram extractor tez-tez o'zgaradigan tashqi API'ga bog'liq bo'lgani uchun
bot `yt-dlp`ning **nightly** relizidan foydalanadi. Bu upstream tavsiya qilgan
kanal bo'lib, Instagram'ga oid tuzatishlar stable relizni kutmasdan keladi.

### 3.1. Mavjud serverni stream rejimiga yangilash

Yangi kodni serverga joylashtiring. Aynan shu o‘zgarish yangi Python
paketini talab qilmaydi: `.venv` yoki `requirements.txt`ni qayta o‘rnatish
shart emas. FFmpeg/ffprobe o‘rnatish va arxivini qayta yuklash ham kerak emas.
`deploy.sh` endi FFmpeg tekshiruvini bajarmaydi.

Serverdagi `.env` faylini oching:

```bash
nano /home/zubayr/mediahub/.env
```

Quyidagi mavjud kalitlarni **almashtiring**, takroriy qator qo‘shmang:

```env
WORKER_CONCURRENCY=1
STUCK_JOB_TIMEOUT_SECONDS=120
DOWNLOAD_TIMEOUT_SECONDS=120
UPLOAD_TIMEOUT_SECONDS=180
```

Nano’da Ctrl+O, Enter, Ctrl+X. Terminalga oddiy `KEY=value` yozish
`.env`ni o‘zgartirmaydi. Token, DATABASE_URL va cookie sozlamalarini saqlang.
Eski `VIDEO_*`, `FFMPEG_BINARY`, `FFPROBE_BINARY` qiymatlari bot yuborishiga
ta’sir qilmaydi; ularni yangilash talab qilinmaydi.

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.check_runtime
.venv/bin/python -m pip check
```

`check_runtime` tarmoqqa ulanmaydi va video yaratmaydi; faqat konfiguratsiyani
tekshiradi. `OK` haqiqiy Telegram/Instagram ulanishini tasdiqlamaydi.
Eski `python -m app.check_video_tools` ham standart holatda stream tekshiruvini
bajaradi. Faqat ataylab `--offline-conversion` berilsa eski FFmpeg sinovi
ishlaydi; AlwaysData’da bunga ehtiyoj yo‘q.

**Advanced > Services** orqali mavjud `mediahub` Service’ni restart qiling.
Working directory `/home/zubayr/mediahub`, buyruq:

```text
/home/zubayr/mediahub/.venv/bin/python -m app.standalone
```

SSH’da ikkinchi `app.standalone` nusxasini ishga tushirmang. Logda:

```text
runtime_settings delivery=stream disk_cache=False transcode=False workers=1 chunk_kib=64 recovery_seconds=120
stream_upload_started ...
stream_upload_completed ...
job_completed ...
```

Logda yangi video uchun `video_prepare_started` yoki `video_tool_started`
chiqsa, eski kod/process ishlayapti. `workers=4` chiqsa, `.env` yoki Service
environment qiymati hali eski. Sozlamani to‘g‘rilab restart qiling.

Botga bitta video havolasini yuboring. Video muvaffaqiyatli yuborilgach
holat xabari avtomatik o‘chadi. Telefonda ijro alohida tekshiriladi:
manba baytlari saqlanadi, kodek o‘zgartirilmaydi. Bu rejim manbaning mobil
moslik muammosini tuzatmaydi.

### 3.2. `SIGKILL` va qolib ketgan holat xabari

`SIGKILL` jarayon tashqaridan to‘xtatilganini bildiradi; logning o‘zi
RAM limiti yoki boshqa hosting cheklovi ekanini aniq ajratmaydi. Yangi
rejim FFmpeg va video faylini yig‘ish yukini olib tashlaydi. Muammo qolsa,
AlwaysData panelida RAM/CPU grafigi va boshqa processlarni tekshiring.
64 KiB — faqat uzatiladigan bo‘lak hajmi, butun bot RAM’i emas.

Har bir job avval bazaga yoziladi, worker 20 soniyada heartbeat yuboradi.
Heartbeat 120 soniya kelmasa, har 30 soniyalik tekshiruv ishni `interrupted`
deb belgilaydi; bo‘sh worker statusga uzilish xabarini yozadi. Aniq vaqt
navbat, baza va Telegram mavjudligiga ham bog‘liq. Uzilgan media avtomatik
qayta yuborilmaydi: oldingi yuborish yakunlangan-yakunlanmaganini bilmasdan
nusxa yubormaslik kerak.

Eski navbatsiz fast-path ishining chat/status ID’si saqlanmagan bo‘lsa,
o‘sha eski xabarni avtomatik tiklab bo‘lmaydi. Yetishmayotgan media uchun
havolani qayta yuboring. Keyingi so‘rovlar saqlanadigan navbatdan o‘tadi.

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

## 7. Yuklama va navbat

`WORKER_CONCURRENCY=1` bilan bir vaqtda bitta job, shu job ichida ko‘pi
bilan ikkita media uzatiladi. Qolgan so‘rovlar bazada navbat kutadi.
Navbat limiti parallel foydalanuvchilarning videosi birdan yuborilishini
anglatmaydi. Haqiqiy tezlik Instagram, Telegram, server tarmog‘i va
Supabase kechikishiga bog‘liq; 100 foydalanuvchiga bir xil tezlik kafolati yo‘q.

## 8. Ehtimoliy xatolar

- `Video tekshiruvi ishga tushmadi` — eski konvertatsiya versiyasi ishlayapti.
  Yangi kodni joylashtiring va Service’ni restart qiling; FFmpeg o‘rnatmang.
- Streamda HTML/qisman/bo‘sh javob yoki hajm limiti aniqlansa upload bekor
  qilinadi. Diskka qayta yuklash va konvertatsiya zaxira yo‘li yo‘q.
- `Disk quota exceeded` qolsa, botdan tashqari loglar, eski arxivlar va
  boshqa fayllar kvotani egallashi mumkin. Kerakli fayllarni tekshirmasdan
  o‘chirmang; yangi bot media fayllarini diskka yozmaydi.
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
