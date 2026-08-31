# MediaHub: AlwaysData’da webhook orqali joylashtirish

Bu konfiguratsiyada **bitta Python jarayoni** HTTP so‘rovlarni qabul qiladi,
kiruvchi update navbatini ishlaydi va Instagram mediasini Telegram’ga
stream orqali yuboradi. Polling va alohida worker kerak emas. FFmpeg,
Redis, video disk keshi va to‘liq faylni RAM’da saqlash ishlatilmaydi.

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

`.venv`ni o‘chirib qayta yaratish shart emas. Paketlar avval o‘rnatilgan
bo‘lsa, ushbu migratsiya uchun yangi dependency qo‘shilmagan. FFmpeg
arxivini yuklamang. Birinchi o‘rnatishda Python 3.12 muhiti va
`python3 -m venv .venv` kerak bo‘ladi.

## 2. `.env`ni sozlang

Mavjud token, DATABASE_URL, ADMIN_IDS va cookie yo‘lini **saqlab qoling**.
`.env.example` faqat namuna — uni mavjud `.env` ustiga ko‘chirmang.
Serverda `.env`ni ochib quyidagi kalitlarni yangilang, ikkinchi nusxa qo‘shmang:

```env
PUBLIC_BASE_URL=https://zubayr.alwaysdata.net
WEBHOOK_PATH=/telegram/webhook
WEBHOOK_HOST=::
WEBHOOK_PORT=8300
WEBHOOK_MAX_CONNECTIONS=2
WEBHOOK_UPDATE_WORKERS=2
WEBHOOK_MAX_PENDING_UPDATES=500
WORKER_CONCURRENCY=1
STUCK_JOB_TIMEOUT_SECONDS=120
DOWNLOAD_TIMEOUT_SECONDS=120
UPLOAD_TIMEOUT_SECONDS=180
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

Tokenni imkon qadar faqat kerakli Service uchun huquqlar bilan cheklang.
Service ID — Site ID emas. `.env.deploy` Git’ga kirmaydi, uni ulashmang.

```bash
chmod 600 /home/zubayr/mediahub/.env.deploy
cd /home/zubayr/mediahub
.venv/bin/python -m app.restart_service --check
bash deploy.sh
```

GitHub repository secrets: `SSH_HOST`, `SSH_USER`, `SSH_PRIVATE_KEY`.
Workflow `main`ga push bo‘lganda yoki qo‘lda `workflow_dispatch` orqali ishlaydi.
Deploy ketma-ket bajariladi; lokal tracked o‘zgarishlar bo‘lsa script ularni
o‘chirib yubormaydi, xato bilan to‘xtaydi.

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
- `WEBHOOK_UPDATE_WORKERS=2` — ikki async handler, ikkita Python jarayoni emas.
  Shu sabab admin broadcast’i boshqa chatlar uchun kamida bitta handlerni
  bo‘sh qoldiradi; bir nechta uzoq ishlar qolgan update’larni kutdirishi mumkin.
- Webhook video tarmoq tezligini yoki RAM limitiga sig‘ishni kafolatlamaydi.
  Python/extractor RAM ishlatadi, lekin FFmpeg va media fayl buferi yo‘q.
  Manba kodeki telefonga mos bo‘lmasa, stream uni tuzatmaydi.

## Qo‘shimcha foydali ishlar

1. `/health` uchun tashqi monitoring va RAM/CPU grafiklarini kuzatish.
   Hozir hech qanday monitoring/avtomatizatsiya yaratilmagan.
2. Takror yuboriladigan **public** Reel’lar uchun Telegram `file_id` keshi:
   keyingi safar Instagram’dan qayta stream qilish ham kerak bo‘lmaydi.
   Story/private kontent uchun alohida ruxsat va eskirish qoidalari kerak.
3. Cookie, `.env`, `.env.deploy`ni maxfiy saqlash; log hajmi va Supabase
   navbatlari o‘sishini kuzatish. Parallel worker sonini faqat real
   RAM/tarmoq o‘lchovlaridan keyin oshirish.
