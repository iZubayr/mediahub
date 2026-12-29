# MediaHub: AlwaysData’da webhook orqali joylashtirish

> Quyidagi Service/Reverse proxy o‘rnatishi eski konfiguratsiyaga tegishli.
> Free tarifida amaldagi yo‘l: [PostgreSQL va User program](ALWAYSDATA.md).
> Yangi o‘rnatish va keyingi deploylar uchun shu qo‘llanmani ishlating.

Bu konfiguratsiyada **bitta Python jarayoni** HTTP so‘rovlarni qabul qiladi,
kiruvchi update navbatini ishlaydi va Instagram mediasini Telegram’ga
stream orqali yuboradi. Polling, alohida worker va Redis kerak emas.
Video ostidagi `🎧 Video audiosi` tugmasi bundled FFmpeg bilan MP3 tayyorlaydi;
alohida tizim paketi talab qilinmaydi. `🎵 Find music` ham shu vosita bilan
qisqa audio tayyorlab, bepul norasmiy ShazamIO orqali qo‘shiqni aniqlaydi va
YouTube’dan faqat audio oqimini olib, `Qo‘shiq - Ijrochi` nomida MP3 yuboradi;
API kaliti yoki pullik fallback yo‘q. Og‘ir audio ishlarining bitta umumiy
sloti bor; alohida audio rejimi yo‘q. Manba va audio
`TEMP_DIR` ichida vaqtincha saqlanib, ish yakunida o‘chiriladi. `TEMP_DIR`
yozish mumkin bo‘lgan katalog bo‘lsin (masalan `/tmp/mediahub`). Rejim va
navbatdagi ish turi mavjud Postgres bazasida saqlanadi; jadvallar dastur
ishga tushganda avtomatik qo‘shiladi.

## Qayerga nima joylanadi?

| Qism | Joyi | Sozlama |
|---|---|---|
| Python kod | AlwaysData `/home/zubayr/mediahub` | Ushbu Git loyihasi va `.venv` |
| Webhook server + workerlar | **Advanced > Services** | Bitta `mediahub` Service |
| Ochiq HTTPS manzil | **Web > Sites** | Reverse proxy: `zubayr.alwaysdata.net` |
| Ichki HTTP manzil | Service serveri | `http://services-zubayr.alwaysdata.net:8300` |
| Navbat, foydalanuvchi va sozlamalar | Mavjud Supabase Postgres | `DATABASE_URL` o‘zgarmaydi |
| Instagram cookie | Serverdagi maxfiy katalog | `INSTAGRAM_COOKIES_FILE`, Git’da emas |

```mermaid
flowchart LR
    T[Telegram HTTPS POST] --> P[AlwaysData Site: Reverse proxy]
    P --> W[Bitta Python: webhook + workerlar]
    W <--> D[(Supabase: update va job navbatlari)]
    I[Instagram CDN] -->|kichik bo‘laklar| W
    W -->|stream upload| T
```

AlwaysData 24/7 fon ishlari uchun Service + Reverse proxy usulini ko‘rsatadi.
Oddiy User program Site’da idle time’ni 0 qilish mumkin, lekin sayt jarayoni
baribir to‘xtatilishi mumkin. Alohida Reverse proxy Site ikkinchi Python
jarayonini yaratmaydi. [AlwaysData: idle time](https://help.alwaysdata.com/en/docs/web-hosting/sites/misc/),
[Service va Reverse proxy misoli](https://help.alwaysdata.com/en/docs/development/guides/mattermost/).

## 1. Yangi kodni yuklang

Lokal o‘zgarishlarni Git’ga commit/push qiling yoki serverga SFTP orqali
ko‘chiring. Quyidagi server buyruqlari yangi kod `origin/main`ga chiqqanidan
keyin bajariladi. Birinchi ko‘chirishda eski avtomatik deploy hali webhook
sozlanmagani uchun xato bilan tugashi mumkin; bu holda panel orqali quyidagi
sozlashni yakunlang, keyin deploy’ni qayta ishga tushiring.

```bash
cd /home/zubayr/mediahub
git pull --ff-only
.venv/bin/python -m pip install --pre -r requirements.txt
```

Python botining `requirements.txt` fayli umumiy `requirements-worker.txt` orqali
`yt-dlp 2026.12.12` va `curl-cffi 0.17.0` ni o‘rnatadi. Birinchi o‘rnatishda
Python 3.12 muhiti va `python3 -m venv .venv` kerak bo‘ladi.

Rust xizmatida ishlayotgan Python muhitini saqlab, yangi versiya uchun alohida
muhit yarating. `INSTAGRAM_PUBLIC_PYTHON` va `YT_DLP_BINARY` shu muhitdagi
`bin/python` va `bin/yt-dlp` ni ko‘rsatishi kerak. `mediahub check` muvaffaqiyatli
tugagach, Rust dasturi va uning yordamchisini birga ishga tushiring.

## 2. `.env`ni sozlang

Mavjud token, DATABASE_URL, ADMIN_IDS va cookie yo‘lini **saqlab qoling**.
`.env.example` faqat namuna — uni mavjud `.env` ustiga ko‘chirmang.
Serverda `.env`ni ochib quyidagi kalitlarni yangilang, ikkinchi nusxa qo‘shmang:

```env
PUBLIC_BASE_URL=https://zubayr.alwaysdata.net
WEBHOOK_PATH=/replace-with-your-random-webhook-path
WEBHOOK_HOST=::
WEBHOOK_PORT=8300
WEBHOOK_MAX_CONNECTIONS=2
WEBHOOK_UPDATE_WORKERS=4
WEBHOOK_MAX_PENDING_UPDATES=500
WORKER_CONCURRENCY=2
DATABASE_POOL_MIN_SIZE=2
# 0 = media/update worker, ingress va maintenance bo‘yicha auto-size.
DATABASE_POOL_MAX_SIZE=0
INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30
TELEGRAM_FILE_CACHE_TTL_SECONDS=86400
STUCK_JOB_TIMEOUT_SECONDS=120
DOWNLOAD_TIMEOUT_SECONDS=120
UPLOAD_TIMEOUT_SECONDS=180
# /audio uchun imageio-ffmpeg ichidagi binary; tizimdagi FFmpeg ishlatilmaydi.
FFMPEG_BINARY=bundled
```

`PUBLIC_BASE_URL`ga ichki `services-...:8300` manzilini yozmang. Telegram
ochiq HTTPS manzilga, proxy esa ichki HTTP portga ulanadi. Agar 8300 boshqa
Service tomonidan band bo‘lsa, 8300–8499 oralig‘ida bo‘sh port tanlang va
`.env` hamda Site’dagi Remote URL’ni bir xil yangilang.

Webhook uchun tasodifiy maxfiy kalitni **birinchi sozlashda bir marta**
yarating. Quyidagi buyruq uni `.env`ga yozadi, terminalga chiqarmaydi:

```bash
cd /home/zubayr/mediahub
.venv/bin/python -c "import secrets; from dotenv import set_key; set_key('.env', 'TELEGRAM_WEBHOOK_SECRET', secrets.token_urlsafe(32)); print('Webhook secret saved')"
chmod 600 .env
.venv/bin/python -m app.check_runtime
```

Kalit bot tokenidan boshqa qiymat; uni ulashmang. Keyingi oddiy deploylarda
yangidan yaratish shart emas. Cookie fayliga ham faqat egasi o‘qiy oladigan
ruxsat bering; Windows yo‘li AlwaysData’da ishlamaydi.

## 3. Eski polling va alohida worker’ni to‘xtating

**Advanced > Services** ichida mavjud `mediahub` Service’ni tahrirlang:

- Command: `/home/zubayr/mediahub/.venv/bin/python -m app.webhook`
- Working directory: `/home/zubayr/mediahub`
- Environment’da `.env` qiymatlariga zid eski WEBHOOK_HOST/PORT qiymatlari bo‘lmasin.

Agar alohida `python -m app.bot`, `python -m app.standalone` yoki
`python -m app.worker` Service’lari bo‘lsa, ularni **disable** qiling.
Shunchaki processni o‘ldirish yetmaydi: AlwaysData qayta ishga tushirishi mumkin.
Yangi kodda bu uchta eski buyruq tushuntirish bilan to‘xtaydi.

Bitta `mediahub` Service qoladi. Eski `uvicorn app.webhook:app` yoki
`app.api:app` ishlatadigan User program Site ham qolmasin: keyingi bosqichda
uni Reverse proxy’ga aylantiring. SSH terminalida ikkinchi bot nusxasini
qo‘lda ishga tushirmang. `--workers 2` va `--reload` ishlatmang.

Service ichki tarmoq uchun IPv6 `::`ga bog‘lanadi. AlwaysData’da Service,
SSH va HTTP serverlari boshqa-boshqa bo‘lishi mumkin; `127.0.0.1:8300`
Reverse proxy uchun to‘g‘ri manzil emas.
[AlwaysData Services](https://help.alwaysdata.com/en/docs/web-hosting/services/).

## 4. HTTPS Site yarating yoki mavjudini tahrirlang

**Web > Sites > Add a site** (yoki mavjud `zubayr.alwaysdata.net`ni tahrirlang):

| Maydon | Qiymat |
|---|---|
| Name | `mediahub-webhook` |
| Addresses | `zubayr.alwaysdata.net` |
| Type | `Reverse proxy` |
| Remote URL | `http://services-zubayr.alwaysdata.net:8300` |

HTTPS sertifikati faol bo‘lsin. Alohida domen sotib olish shart emas;
account’ingizning mavjud AlwaysData manzilidan foydalanasiz. Site’da
Basic Auth yoki webhook yo‘lini bloklaydigan himoya yoqmang. Botning o‘zi
`X-Telegram-Bot-Api-Secret-Token` sarlavhasini tekshiradi.

**Advanced > Services**da `mediahub`ni restart qiling. Service avtomatik
`setWebhook` qiladi; tokenni brauzer URL’iga yozish kerak emas. Kutayotgan
Telegram update’lari tashlab yuborilmaydi va shutdown’da webhook o‘chirilmaydi.
[Telegram webhook talablari](https://core.telegram.org/bots/api#setwebhook).

## 5. Tekshirish

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.check_webhook
```

Bu buyruq faqat o‘qiydi: HTTPS `/health` va Telegram `getWebhookInfo`.
Webhook’ni o‘zgartirmaydi, xabar yubormaydi. Alohida health:

```bash
curl -fsS --max-time 15 https://zubayr.alwaysdata.net/health
```

Javobda `mode=webhook`, `delivery=stream`, `workers=embedded` bo‘lishi kerak.
`/live` faqat HTTP jarayon tirikligini bildiradi; `/health` baza va fon
vazifalari holatini ham tekshiradi.

Telegram’da `/start`, bitta Reel, carousel va admin hisobidan story bilan
sinang. Muvaffaqiyatli media yuborilgach holat xabari o‘chishi kerak.
Logda `webhook_ready`, `stream_upload_started`, `stream_upload_completed`
ko‘rinadi. `Start polling` yoki `video_prepare_started` chiqmasligi kerak.

Birinchi startup yangi `mediahub_webhook_updates` jadvali va indekslarini
avtomatik yaratadi; mavjud baza jadvallari o‘chirilmaydi. Baza foydalanuvchisida
CREATE TABLE/INDEX huquqi bo‘lishi kerak.

### `/start` ham sekin bo‘lsa

Webhook faqat update kelish usulini o‘zgartiradi. `/start` javobi ham
Supabase inbox’i, worker claim’i, foydalanuvchi yozuvi va matn/obuna
tekshiruvlaridan o‘tadi. Baza bilan har bir ketma-ket aloqa uzoq davom etsa,
webhook’ka o‘tishning o‘zi bu kutishni yo‘qotmaydi. Media uchun bunga
Instagram’dan manzilni topish va Instagram → Service → Telegram oqimi ham
qo‘shiladi.

Navbat optimizatsiyasidan keyin bo‘sh inbox worker’i admission lock’ini
egallamaydi; bitta o‘qish yetadi. Update’ni qabul qilish 6 o‘rniga 4 ta,
media job’ini olish 4 o‘rniga 1 ta SQL/transaction amalida bajariladi
(`BEGIN`/`COMMIT` ham sanalgan; pool ulanish/reset xarajatlari kirmaydi).
Dedup, chat ichidagi tartib va bazaga saqlangandan keyin HTTP 200 berish
qoidalari o‘zgarmagan. Bu umumiy javob vaqtining shuncha marta tezlashishi
degani emas.

Yangi kod deploy qilingach, serverda shu tekshiruvni bajaring:

```bash
cd /home/zubayr/mediahub
.venv/bin/python -m app.check_webhook
```

- `Service -> database (pool + SELECT 1)` — aynan ishlayotgan Service’dan
  bazaga borib kelish va pool kutish vaqti. Bu `/health`ning `database_ms`
  maydoni; kompyuteringizdan Supabase’ga o‘lchov emas.
- `HTTPS health round trip` — checker’dan HTTPS saytga to‘liq vaqt;
  yuqoridagi baza tekshiruvini ham o‘z ichiga oladi.
- `This checker -> Telegram round trip` — buyruq ishlagan hostdan
  Telegram’ga vaqt. AlwaysData SSH va Service hostlari turlicha bo‘lishi
  mumkin; bu botdan xabar yuborishning aniq o‘lchovi emas.

Service logida `/start` update ID’si yoki media job ID’si bo‘yicha qarang:

| Log | Nimani o‘lchaydi |
|---|---|
| `webhook_persisted elapsed_ms` | Update’ni bazaga qabul qilish |
| `webhook_update_started queue_wait_ms` | Bazaga kelganidan claim olinguncha kutish |
| `webhook_update_finished elapsed_ms` | Handler va inbox yakunlash vaqti |
| `job_claimed queue_wait_ms` | Media job’ining navbatda kutishi |
| `media_resolved elapsed_ms` | Instagram’dan media manzilini aniqlash |
| `stream_upload_completed elapsed_ms` | Bitta faylning manbadan o‘qilishi va Telegram tasdig‘igacha |
| `user_tracking_completed elapsed_ms` | Foydalanuvchini qayd etish yoki RAM cache’dan tekshirish |
| `job_admission_completed checks_ms/status_ms/admission_ms` | Limit tekshiruvlari, Telegram status xabari va atomik navbatga qabul |
| `database_query query_id/operation/elapsed_ms` | Argumentlarsiz sekin/xatoli query; barcha query uchun vaqtincha `DATABASE_QUERY_LOG_ALL=true` |
| `database_pool_acquire wait_ms` | Connection pool ichidagi ko‘rinmas kutish |
| `database_pool_saturated` | Pool’ning barcha connection’lari band bo‘lgan payt |
| `work_queued_while_saturated` | Media yoki update worker slotlarining hammasi band paytda yangi ish kelishi |
| `instagram_extract_stage` | yt-dlp/retry/Instaloader/Open Graph bosqichi va alohida vaqti |
| `telegram_file_cache_sent` | Instagram’ga bormasdan Telegram `file_id` orqali yuborish |

`queue_wait_ms` transaction boshlanishida yozilgan `received_at`/`created_at`
vaqtlarini ham qamrab olishi mumkin. Uni boshqa bosqichlar vaqtiga qo‘shib
yubormang: navbat commit’i va claim vaqti bir-birini qisman qoplaydi.

### Cache va navbat tezligi

- Matn va runtime sozlamalari 60 soniyaga RAM’da saqlanadi. Bir vaqtning
  o‘zida kelgan yangilashlar bitta SELECT’dan foydalanadi; admin o‘zgarishi
  cache’ni bekor qiladi, eski parallel SELECT yangi qiymatni bosib ketmaydi.
- O‘zgarmagan foydalanuvchi profili 60 soniya ichida qayta yozilmaydi.
  Birinchi murojaat va username/ism o‘zgarishi darhol saqlanadi. Shuning
  uchun `last_seen_at` aniqligi shu oynada 60 soniyagacha bo‘ladi. Cache
  2048 foydalanuvchi bilan cheklangan; muvaffaqiyatsiz yozuv keshlanmaydi.
- `mediahub_jobs` download navbati va faol joy uchun yagona canonical yozuv.
  Qabul bitta PostgreSQL funksiyasida atomik bajariladi; yangi job endi
  `mediahub_active_jobs`ga takroran yozilmaydi. Eski jadval rolling upgrade
  compatibility uchun saqlangan va legacy qatorlari yakunlash/recoveryda tozalanadi.
  Worker faqat muvaffaqiyatli commit’dan so‘ng uyg‘otiladi.
  Javobi yo‘qolgan amal ko‘r-ko‘rona takrorlanmaydi va uning joyi
  o‘chirilmaydi; bu dublikat yoki yarim saqlangan ishlarning oldini oladi.
  Funksiya faqat uni yaratgan baza roli uchun ochiq; hostingning default
  PUBLIC/API ruxsatlari aynan shu funksiyadan olib tashlanadi.
- Minute+daily download limiti bitta atomik statement; minute rad etsa daily
  kredit yozilmaydi va kompensatsion UPDATE kerak emas.
- Force-sub a’zoligining ijobiy natijasi 60 soniya, salbiy natijasi 5 soniya
  saqlanadi. «Tekshirish» callback’i salbiy cache’ni majburan yangilaydi;
  admin kanalni o‘zgartirsa barcha membership shortcutlar bekor qilinadi.
- Instagram resolve natijasi 30 soniya process-local saqlanadi va bir xil
  parallel resolve’lar bitta requestni bo‘lishadi. Cookie bilan olinadigan story
  keshlanmaydi; akkauntsiz provayder metadata keshi alohida 30 soniya/2 MiB.
- Muvaffaqiyatli, to‘liq, bitta faylli public post/Reel uchun Telegram
  `file_id` 24 soat saqlanadi. Bot o‘sha post hali ham ochiq ekanini
  qisqa muddatli metadata natijasi orqali tekshiradi. Mos natija bo‘lsa,
  fayl Telegram keshidan yuboriladi. Telegram ID’ni rad etsa, ID keshdan
  o‘chiriladi va tasdiqlangan media oqim orqali yuboriladi. Story uchun
  kesh akkaunt ruxsati va Story muddatiga bog‘liq. Video baytlari keshga
  yozilmaydi.

Hozirgi deploy tekshiruvda `DATABASE_URL` hosti `eu-west-3` —
[Supabase Paris](https://supabase.com/docs/guides/platform/regions);
[AlwaysData infratuzilmasi](https://help.alwaysdata.com/en/docs/technical-specifications/architecture/)
ham Paris hududida. 2026-08-31 kuni jonli
`/health`ning besh Service → DB o‘lchovi 8–18 ms bo‘ldi. Demak aynan shu
deployda geografik masofa asosiy bottleneck emas; `database_pool_acquire` va
query timing loglari keyingi tekshiruv manbai. Region o‘zgarsa pooler hostname
va Supabase Project Settings’ni yana tekshiring. Bazani ko‘chirishdan oldin
backup va migratsiya rejasi kerak; ushbu o‘zgarish bazani ko‘chirmaydi.
Inbox kutishi katta bo‘lsa, uzoq admin
ishlari yoki boshqa handlerlar workerlarni band qilayotganini tekshiring.
`media_resolved` uzoq bo‘lsa extractor/fallback loglarini, upload uzoq
bo‘lsa fayl hajmi va tarmoqni tekshiring.

AlwaysData Free hozir 256 MB RAM va ¼ CPU bilan cheklangan. Amaliy navbat
kutishini kamaytirish uchun standart `WORKER_CONCURRENCY=2` va
`WEBHOOK_UPDATE_WORKERS=4`; auto pool standartda 20 connectiongacha chiqadi.
RAM/CPU va `/health` slot/pool ko‘rsatkichlarini kuzating. OOM/SIGKILL yoki
doimiy CPU throttling ko‘rinsa media worker’ni 1 ga qaytaring; poolni esa
logda real kutish bo‘lmasa ko‘r-ko‘rona kattalashtirmang. `POLL_INTERVAL_SECONDS`ni
kamaytirish ham ko‘proq baza so‘rovi beradi: yangi ish kelganda worker
allaqachon event orqali uyg‘otiladi. [AlwaysData tariflari](https://www.alwaysdata.com/en/offers/).

## 6. GitHub Actions orqali keyingi deploylar

Eski `pkill` yo‘li olib tashlandi. SSH serveridan boshqa hostdagi Service’ni
ishonchli restart qilish uchun AlwaysData API ishlatiladi. Birinchi marta
panelda Service va Site’ni yuqoridagidek sozlash kerak; script ularni yaratmaydi.

Serverda `.env.deploy.example` asosida maxfiy `.env.deploy` yarating:

```env
ALWAYSDATA_API_TOKEN=panelda_yaratilgan_api_token
ALWAYSDATA_ACCOUNT=zubayr
ALWAYSDATA_SERVICE_ID=paneldagi_mediahub_service_id
```

Service ID — Site ID emas. `.env.deploy` Git’ga kirmaydi, uni ulashmang.
AlwaysData tokeni bog‘langan profilning huquqlarini oladi; token formasida
uni faqat bitta Service restartiga cheklash yo‘q. Imkon bo‘lsa cheklangan
huquqli alohida profil ishlating, aks holda kalitning kengroq huquqlarini
hisobga oling. IP allowlist ham mavjud, lekin uni SSH hostining haqiqiy
chiqish IP manzili bilan sozlash kerak. [Token huquqlari](https://help.alwaysdata.com/en/docs/admin-billing/profile/tokens/).
AlwaysData token yaratishdan oldin Profile → Authentication’da 2FA yoqishni
talab qiladi; QR/OTP va recovery kodlarni faqat o‘zingiz saqlang.

```bash
chmod 600 /home/zubayr/mediahub/.env.deploy
cd /home/zubayr/mediahub
.venv/bin/python -m app.restart_service --check
bash deploy.sh
```

GitHub repository secrets: `SSH_HOST`, `SSH_USER`, `SSH_PRIVATE_KEY`.
Restart uchun yuqoridagi `.env.deploy` **yoki** GitHub repository secrets’da
`ALWAYSDATA_API_TOKEN`, `ALWAYSDATA_ACCOUNT`, `ALWAYSDATA_SERVICE_ID` ham
bo‘lishi shart. GitHub varianti tanlansa, ular faqat SSH deploy jarayoniga
beriladi, repo fayliga yozilmaydi. Bo‘sh optional Secrets mavjud `.env.deploy`
qiymatlarini bekor qilmaydi. Kalitlarni workflow YAML yoki chatga yozmang.

Workflow `main`ga push bo‘lganda yoki shu branch uchun qo‘lda
`workflow_dispatch` orqali ishlaydi. Avval Python 3.12’da testlar va Bash
sintaksisi tekshiriladi; testlar o‘tmasa deploy boshlanmaydi. Serverdagi eski
`deploy.sh`ni ishga tushirish o‘rniga workflow o‘z commitidagi scriptni Git’dan
oladi. Script aynan shu revision’ga fast-forward qilib, yangilangan scriptni
qayta ochadi. Server checkout’i oldinda yoki diverged bo‘lsa, yoxud tracked
o‘zgarishlar bo‘lsa, avtomatik reset/clean qilmaydi — xato bilan to‘xtaydi.
Deploylar ketma-ket bajariladi.

`FAIL: missing or invalid deployment settings: ALWAYSDATA_...` xabari SSH
ulanishidagi xato emas: restart konfiguratsiyasi yetishmayapti. Git pull
muvaffaqiyatli bo‘lsa ham Service restart qilinmaguncha eski jarayon qoladi.
Faqat ko‘rsatilgan sozlamalarni to‘ldiring va workflow’ni qayta ishga tushiring.

Script paket/config tekshiruvi → aynan ko‘rsatilgan webhook Service’ni API
orqali restart → yangi commit revision’i bilan HTTPS health tekshiruvini
bajaradi. Restart/health xatosi endi muvaffaqiyat sifatida ko‘rsatilmaydi.
API token bermasangiz, kodni qo‘lda yangilab, paneldagi Service restartidan
foydalaning; avtomatik workflow uchun API konfiguratsiyasi kerak.
[AlwaysData API](https://help.alwaysdata.com/en/docs/development/api/),
[Service restart amali](https://api.alwaysdata.com/v1/service/doc/).

## Navbat va xavfsizlik cheklovlari

- HTTP 200 faqat update Postgres’ga saqlangach qaytadi. Baza/navbat ishlamasa
  503 qaytadi va Telegram qayta urinadi. Navbat sig‘imi 500 update, bitta
  request tanasi ko‘pi bilan 256 KiB; bu yerda media baytlari yo‘q.
- `(bot_id, update_id)` bo‘yicha takrorlar ikki kun davomida qayta ishlanmaydi.
  Bir chatning navbatdagi update’lari parallel handlerlarga berilmaydi.
- Qabul qilingan, lekin hali boshlanmagan update restartdan keyin ishlanadi.
  Boshlangan handler uzilsa, noma’lum yon ta’sirlarini qayta bajarish o‘rniga
  uzilish xabari beriladi. Bu mutlaq exactly-once kafolati emas.
- Ishlangan/uzilgan update’larning to‘liq JSON tanasi o‘chiriladi; dedup ID’lari
  ikki kundan so‘ng tozalanadi. Media joblarining avvalgi heartbeat himoyasi qoladi.
- `WEBHOOK_UPDATE_WORKERS=4` — to‘rtta async handler, to‘rtta Python jarayoni emas.
  Bitta chat ichidagi ordering saqlanadi; boshqa chatlar parallel yuradi.
- Webhook video tarmoq tezligini yoki RAM limitiga sig‘ishni kafolatlamaydi.
  Python/extractor RAM ishlatadi, lekin FFmpeg va media fayl buferi yo‘q.
  Manba kodeki telefonga mos bo‘lmasa, stream uni tuzatmaydi.

## Qo‘shimcha foydali ishlar

1. `/health` uchun tashqi monitoring va RAM/CPU grafiklarini kuzatish.
   Hozir hech qanday monitoring/avtomatizatsiya yaratilmagan.
2. `database_query`, `database_pool_acquire`, worker saturation va cache-hit
   loglarini kuzatib, real p95/p99 chegaralari uchun alert qo‘shish.
3. Cookie, `.env`, `.env.deploy`ni maxfiy saqlash; log hajmi va Supabase
   navbatlari o‘sishini kuzatish. Parallel worker sonini faqat real
   RAM/tarmoq o‘lchovlaridan keyin oshirish.
