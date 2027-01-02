# MediaHub sinovlari

## Hozirgi Rust to‘plami

2027-01-02 kuni Linux x64 uchun asosiy dasturda 1 518 ta, buyruq qatorida 30 ta va jurnal tahlilida 3 ta sinov bor. Jami **1 551 ta Rust sinovi**. Asosiy sinovlarning 366 tasi alohida PostgreSQL bazasini talab qiladi.

[Qo‘shiq tugmasi sinovi](src/spec/database/song_button.rs) Reel havolasini navbat orqali qayta ishlaydi. Mahalliy Telegram API avval tugmali videoni oladi. Sinov audio yuborilmaganini tekshiradi va aynan shu videoning «🎵 Qo‘shiqni topish» tugmasini bosadi. Avval aniqlangan trek uchun kelgan 61 soniyalik sun’iy MP3 fayl asl nusxa bilan baytma-bayt solishtiriladi. Takroriy so‘rovda Telegram identifikatori ishlatiladi. Fayl almashtirilsa yangi nusxa yuboriladi. O‘chirilgan yoki buzilgan fayl va ramziy havola uchun eski identifikator ishlatilmaydi.

[Xatolik sinovlari](src/spec/database/music.rs) to‘liq MP3 olinmaganda javobda YouTube tugmasi yoki havolasi chiqmasligini tekshiradi. Bu qoida bazadagi eski matnlarga ham tegishli. Sinovlar tashqi musiqa xizmatlaridan qo‘shiq olmaydi.

Reel sinovlari ulashish parametrlarini olib tashlash, login sahifasini haqiqiy `429` javobidan ajratish, kutish muddatini navbatga qo‘llash va shaxsiy chatdagi tugmalarni tekshiradi. Mahalliy Telegram API bilan tugma ikki marta bosilganda bitta ish ochilishi va bitta video yuborilishi tekshiriladi. `tests/worker_offline.py` haqiqiy yt-dlp bilan ishlaydi. Tarmoq javoblari sun’iy bo‘lib, alohida sinovda auditoriya cheklangan postdan keyin ochiq post tekshiriladi. Bu Python sinovi Rust hisobiga kirmaydi.

## 2026-12-28 dagi parallel yuklash sinovlari

2026-12-28 holatida Linux x64 da **1 515 ta asosiy sinov** bor. Dastur uchun 1 485 ta va buyruq qatori uchun 30 ta. Shulardan 355 tasi PostgreSQL bilan ishlaydi. Rust 1.95.0 da barchasi o‘tdi. Jurnal tahlilining 3 ta alohida sinovini qo‘shganda 1 518 ta bo‘ladi.

Keyingi 18 ta sinov bir vaqtda beshta so‘rovni bajarish, oltinchisini navbatga olish, admin panel orqali limitni o‘zgartirish, ruxsatlar, sozlamalar va RAM yetmaganda ishlashni tekshiradi. 8 tasi alohida PostgreSQL sxemasidan foydalanadi. [Parallel yuklama va xotira o‘lchovlari](MUSIC_SPEED.md#beshta-faol-yuklash) alohida keltirilgan.

## 2026-12-28 dagi dastlabki MP3 bosqichi

2026-12-28 kungi mahalliy musiqa o‘zgarishlaridan keyin Linux x64 uchun **1 497 ta Rust sinovi** bor. Asosiy dasturda 1 467 ta, buyruq qatorida 30 ta. PostgreSQL talab qiladigan 347 ta sinov shu sonning ichida.

Yangi 34 ta sinovdan 19 tasi PostgreSQL va mahalliy Telegram bilan kesh, kirish ruxsati, kechikish hamda takroriy yuborishni tekshiradi. Yana 8 tasi MP4 sarlavhasiga, 6 tasi namuna olish, stek hajmi va MP3 kodlashga, bittasi jurnal maxfiyligiga tegishli. Sakkizta mavjud audio format sinovi ham kuchaytirildi. [Musiqa tezligi va o‘lchov chegaralari](MUSIC_SPEED.md) alohida berilgan.

Linux x64 da 1 497 ta asosiy sinov Rust 1.95.0 bilan `debug` rejimida hamda mahalliy `release` rejimida bajarildi. Windows’da audio va MP4 bo‘yicha 37 ta hamda PostgreSQL bilan musiqa yo‘li bo‘yicha 19 ta tanlangan sinov o‘tdi. Ular Linux soniga qo‘shilmaydi. [Jurnal tahlili](examples/music_stats.rs) uchun yana 3 ta alohida sinov bor. Ularni `cargo test --locked --example music_stats` orqali ishga tushirish mumkin. Ular guruhlash, p95, rangli jurnal satrlari va to‘liq bo‘lmagan yozuvlarni tekshiradi.

## 2026-12-25 dagi to‘plam

2026-12-25 holatiga Linux x64 uchun **1 463 ta Rust sinovi** bor. Asosiy dastur uchun 1 433 ta, buyruq qatori uchun 30 ta. Shulardan **328 tasi** alohida PostgreSQL bazasini talab qiladi.

30 ta yangi sinovdan 17 tasi navbatdagi uzilishlarni va bir xabarda bir nechta havolani tekshiradi. Ular orasida tasdiq yo‘qolishi, qayta yozish paytida birinchi tranzaksiyaning yakunlanishi, ishchi almashishi va yuborilgan faylning takrorlanmasligi bor. Yana 10 ta sinov ulashish havolasidagi to‘liq kod, kirish cheklovi va video mosligini, 3 tasi esa Instagram 403 javobidagi aniq sababni tekshiradi.

Ovozli video keshi va sekin javoblarga oid 27 ta yangi test qo‘shildi. Ular orasida eskirgan yoki ovozsiz faylni qayta ishlatmaslik, ochiq post yopilganda yuborishni to‘xtatish, Telegram javobi noaniq bo‘lganda ikkinchi nusxani yubormaslik, sifatni saqlab bir vaqtda bir nechta MP4 sarlavhasini tekshirish hamda zaxira so‘rovlar sonini cheklash bor.

Doimiy yordamchi, ishdan chiqqanda tiklanish, parallel so‘rovlar, vaqtinchalik fayllar, URL rad etilganda oqimga qaytish, `file_id` va API vaqtlari uchun tekshiruvlar qo‘shildi. [Tezlik natijalari va sinov shartlari](RUST_SPEED.md) alohida yozilgan. Haqiqiy yt-dlp bilan tarmoqsiz sinov `tests/worker_offline.py` orqali bajariladi. U Cargo hisobiga kirmaydi.

## 1 312 ta sinov qo‘shilgan dastlabki bosqich

2026-12-20 kuni Windows x64 va Linux x64 (WSL) muhitlarida bir xil **1346 ta Rust testi** o‘tdi. Har birida xatolar va o‘tkazib yuborilgan testlar soni nol. Testlar ro‘yxatini nomma-nom solishtirdik. Ikki muhitdagi takroriy bajarishlar faqat bir marta sanaldi.

| To‘plam | Avvalgi | Yangi | Jami |
| --- | ---: | ---: | ---: |
| PostgreSQL talab qilmaydigan sinovlar | 33 | 1026 | 1059 |
| PostgreSQL bilan integratsion sinovlar | 1 | 286 | 287 |
| Jami | **34** | **1312** | **1346** |

Linux’da optimallashtirilgan `release` rejimida ham aynan shu 1346 ta holat tekshirildi. Barchasi o‘tdi. Sinovlardan keyin PostgreSQL’da vaqtinchalik test sxemalari qolmadi.

## Qanday ishga tushiriladi

Rust, Cargo, FFmpeg va FFprobe kerak. FFmpeg va FFprobe buyruqlari `PATH` orqali topilishi kerak. To‘liq sinov uchun alohida PostgreSQL bazasi va unda sxema yaratish huquqiga ega foydalanuvchi kerak. Har bir yangi integratsion test o‘z sxemasi bilan ishlaydi va oxirida uni o‘chiradi. Telegram so‘rovlarini mahalliy HTTP server qabul qiladi.

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo test --locked --example music_stats
```

`cargo test --locked` Linux’da 1 160 ta testni bajaradi va PostgreSQL talab qiladigan 355 ta sinovni o‘tkazib yuboradi. Barcha testlarni bajarish uchun `TEST_DATABASE_URL` ni **alohida test bazasiga** yo‘naltiring. Quyidagi misollardagi foydalanuvchi, port va baza nomini o‘z muhitingizga moslang.

Linux uchun buyruqlar

```sh
export TEST_DATABASE_URL=postgres://mediahub_test@127.0.0.1:5432/mediahub_test
cargo test --locked -- --include-ignored
cargo test --release --locked -- --include-ignored
```

Windows PowerShell uchun buyruqlar

```powershell
$env:TEST_DATABASE_URL = 'postgres://mediahub_test@127.0.0.1:5432/mediahub_test'
cargo test --locked -- --include-ignored
```

Cargo asosiy dastur va [buyruq qatori](tests/cli.rs) uchun alohida natija chiqaradi. [Test makroslari](src/spec.rs) va [baza sinovlari](src/spec/database/mod.rs) har bir ssenariyga alohida nom beradi. Istalgan testni nomi orqali qayta ishlatish mumkin.

```sh
cargo test --locked -- --list
cargo test --locked --bin mediahub -- spec::stories::
cargo test --locked --bin mediahub -- --include-ignored db::database::queue::
cargo test --locked --bin mediahub -- --include-ignored --exact db::database::admin::exit_via_start
```

## Python’dagi 1312 soni qayerdan kelgan

[2026-10-28 dagi yozuv](VERIFICATION.md) uchun Git’dagi `33a884f` nusxasi olindi. Bu keyingi Python o‘zgarishlaridan oldingi holat. Alohida katalogda Python 3.12.10 va test bazasi bilan `python -m pytest -q -rs` qayta bajarildi.

- 85 ta fayldan 1314 ta holat topildi. Windows’da **1312 ta test o‘tdi**, 2 tasi Linux talab qildi va 13 ta ogohlantirish chiqdi. Eski hisobotda 11 ta ogohlantirish qayd etilgan.
- `test_exclusive_guard_rejects_a_second_process_on_linux` bir xil bot uchun ikkinchi jarayon ochilishini tekshiradi.
- `test_linux_process_tree_accounts_for_a_real_live_child` ishga tushirilgan yordamchi jarayon xotirasini hisoblaydi.
- Shu ikkita sinov Linux’da Python 3.12.16 bilan alohida bajarildi va ikkalasi ham o‘tdi.

Quyidagi guruhlar vazifasiga qarab ajratilgan. Har bir Python fayli jadvalda bir marta hisoblangan. Parametrlangan holatlar pytest natijalaridagi kabi alohida sanalgan.

| Python yo‘nalishi | Topildi | Windows’da o‘tdi | Nima tekshirildi |
| --- | ---: | ---: | --- |
| Admin paneli, sozlamalar va matnlar | 126 | 126 | Buyruqlar, tugmalar, foydalanuvchi holati, obuna, matn tahriri va limitlar. |
| Vebhuk va inline so‘rovlar | 130 | 130 | So‘rov siri, navbat tartibi, qayta kelgan so‘rov, inline natija va vaqtinchalik manzil. |
| Baza, ish navbati va maxfiylik | 151 | 151 | Parallel yozuvlar, kvota, uzilgan ishni tiklash, bir xabardagi bir nechta havola va tarixni tozalash. |
| Instagram, havolalar va storis | 212 | 212 | Havola shakli, ochiq media, cheklangan akkaunt, provayder javobi, karusel, muddat va format tanlash. |
| Video, fayl uzatish va kesh | 195 | 195 | MP4 audio treki, yuklash holati, hajm, vaqt tugashi, kesh va takror yuborishdan saqlanish. |
| Audio va qo‘shiq qidirish | 360 | 359 | Audio ajratish, ijrochi va nom mosligi, tanish, to‘liq qo‘shiq, yuklash va resurs chegaralari. |
| Sozlash, ishga tushirish va kuzatuv | 140 | 139 | Konfiguratsiya, ogohlantirish, TLS, jarayon xarajatlari, xizmatni ishga tushirish va joylashtirish. |
| **Jami** | **1314** | **1312** | Linux talab qilgan ikki holat yuqorida ko‘rsatilgan. |

<details>
<summary>85 ta Python fayli bo‘yicha to‘liq hisob</summary>

Fayllarning asl yo‘li `tests/test_<nom>.py`. Qavs ichida fayldagi jami holatlar soni berilgan.

**Admin paneli, sozlamalar va matnlar**

`admin_panel` (51), `admin_reply_keyboard` (4), `admin_routing` (2), `channels` (16), `force_sub` (15), `help_runtime_limits` (2), `media_caption` (6), `menu_button` (3), `runtime_settings` (4), `text_formatting` (6), `text_sections` (7), `user_tracking_cache` (10).

**Vebhuk va inline so‘rovlar**

`inline` (68), `polling_disabled` (3), `webhook` (32), `webhook_inbox` (27).

**Baza, ish navbati va maxfiylik**

`atomic_admission` (62), `concurrency_capacity` (13), `db_retry` (9), `job_recovery` (9), `multi_link` (12), `privacy_archive_removed` (12), `privacy_migration` (2), `queue_latency` (11), `rate_limit_retention` (2), `scheduler` (5), `worker_resilience` (3), `worker_speed` (4), `worker_state` (7).

**Instagram, havolalar va storis**

`carousel_thumbnail_recovery` (7), `empty_media_response` (27), `extractor_resilience` (36), `fast_path` (18), `instaloader_fallback` (10), `models` (1), `no_video_formats_regression` (2), `public_audio_recovery` (21), `public_stories` (17), `resolve_result` (2), `stories` (20), `story_cache` (23), `story_extractor` (3), `validation` (17), `video_quality` (8).

**Video, fayl uzatish va kesh**

`cache_concurrency` (17), `file_cache_worker` (5), `media_cache` (8), `mp4_audio` (55), `resolve_cache` (5), `status_cleanup` (14), `stream_runtime` (6), `streaming_delivery` (41), `upload_heartbeat` (3), `video_delivery` (30), `video_tools` (11).

**Audio va qo‘shiq qidirish**

`audio_cover` (5), `audio_delivery` (17), `audio_mode` (13), `audio_optimization` (15), `audio_process_memory` (3), `audio_recovery` (23), `audio_resources` (3), `fast_full_music` (22), `full_music_pipeline` (13), `full_music_service` (52), `full_music_ui` (45), `music_queue` (7), `music_recognize_worker` (29), `music_runtime_limits` (20), `music_service` (25), `music_source_attribution` (4), `music_source_client` (7), `music_source_reuse` (2), `music_ui` (41), `post_audio` (14).

**Sozlash, ishga tushirish va kuzatuv**

`alerts` (16), `config` (14), `deploy_script` (18), `expected_media_alerts` (24), `http_tls` (6), `logging_config` (1), `resource_efficiency` (7), `shared_transport` (3), `speed_optimizations` (3), `webhook_deploy` (48).

</details>

## Yangi Rust testlari

Rust sinovlari Python’dagi foydalanuvchi holatlari, avval aniqlangan xatolar va Rust kodining o‘ziga xos chegaralaridan tuzildi. Masalan, bir xil storis qoidasi uchta provayderning turlicha JSON javoblarida tekshiriladi. Har bir tahrirlanadigan matnning saqlanishi, panelda yangilanishi va qayta tiklanishi haqiqiy bazada sinovdan o‘tadi.

| Fayl | Yangi test | Nima tekshiriladi |
| --- | ---: | --- |
| [`src/spec/links.rs`](src/spec/links.rs) | 105 | Post, Reel, TV, storis va share havolalari, takrorlar va noto‘g‘ri manzillar |
| [`src/spec/access.rs`](src/spec/access.rs) | 89 | Yopiq akkaunt, yosh va auditoriya cheklovi, CDN manzili, cookie ruxsati |
| [`src/spec/stories.rs`](src/spec/stories.rs) | 113 | Instagram, StorySaver va InSnoop javoblari, muallif, muddat va maxfiylik |
| [`src/spec/posts.rs`](src/spec/posts.rs) | 78 | Post, rasm va karusel tartibi, ovozli formatni tanlash, muqova |
| [`src/spec/provider.rs`](src/spec/provider.rs) | 65 | Mahalliy HTTP serverdagi Instagram so‘rovlari, sessiya va xatolar |
| [`src/spec/headers.rs`](src/spec/headers.rs) | 75 | MP4 bloklari, video o‘lchamlari, audio treki va qisman javob hajmi |
| [`src/spec/transfer.rs`](src/spec/transfer.rs) | 45 | Fayl oqimi, chegaralangan hajm, uzilish, MIME turi va Range javoblari |
| [`src/spec/recordings.rs`](src/spec/recordings.rs) | 93 | Ijrochi va trek nomi, qo‘shiq varianti, manba tanlash va audio tugmalari |
| [`src/spec/sound.rs`](src/spec/sound.rs) | 21 | Haqiqiy FFmpeg va FFprobe, buzilgan fayl, ovoz izi, parallel ishlar |
| [`src/spec/delivery.rs`](src/spec/delivery.rs) | 56 | Fayl ID’si, HTML, URL orqali yuborish va Telegram API javoblari |
| [`src/spec/tickets.rs`](src/spec/tickets.rs) | 39 | Vaqtinchalik URL, so‘rovlar soni, amal qilish muddati, band server |
| [`src/spec/webhook.rs`](src/spec/webhook.rs) | 45 | Webhook siri, HTTP so‘rovi va xabarlarni chatlar bo‘yicha tartiblash |
| [`src/spec/cache.rs`](src/spec/cache.rs) | 24 | Kesh hajmi, saqlash muddati, botlar ajratilishi va parallel so‘rovlar |
| [`src/spec/settings.rs`](src/spec/settings.rs) | 111 | Muhit sozlamalari, chegaraviy qiymatlar, portlar va ruxsatlar |
| [`src/spec/templates.rs`](src/spec/templates.rs) | 37 | Matn uzunligi, xabar shablonlari va o‘rinbosar maydonlar |
| [`tests/cli.rs`](tests/cli.rs) | 30 | Dastur faylini alohida jarayonda ishga tushirish, oflayn tekshiruvlar |
| [`src/spec/database/admin.rs`](src/spec/database/admin.rs) | 114 | 41 ta matn, 9 ta limit, tahrir, eskirgan tugmalar va ommaviy xabarlar |
| [`src/spec/database/channels.rs`](src/spec/database/channels.rs) | 34 | Kanal nomi yoki ID’si, taklif havolasi, a’zolik va qayta tekshirish |
| [`src/spec/database/bot.rs`](src/spec/database/bot.rs) | 20 | Kunlik va daqiqalik limit, buyruqlar, klaviatura, bir nechta havola |
| [`src/spec/database/inbox.rs`](src/spec/database/inbox.rs) | 24 | Takroriy webhook, chat ichidagi ketma-ketlik va uzilgan ishni tiklash |
| [`src/spec/database/queue.rs`](src/spec/database/queue.rs) | 34 | Navbat sig‘imi, atomik yozish, bir ishni bitta ishchi olishi va yakunlash |
| [`src/spec/database/delivery.rs`](src/spec/database/delivery.rs) | 30 | Keshni yangilash, parallel yuborish, karusel, status va asl xabarni o‘chirish |
| [`src/spec/database/inline.rs`](src/spec/database/inline.rs) | 16 | Inline natijalari, 50 talik chegara va shaxsiy chatga o‘tish |
| [`src/spec/database/maintenance.rs`](src/spec/database/maintenance.rs) | 14 | Migratsiyalar, saqlash muddati, eski tarixni tozalash va baza huquqlari |
| **Jami** | **1312** | 1026 ta bazasiz va 286 ta baza bilan |

## Sinovlarda topilgan va tuzatilgan xatolar

- Admin ommaviy xabar yozishni boshlagach, `/start` yoki `/help` yuborishi kutilayotgan amalni bekor qiladi. Keyingi suhbat xabari ommaviy yuborishga tushmaydi.
- O‘chirilgan sozlama yoki endi ochib bo‘lmaydigan panel tugmasi bazani o‘zgartirmaydi. Kanal qo‘shishda `@nom`, `t.me/nom` va raqamli ID tekshiriladi.
- Storis muallifi, yaqin do‘stlarga cheklov va amal qilish muddati turli provayderlarda tekshiriladi. Yaroqsiz nusxa keyin keladigan yaroqli elementni berkitmaydi.
- Video tanlashda ovozi tasdiqlangan variant ustun turadi. Buzilgan MP4 sarlavhasi videoni xato ravishda ovozsiz deb belgilashga sabab bo‘lmaydi.
- Telegram javobida natija bo‘lmasa, yuborish tasdiqlanmaydi. Noaniq javobdan keyin takror yuborish cheklangan. Band inline server qayta urinish uchun berilgan imkoniyatni sarflamaydi.
- Kesh to‘lganda mavjud kalitni yangilash boshqa yozuvni bekorga chiqarib yubormaydi. Nol muddatli yozuv avvalgi qiymatni bekor qiladi.

## Tezlikni qanday talqin qilish kerak

Bir xil 10 000 ta sun’iy xabardan URL ajratish, takrorlarni olib tashlash va havolani tekshirish Linux’da o‘lchandi. Python 3.12.16 dagi `extract_urls` va `validate_instagram_url` funksiyalari Rust 1.100.1 ning optimallashtirilgan `media::links` funksiyasi bilan solishtirildi. Har bir xabardagi qabul va rad javoblari tartibi taqqoslandi. Har muhitda 10 marta o‘lchanib, mediana olindi. Fayllarni o‘qish, jarayonni ishga tushirish va tarmoq vaqti chiqarib tashlandi.

| 10 000 ta xabar | Python | Rust | Vaqtlar nisbati |
| --- | ---: | ---: | ---: |
| Turli manzillar | 59,13 ms | 5,76 ms | 10,27× |
| Takroriy manzillar | 40,63 ms | 5,43 ms | 7,48× |

Bitta xabardagi farq taxminan 3,5–5,3 mikrosekund. Bu o‘lchov foydalanuvchiga video yetib borish tezligini ko‘rsatmaydi. Barcha Rust va Python testlarining umumiy vaqtini o‘zaro solishtirish ham noto‘g‘ri xulosa berishi mumkin, chunki testlar turli ishlarni bajaradi.

## Qamrov chegaralari

Testlar soni teng bo‘lsa ham, vazifalar bo‘yicha taqsimot farq qiladi. Python’dagi Instaloader, alohida audio jarayonlari, Linux xotira nazorati va eski deploy skriptlariga xos ssenariylar Rustga birma-bir ko‘chirilmadi. Rustda uchta storis provayderi, MP4 sarlavhalari, buyruq qatori, Telegram va PostgreSQL holatlariga alohida e’tibor berildi.

Sinovlarda PostgreSQL 18.7 va haqiqiy FFmpeg hamda FFprobe ishladi. WSL’dagi dastlabki tekshiruv Windows’dagi media vositalarini chaqirdi. WSL’dagi `release` sinovida Linux uchun FFmpeg 7.0.2 va Windows uchun FFprobe ishladi. Tashqi servislar uchun oldindan tayyorlangan javoblar va mahalliy HTTP serverlar ishlatildi. Haqiqiy Telegram botiga xabar yuborilmadi. Jonli Instagram, Shazam, YouTube, hostingdagi yuklama va foydalanuvchiga yetkazish vaqti bu sinovlar bilan tasdiqlanmaydi.
