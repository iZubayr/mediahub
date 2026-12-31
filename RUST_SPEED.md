# Rust botida videoni Telegramga tez yetkazish

«Qo‘shiqni topish» va «Video audiosi» tugmalari uchun [alohida o‘lchovlar](MUSIC_SPEED.md) bor. Ularda Shazam izi, audio qidirish, Rust’da MP3 tayyorlash, kesh va Telegram javobining vaqtlari ajratilgan.

## Jo‘natish tartibi

Bot avval postga kirishni tekshiradi. Oldin yuborilgan faylning `file_id` qiymati o‘z-o‘zidan ruxsat bermaydi. Yopiq sessiyalar umumiy keshga yozilmaydi.

1. Yaroqli `file_id` topilsa, Telegram faylni qayta yuklamay yuboradi. Bir xil videoning tasdiqlangan `/p/` va `/reel/` havolalari shu identifikatorni ishlata oladi. Tagyozuvda asl havola qoladi.
2. Keshda fayl bo‘lmasa, bot ochiq postning tekshirilgan MP4 manzilini Telegramga beradi. Bu yo‘l Instagram CDN, ma’lum o‘lchamlar va 20 000 000 baytgacha bo‘lgan video uchun ishlaydi. Story va akkaunt orqali olingan video bu yo‘ldan o‘tmaydi.
3. URL mos kelmasa yoki Telegram uni aniq rad etsa, bot videoni oqimda uzatadi. Sarlavha uchun ochilgan oqimdan o‘qilgan baytlar ham yuboriladi. Bir xil rad etilgan URL 30 soniya eslab qolinadi. Noaniq javob, uzilish yoki 5xx xatosidan keyin ikkinchi nusxa avtomatik jo‘natilmaydi.

[Telegram fayl yuborish qoidalari](https://core.telegram.org/bots/api#sending-files) URL va `file_id` usullarini alohida belgilaydi. Telegram faylni qanday tezlikda olishi manba serveriga va tarmoqqa ham bog‘liq.

## Bir xabardagi bir nechta havola

Bir nechta post kelganda bot har birini alohida navbatga yozadi. Holat xabarini yuborishda xato yuz bersa, qolgan havolalar ham qayta ishlanadi. Bitta havola ochilmasa, foydalanuvchining asl xabari saqlanadi.

Baza javobi yo‘qolsa, bot shu vazifaning tasodifiy UUID qiymati orqali qabul qilinganini tekshiradi. Zarur bo‘lsa, o‘sha UUID bilan navbatga yozishni qayta sinaydi. Telegramga yuborishdan oldin ishchi vazifa hali ham o‘ziga tegishli ekanini tekshiradi. Ishchi yuborishni boshlamasdan uzilib qolsa, bot vazifani bir marta navbatga qaytaradi. Telegramga so‘rov ketgan bo‘lishi mumkin bo‘lsa, avtomatik takrorlamaydi.

Uzun ulashish havolasi shaxsiy chatda ishlaydi. Yordamchi Instagram aynan shu to‘liq kod uchun akkauntsiz bitta videoni ko‘rsatishini tekshiradi. Bot video oqimini Telegramga yuklaydi. Bunda umumiy kesh, to‘g‘ridan-to‘g‘ri URL, qo‘shimcha audio provayderi va akkaunt cookie’lari ishlatilmaydi. Yordamchi o‘chirilgan bo‘lsa, ushbu turdagi havolalar uchun ruxsatni tekshirib bo‘lmaydi.

## Ishga tushirish

Linux uchun Python 3.12, PostgreSQL, Rust, FFmpeg va FFprobe bilan quyidagilarni loyiha katalogida ishga tushiring.

Instagram yordamchisi `yt-dlp 2026.12.12` bilan tekshirilgan va aynan shu versiyani talab qiladi.
Tashqi CLI uchun eng eski qo‘llab-quvvatlanadigan versiya ham `2026.12.12`.
`requirements-worker.txt` faylida `curl-cffi 0.17.0` ham belgilangan. Yangi muhitda
`python tests/worker_offline.py` tarmoqqa ulanmasdan yordamchining ishini tekshiradi.

```sh
bash install-extractor.sh
cargo build --locked --release
./target/release/mediahub check
./target/release/mediahub serve
```

Windows PowerShell uchun

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-worker.txt
cargo build --release --locked
.\target\release\mediahub.exe check
.\target\release\mediahub.exe serve
```

`check` faqat ishga tushishni sinaydi va chiqadi. `serve` davomida yordamchi Rust bilan birga ishlab turadi. Alohida HTTP porti ochilmaydi. Rust yordamchiga Instagram postining to‘liq havolasini yopiq quvur orqali uzatadi. Bot tokeni, baza paroli va Instagram sessiyasi unga berilmaydi.

| Sozlama | Standart | Vazifasi |
| --- | --- | --- |
| `INSTAGRAM_PUBLIC_PYTHON` | `auto` | Avval `.runtime/instagram-worker`, so‘ng `.venv` va tizim Python’ini izlaydi. Bo‘sh qiymat ham avtomatik tanlashni bildiradi. Mos muhit topilmasa ogohlantirish bilan CLI ishlaydi. Mutlaq yo‘l ko‘rsatilsa, yordamchi ishlamasa bot ishga tushmaydi. `off` CLI’ni tanlaydi. |
| `INSTAGRAM_PUBLIC_WORKERS` | `1` | Bir vaqtda ishlaydigan 1–3 yordamchi, ko‘pi bilan `WORKER_CONCURRENCY`. Band bo‘lsa so‘rov bo‘shagan yordamchini kutadi. |
| `INSTAGRAM_PREWARM_SESSION` | `true` | Bot ishga tushganda havolasiz anonim Instagram sessiyasini tayyorlaydi. `false` birinchi so‘rovgacha tashqi ulanishni kechiktiradi. |
| `INSTAGRAM_STREAM_FIRST` | `true` | Mos bitta video uchun MP4 tekshiruvini yuborish oqimi bilan birlashtiradi. URL birinchi bo‘lib sinaladi. |
| `TELEGRAM_PROGRESS_DELAY_MS` | `900` | Bitta post uchun bo‘sh ishchi bo‘lsa yoki xabarda bir nechta post bo‘lsa, bot ularni holat xabarini kutmasdan navbatga oladi. Ish cho‘zilsa, ishchi holat xabarini chiqaradi. `0` darhol xabar berishni yoqadi. |
| `USE_RAM_TEMP` | `true` | Linux’da audio uchun yetarli joy bo‘lsa `/dev/shm` ichida yopiq papka ochadi. Aks holda `TEMP_DIR` ishlatiladi. Oddiy video diskka yozilmaydi. |
| `AUDIO_RAM_MAX_MB` | `192` | Barcha audio ishlariga birgalikda ajratiladigan vaqtinchalik fayllar chegarasi, MiB hisobida. `0` faqat diskdan foydalanadi. |
| `WEBHOOK_UPDATE_WORKERS` | `8` | Standart qiymatda audio so‘rovlari 7 tagacha ishchi oladi. Bitta ishchi boshqa buyruqlar uchun qoladi. |
| `MUSIC_CONCURRENCY`, `MUSIC_FULL_CONCURRENCY`, `AUDIO_CONCURRENCY` | `5` | Audio so‘rovlari, YouTube va audio ishlovi. [Admin panelida](MUSIC_SPEED.md#beshta-faol-yuklash) uchalasini 1 dan 5 gacha birga o‘zgartirish mumkin. Bazada saqlangan qiymatlar ustun turadi. |
| `TELEGRAM_BOT_API_BASE` | `https://api.telegram.org` | Standart xizmat Cloud Bot API. Mahalliy xizmat uchun faqat loopback HTTP manzili va port qabul qilinadi. |

Yordamchi 120 soniya ishlatilmaganda ham yopilmaydi. 24 ta so‘rovdan yoki 10 daqiqalik tanaffusdan so‘ng anonim mijoz yangilanadi. Jarayon uzilsa Rust yangi yordamchini keyingi so‘rovda yoki navbatdagi 5 soniyalik tekshiruvda ochadi. Muddati tugagan so‘rovning javobi keyingi foydalanuvchiga o‘tmaydi.

### Reel cheklovlari va qayta urinish

Oddiy Reel uchun Instagram auditoriya yoki yosh cheklovini aniq bildirsa, yordamchi shu postni tekshirishni darhol tugatadi. Keyingi ochiq post tayyor anonim sessiyadan foydalanadi. Bitta manzil uchun rad javobi tezkor xotirada ko‘pi bilan 15 soniya turadi. `INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=0` buni ham o‘chiradi. Uzun maxsus havola uchun har safar alohida ruxsat tekshiriladi.

Doimiy yordamchi `429` olsa, Rust `Retry-After` muddati tugaguncha yangi so‘rovlarni anonim yordamchilarga uzatmaydi. Sarlavha yo‘q bo‘lsa, tanaffus 30 soniya. Navbatda turgan so‘rov ham yordamchiga uzatilishidan oldin tekshiriladi. Hali amaldagi ochiq post ma’lumoti keshdan ishlatilishi mumkin. Oddiy postning GraphQL so‘rovida `502`, `503` yoki `504` qaytsa va server kutish muddatini ko‘rsatmasa, yordamchi 150 ms dan keyin bir marta qayta urinadi.

Shaxsiy chatda vaqtinchalik xatodan keyin **Qayta urinish** tugmasi chiqadi. Kutish tugashidan oldin bosilsa, bot qolgan vaqtni ko‘rsatadi. Tugma havolani yuborgan kishiga tegishli va bir marta ishlaydi. U odatiy obuna, limit va navbat tekshiruvlaridan o‘tadi. Tugma ma’lumoti xotirada kutish tugaganidan keyin yana 10 daqiqagacha saqlanadi. Kontent cheklanganida bot havolani Instagram’da ochishni taklif qiladi.

`/health` dagi `resident_extractors` ishga tushirilgan yordamchilar uchun joylar sonini, `telegram_api` esa `cloud` yoki `local` rejimini ko‘rsatadi. `resident_extractors=0` bo‘lsa, bot CLI ishlatmoqda. Eski versiyada bu maydonlar yo‘q.

## Local Bot API ixtiyoriy

Bulutdagi botni o‘z holida qoldirish uchun hech qanday almashtirish kerak emas. [Rasmiy server](https://github.com/tdlib/telegram-bot-api#usage) o‘rnatilgach, alohida xizmat muhitiga `TELEGRAM_API_ID` hamda `TELEGRAM_API_HASH` beriladi. Ularni repozitoriyga qo‘shmang. `bash run-local-bot-api.sh` sukut bo‘yicha faqat `127.0.0.1:8081`ni tinglaydi. Bot va server bir tarmoq muhitida ishlashi kerak.

Haqiqiy botni ko‘chirishdan oldin [Telegram ko‘chirish tartibi](https://github.com/tdlib/telegram-bot-api#moving-a-bot-to-a-local-server) bilan tanishing. Cloud xizmatida [logOut](https://core.telegram.org/bots/api#logout) bajarilgandan keyin 10 daqiqa bulutga qaytib bo‘lmaydi. Skript bu amalni bajarmaydi. Rejalashtirilgan o‘tishdan so‘ng bot uchun `TELEGRAM_BOT_API_BASE=http://127.0.0.1:8081` belgilanadi. Bitta tokenni ikki serverda bir vaqtda ishga tushirmang.

## Vaqtni o‘lchash

`media accepted` hodisasi faqat Telegram tasdiqlagan ochiq media uchun yoziladi. Unda havola, chat raqami va token yo‘q.

| Maydon | O‘lchov |
| --- | --- |
| `cli_ms` | Alohida yt-dlp buyrug‘ini ishga tushirish va postni tekshirishning jami vaqti. Doimiy yordamchi ishlaganda bu maydon chiqmaydi. |
| `queue_ms`, `startup_ms`, `init_ms`, `lookup_ms` | Yordamchini kutish, jarayonni ochish, anonim sessiyani tayyorlash va manbani tekshirish. Tayyor jarayonda so‘rovning `startup_ms` qiymati odatda 0. |
| `inspect_ms`, `prime_ms` | MP4 sarlavhasini tekshirish yoki dastlabki oqimni tayyorlash. |
| `before_worker_ms`, `ready_ms`, `worker_ms` | Ishchigacha kutish, ishchi boshlanganidan manba tayyor bo‘lguncha va ishchi boshlanganidan API tasdig‘igacha. |
| `api_ms` | Yakuniy `file_id`, `url`, `primed` yoki `multipart` so‘rovidan API tasdig‘igacha. URL rad etilsa `rejected_url_ms` alohida qayd etiladi. |
| `body_feed_ms`, `after_body_ms` | Hajmi ma’lum oqimning oxirgi bayti HTTP mijoziga berilguncha va undan so‘ng qolgan kutish. Ikkinchi qismga tarmoq buferlari ham kiradi. |
| `webhook_to_api_ms` | Webhookni bazaga saqlash boshidan Bot API javobigacha. Jarayon qayta ochilgan yoki vaqt belgisi keshdan chiqqan bo‘lsa yozilmaydi. |

Bosqichlar parallel bajariladi. Ularning vaqtlarini qo‘shmang. Telefon video kadrlarini qachon ko‘rsatganini faqat Telegram mijozida alohida o‘lchash mumkin.

```sh
.runtime/instagram-worker/bin/python tests/worker_offline.py --bench
cargo test --locked -- --include-ignored
cargo test --locked loopback_ -- --include-ignored --nocapture --test-threads=1
INSTAGRAM_PUBLIC_PYTHON=off ./target/release/mediahub probe-cold "$A" "$B"
INSTAGRAM_PUBLIC_PYTHON=auto ./target/release/mediahub probe-cold "$B" "$A"
```

Rust sinovlari uchun `TEST_DATABASE_URL` alohida sinov PostgreSQL bazasiga ishora qilishi kerak. `A` va `B` uchun tekshirishga ruxsatli ochiq Instagram havolalarini tanlang. `probe-cold` metadata keshini o‘chiradi va Telegramga yubormaydi. `worker_offline.py` tarmoqqa chiqmaydi, haqiqiy yt-dlp bilan sun’iy javoblarni ishlatadi.

## 2026-12-21 dagi mahalliy natijalar

| Sinov | Avval | O‘zgarishdan so‘ng |
| --- | ---: | ---: |
| Linux’da tarmoqsiz yt-dlp mediani | 508,02 ms | 1,71 ms |
| Windows’da tarmoqsiz yt-dlp mediani | 648,92 ms | 1,34 ms |
| Mahalliy API, `file_id`, webhookdan javobgacha | 252 ms | 30 ms |
| Mahalliy API, URL, webhookdan javobgacha | 347 ms | 123 ms |

Birinchi ikki qatorda 7 ta alohida CLI va oldindan ochilgan jarayondagi 75 ta so‘rov solishtirildi. Keyingi ikki qatorda PostgreSQL va mahalliy HTTP qabul qiluvchisi bilan har rejim 7 martadan navbatma-navbat sinaldi. Holat xabariga 200 ms, URL so‘roviga 110 ms, `file_id`ga 15 ms sun’iy kutish berildi. Ikkala rejimda ham metadata keshda bor edi.

Haqiqiy ochiq 11 792 132 baytli Reel bilan Linux sinovida mahalliy Bot API javobigacha birinchi URL orqali 3 186 ms, keyin `file_id` bilan 63 ms o‘tdi. URL ataylab rad etilganda to‘liq oqim 10 343 ms, keyingi `file_id` 41 ms oldi. Internet va Instagram tezligi o‘zgaradi. Bu sinovlarda haqiqiy Telegramga xabar yuborilmadi.

## Ovozli Reel uchun tezkor qayta yuborish

Instagram bir videoning bir nechta nusxasini berishi mumkin. Serverga kelgan nusxada ovoz bo‘lmasa, ovozli nusxa izlash va uni tekshirish qo‘shimcha vaqt oladi. Yangi tartib quyidagicha ishlaydi.

1. Bot yangi so‘rovda post ochiqligini tekshiradi yoki shu tekshiruvning amal qilayotgan qisqa keshidan foydalanadi. Xususiy postlar va sessiyadagi fayllar bu yo‘lga kirmaydi.
2. Yakka ochiq videoning identifikatori mos kelsa, bot PostgreSQL’dan ovozli nusxa uchun oldin saqlangan `file_id`ni izlaydi. `v5-audio` kaliti faqat audio trek, o‘lcham, hajm va Telegram tasdig‘i bor nusxaga beriladi. Imzolangan CDN manzili o‘zgarsa ham Telegramdagi fayl qayta ishlatiladi. `file_id` ochiqlik tekshiruvini chetlab o‘tmaydi. `v3` va `v4` yozuvlari ovoz borligini isbotlamaydi.
3. Telegram saqlangan faylni 400 bilan aniq rad etsa, bot eskirgan identifikatorni olib tashlaydi va yangi nusxaning treklarini qayta tekshiradi. Noaniq javob yoki server xatosida boshqa video jo‘natmaydi.
4. Tasdiqlangan fayl topilmasa, bot avval Instagram taklif qilgan MP4’larni tekshiradi. Yakka videoda uchta muqobil nusxagacha parallel tekshiriladi. Tanlashda oldingi sifat tartibi saqlanadi. Albomda bir vaqtda uchta tekshiruv chegarasi saqlanadi.
5. `INSTAGRAM_AUDIO_RECOVERY_PROVIDER=instagramfix` oldindan yoqilgan bo‘lsa, yakka ochiq videoning ovozli nusxasi topilmaganda shu xizmatdan foydalaniladi. Manzil so‘roviga 900 ms davomida javob kelmasa, butun botga 30 soniyada ko‘pi bilan bitta qo‘shimcha so‘rovga ruxsat beriladi. Javob kelishi bilan kutish tugaydi. Telegram yuborishi takrorlanmaydi. Faqat Instagram CDN’iga yo‘naltiruvchi manzil va audio treki tekshirilgan MP4 qabul qilinadi.

`primary_ms` asosiy MP4 sarlavhasini, `alternatives_ms` boshqa nusxalarni tekshirishni o‘lchaydi. `recovery_ms` ovozni tiklashga sarflangan vaqt. Unga xizmatdan manzilni kutish (`redirect_ms`) va olingan manzilni tekshirish (`recovered_header_ms`) kiradi. Ular umumiy tekshiruv vaqtiga allaqachon kiritilgan.

Dastlabki haqiqiy so‘rovda Instagram ma’lumoti 986 ms, MP4 va ovozni tekshirish 5 568 ms davom etdi. Keyingi alohida sinovda xuddi shu videoning ovozsiz nusxasi 7 691 181 bayt, ovozli nusxasi 8 063 294 bayt chiqdi. Dastlabki logda 5 568 ms ichidagi bosqichlar ajratilmagan.

Mahalliy sinovda birinchi manzil so‘rovi 5 568 ms ga ataylab ushlab turildi. Ikkinchi so‘rov darhol javob berganda manzil 910–915 ms da tayyor bo‘ldi. Ikkala so‘rovga ham tashqi xizmat sekin javob bersa, yutuq kamayadi. Bu natija faqat manzil olishni o‘lchaydi.

Qisqa metadata keshi 3 soniyaga o‘rnatilgan alohida sinovda Rust webhooki, PostgreSQL, haqiqiy ochiq Reel va mahalliy Telegram qabul qiluvchisi ishlatildi. Dastlabki so‘rov 8 063 294 baytli videoning URL manzilini berdi. 4,2 soniya o‘tgach Instagramga so‘rov qaytarildi, ochiq ekani tasdiqlandi va saqlangan `file_id` ishladi. Bu safar MP4 tekshiruvi ham, ovoz qidirish ham takrorlanmadi. Darhol yuborilgan uchinchi so‘rov Instagramga qaytmadi. Uchta so‘rovga uchta `sendVideo` to‘g‘ri keldi. Bu tekshiruv Telegramning haqiqiy tarmoq vaqtini o‘lchamaydi.

## AlwaysData’da bir xil ochiq Reel bilan tekshiruv

### Haqiqiy webhook va Telegram tasdig‘i

[Avvalgi Rust versiyasi](https://github.com/iZubayr/mediahub/commit/ab455881287c71fa76aa895e93ea6eadc5ffea63) uchun bir video ikki marta yuborildi. Jadvalda vaqt millisekundlarda, ikkala qatorda ham Telegram Cloud Bot API ishlatilgan.

| So‘rov | Usul | Ishchigacha | Media tayyorlash | Yakuniy API so‘rovi | Webhookdan API tasdig‘igacha |
| --- | --- | ---: | ---: | ---: | ---: |
| Birinchi | URL | 14 | 6 554 | 1 619 | 8 192 |
| Darhol takror | `file_id` | 109 | 0 | 134 | 245 |

Yakuniy vaqtga jadvalda alohida ko‘rsatilmagan qisqa amallar ham kiradi. API tasdig‘idan telefon ekrani videoni ko‘rsatguncha o‘tgan vaqt botga ma’lum emas.

### Yangi versiyada video tayyorlash

[Serverdagi sinov](https://github.com/iZubayr/mediahub/actions/runs/50990506432) [5e6bd0d](https://github.com/iZubayr/mediahub/commit/5e6bd0d566ada25e8a338c93c979e042cf11ea5d) versiyasining `probe-cold` buyrug‘i orqali bajarildi. Ikki so‘rovda ham ochiq post ma’lumoti yangidan olindi. Ikkinchi so‘rov tayyor anonim sessiyadan foydalandi. Ikkalasida ham dastlabki MP4 ovozsiz edi. Yakuniy nusxa 720×1280 o‘lchamli, 8 063 294 baytli va audio trekli video bo‘ldi.

| Bosqich, ms | Birinchi | Ikkinchi |
| --- | ---: | ---: |
| Anonim sessiyani tayyorlash | 368 | 0 |
| Instagramdan postni topish | 584 | 544 |
| Asosiy MP4 sarlavhasi | 8 | 4 |
| Boshqa nusxalar | 1 | 0 |
| Ovozli nusxa manzilini olish | 225 | 55 |
| Ovozli MP4 sarlavhasi | 28 | 7 |
| MP4 va ovoz tekshiruvi jami | **263** | **68** |
| Post va video tayyorlash jami | **1 216** | **613** |

Test uchun yordamchi jarayon bir marta 471 ms da ishga tushdi. Ishga tushish vaqti jadvaldagi so‘rovlar vaqtiga kirmaydi. Ikkala so‘rovda ham `startup_ms=0`. Qo‘shimcha manzil so‘roviga ehtiyoj bo‘lmadi. Bu ikki o‘lchovda Telegramga video jo‘natilmadi. Manba tezligi o‘zgarib turishi sababli 5 568 ms va 263 ms orasidagi farqni to‘liq koddagi o‘zgarishlarga bog‘lab bo‘lmaydi.

### Server holati

2026-12-22 kuni [GitHub Actions](https://github.com/iZubayr/mediahub/actions/runs/50990310291) Linux’da 1 433 ta sinovdan o‘tdi. [AlwaysData tekshiruvi](https://github.com/iZubayr/mediahub/actions/runs/50991531754) PostgreSQL ulanishi va Telegram webhookini tasdiqladi. 2026-12-25 kuni `main` va serverda bir xil `5e6bd0d` versiyasi ishlayotgani tekshirildi. Bitta doimiy yordamchi va Telegram Cloud Bot API faol. Yangi versiyadan Telegramga video yuborib, umumiy vaqt qayta o‘lchanmadi.
