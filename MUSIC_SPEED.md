# MediaHub’da qo‘shiq topish va MP3 tezligi

2026-12-28 kuni Linux x64 (WSL) muhitida `fbd815c` bilan mahalliy Rust versiyasini solishtirdik. **Birinchi yuborish 4,99 soniyadan 3,28 soniyaga, takroriy yuborish 417 ms dan 29 ms ga tushdi.** Bu mahalliy tajriba. AlwaysData, tashqi servislar va telefonga yuklashning haqiqiy vaqtini undan chiqarib bo‘lmaydi.

## Tugma bosilgandan keyingi vaqt

Har bir versiyada 14 tadan yangi video va yangi trek, keyin o‘sha tugma uchun 14 tadan kesh so‘rovi berildi. Dastlab yetti juftlikda eski versiya, keyingi yetti juftlikda yangi versiya birinchi ishladi. Jadvaldagi vaqtlar medianalar. O‘lchov mahalliy webhookga so‘rov yuborishdan Telegram o‘rnidagi HTTP server `sendAudio` javobini tayyorlaguncha davom etdi.

| Holat | `fbd815c` | Mahalliy Rust | Kutish qisqarishi |
| --- | ---: | ---: | ---: |
| Birinchi marta, kesh bo‘sh | 4 991 ms | 3 281 ms | 34,3% |
| Shazam natijasi va Telegram `file_id` saqlangan | 417 ms | 29 ms | 93,0% |

Birinchi yuborish vaqtlari eski versiyada 4 884–5 512 ms, yangisida 3 157–3 916 ms bo‘ldi. Takroriy yuborish eski versiyada 407–426 ms, yangisida 22–687 ms bo‘ldi. Yangisida 14 tadan 13 tasi 36 ms ichida tugadi. Eng sekinida 666 ms audio ishlovidan oldin, 19 ms esa audio ishlovida o‘tdi. Bu urinish ham hisobga kiritilgan. Keyingi o‘lchovlar uchun dastlabki kutish `inbox_ms` va `access_ms` ga ajratildi.

## Vaqt nimaga sarflandi

Quyidagi jadval yangi versiyada kesh bo‘sh bo‘lgan 14 ta so‘rovni ko‘rsatadi. Bitta satrda bir necha bosqich berilganda vaqtlar ham shu tartibda. Medianalar yig‘indisi umumiy medianaga teng bo‘lishi shart emas.

| Bosqich | Mediana | Talqin |
| --- | ---: | --- |
| Audio ishlovigacha, postni tekshirish | 10 / 38 ms | Webhook, kirish huquqi va post metama’lumotlari |
| Natija keshi, og‘ir ish navbati | 13,5 / 3 ms | SQL orqali natijani o‘qish va saqlash, ishchi ajratish |
| Videodan kerakli qismni olish | 492 ms | 6 465 206 baytdan odatda 2 618 168 bayt o‘qildi |
| Namuna, Rust’da raqamli iz | 41,5 / 6 ms | FFmpeg 12 soniya, 16 kHz, mono PCM beradi. Izni Rust hisoblaydi |
| Shazam javobi | 183 ms | Sinov serveri ataylab 180 ms kutdi |
| Qidiruv, audio olish | 448,5 / 498,5 ms | Ikki alohida yt-dlp jarayoni. YouTube tarmog‘i o‘rniga mahalliy javoblar ishladi |
| Davomiylikni aniqlash | 3 ms | WebM konteynerining sarlavhasi Rust’da o‘qildi |
| Audioni ochish va MP3 yozish | 824,5 ms | Ichida dekoder 505,5 ms, MP3 kodlovchisi 764,5 ms ishladi. Ular bir vaqtda ishlaydi |
| Tayyor MP3’ni qayta o‘qish | 124,5 ms | Rust dekoderi paketlar sonini, namuna chastotasini va kanallarni tekshirdi |
| Telegramga fayl uzatish | 491 ms | Multipart ma’lumotlarini qabul qilish, sinov serverida ajratish va javobni kutish |

Bu sharoitda eng ko‘p vaqt yt-dlp’ning ikki marta ishga tushishi va audio tayyorlashga ketdi. Jonli serverda qaysi bosqich ustunligini aniqlash uchun quyidagi jurnal maydonlari kerak. `fbd815c` da musiqa bo‘yicha bunday bo‘linma yo‘q.

Sekin tarmoqda kutish ancha cho‘zilishi mumkin. [Standart sozlamalarda](src/config.rs) video, namuna va tanish uchun `MUSIC_TIMEOUT_SECONDS=60`. Trek topilgach, fayl keshi, qidiruv, uchta nomzodgacha tekshirish va yuborish birgalikda `MUSIC_FULL_TIMEOUT_SECONDS=180` ichida bajariladi. Qidiruvning o‘z chegarasi 40 soniya. Boshlang‘ich navbat va postga kirishni tekshirish bu muddatlardan oldin keladi. Bular kutishning yuqori chegaralari. Har bir so‘rov shu vaqtni sarflamaydi.

## Ikki foydalanuvchi bir paytda so‘rasa

Avval bitta trekni keshga joyladik. Keyin birinchi foydalanuvchi boshqa videoni yubordi. Shazamga so‘rov jo‘natilgan paytda ikkinchi foydalanuvchi tayyor trekni so‘radi. Har bir sozlamada olti marta tekshirdik. Dastlabki uchlikda avval bitta, keyingi uchlikda avval ikkita so‘rovga ruxsat berildi. Og‘ir ishlov va yuklash chegaralari ikkala holatda ham `AUDIO_CONCURRENCY=1` va `MUSIC_FULL_CONCURRENCY=1` bo‘ldi.

| `MUSIC_CONCURRENCY` | Yangi trek | Tayyor trek | Tayyor trekning navbatdagi vaqti |
| --- | ---: | ---: | ---: |
| 1, avvalgi standart | 3 107 ms | 2 531 ms | 2 453 ms |
| 2 | 3 055,5 ms | 27,5 ms | 0 ms |

Jadvaldagi vaqtlar medianalar. Tayyor trekda ikkinchi Shazam yoki YouTube so‘rovi bajarilmadi. Bu o‘lchovda faqat dastlabki qabul limiti o‘zgartirildi.

## Beshta faol yuklash

Shaxsiy chatda `/admin → ⚙️ Limitlar → 🎵 Bir vaqtdagi qo‘shiqlar` bo‘limini oching. 1 dan 5 gacha son tanlansa, bot audio so‘rovlari, YouTube va audio ishlovi limitlarini bitta amalda saqlaydi. `🔄 Yangilash` faol va kutayotgan so‘rovlarni ko‘rsatadi. Limit oshirilsa, kutayotganlar bo‘sh o‘rinlardan foydalanadi. Limit tushirilsa, boshlangan ishlar oxirigacha boradi. Botni qayta ishga tushirish shart emas.

- `MUSIC_CONCURRENCY`, `MUSIC_FULL_CONCURRENCY` va `AUDIO_CONCURRENCY` standart qiymatlari 5. Oldingi admin sozlamalari muhit qiymatlaridan ustun. “Qo‘shiqni topish” va “Video audiosi” bir xil navbatdan foydalanadi. Har bir foydalanuvchi bir vaqtda bitta so‘rov yubora oladi. Daqiqalik cheklovlar alohida saqlanadi.
- `WEBHOOK_UPDATE_WORKERS=8` bo‘lganda ko‘pi bilan 7 ta ishchi audio so‘rovini oladi. Beshta ish ketayotganda keyingi ikkita so‘rov ichki navbatda, undan keyingilari PostgreSQL’da kutishi mumkin. Shu tariqa admin buyruqlariga ham joy qoladi. `/health` dagi `music_slots.waiting` ichki navbatni sanaydi.
- `USE_RAM_TEMP=true` va `AUDIO_RAM_MAX_MB=192` Linux’da vaqtinchalik audio fayllar uchun umumiy chegara beradi. Hajm noma’lum yoki joy yetarli bo‘lmasa, bot `TEMP_DIR` dan foydalanadi. `0` yoki `USE_RAM_TEMP=false` fayllarni diskka yo‘naltiradi. [Xotira tekshiruvi](src/scratch.rs) qo‘shimcha yt-dlp jarayonlarini boshlashda 64 MiB zaxira va har bir jarayon uchun 64 MiB hisobga oladi. Bu hisoblash dastur va yordamchilar sarflaydigan jami RAMni cheklamaydi.
- `/health` dagi `music_slots` uchala limit va faol ishlarni, `audio_memory` esa vaqtinchalik fayllarga band qilingan zaxirani va kuzatilayotgan yordamchilar sonini beradi. `music timing` jurnalida `ram_dirs` va `disk_dirs` har bir so‘rovda ishlatilgan papkalarni sanaydi.

### Navbat va RAM sinovi

Alohida tajribada 10 nafar turli foydalanuvchi keshda yo‘q treklarni bir vaqtda so‘radi. Chegaralarni 5, 2, 2, 5 tartibida tekshirdik. Har safar uchala limit bir xil edi. Quyidagi vaqt oxirgi MP3 yuborilguncha o‘lchandi.

| Faol ishlar chegarasi | 1-sinov | 2-sinov | O‘rtacha |
| --- | ---: | ---: | ---: |
| 2 | 14 231 ms | 14 901 ms | 14 566 ms |
| 5 | 8 163 ms | 7 714 ms | 7 938,5 ms |

10 ta ishni tugatish vaqti **45,5% ga qisqardi**. CPU bir nechta ishga taqsimlangani sababli birinchi javob 2 ta o‘rinda 2,78–3,04 soniya, 5 ta o‘rinda 3,72–4,28 soniya oldi. Bitta foydalanuvchining vaqti ham shu foizga qisqaradi deb bo‘lmaydi.

Alohida 6 ta so‘rovda 5 tasi faol, 1 tasi navbatda bo‘ldi. Har bir rejim bir martadan tekshirildi.

| Vaqtinchalik fayllar | 6 ta ish vaqti | RAM / diskda yaratilgan papkalar |
| --- | ---: | ---: |
| 192 MiB gacha | 6 427 ms | 12 / 0 |
| 12 MiB gacha | 7 814 ms | 2 / 10 |
| Faqat disk | 7 811 ms | 0 / 12 |

192 MiB rejimida eng katta zaxira 187,4 MiB, kuzatilgan fayllar hajmi ko‘pi bilan 26,8 MiB bo‘ldi. Rust va uning bevosita yordamchilari uchun o‘lchangan eng yuqori jami PSS 222,5 MiB. Bunga PostgreSQL, doimiy Instagram yordamchisi va vaqtinchalik fayllar kiritilmagan. Yakunda faol va kutayotgan ishlar, band zaxira va kuzatilayotgan yordamchilar soni nolga qaytdi. 7 ta sinovdagi 58 ta audio bir martadan yetkazildi va tekshirildi.

Bu Linux (WSL) tajribasida disk sifatida Windows bo‘limi ishlatildi. Quyida bayon qilingan sun’iy audio, mahalliy HTTP javoblari va haqiqiy Rust ishlovi qo‘llandi. AlwaysData disk tezligi, serverdagi xotira hamda tashqi xizmatlar vaqti alohida o‘lchanadi.

## Koddagi o‘zgarishlar

- [Tugma va ruxsat](src/ui.rs). Telegram tugma bosilganini tasdiqlayotgan paytda bot foydalanuvchi va obunani tekshiradi. Faqat botning o‘z klaviaturasidagi haqiqiy tugma shaxsiy chatda ishlaydi. Postga kirish huquqi keshdan foydalanishdan oldin tekshiriladi.
- [Navbat va kesh](src/audio.rs). Ish boshida kerak bo‘ladigan beshta sozlamaning keshda yo‘qlari bitta so‘rovda olinadi. Oraliq xabar standart holatda 900 ms dan keyin chiqadi. Xabar yuborish, tahrirlash yoki o‘chirish uchun tayyor audioni kutdirish shart emas. Bir xil ekani tasdiqlangan yagona ochiq video uchun `/p/` va `/reel/` bir natijani ishlatishi mumkin. Sessiya, karusel va tasdiqlanmagan video bundan mustasno. Telegram aniq 400 qaytarsa eski fayl identifikatori olib tashlanadi. Noaniq javobda audio ikkinchi marta yuborilmaydi.
- [MP4 oqimi](src/extract.rs) va [sarlavha](src/mp4.rs). Hajmi ma’lum, ovozli, kamida 24 soniyali ochiq videoda boshidagi 256 KiB ichidan to‘liq `moov` topilsa, dastlab 16 soniyaga yetishi taxmin qilingan qism olinadi. Bu qismdan aniq 384 000 bayt PCM chiqishi shart. Qism yetmasa, o‘sha javob oxirigacha o‘qiladi. Birinchi izdan moslik chiqmasa, ikkinchi 12 soniya tekshiriladi.
- [Qidiruv](src/audio.rs). Rust nom, ijrochi va davomiylikni tekshiradi. Natijalar saralanib, takroriy video identifikatorlari olib tashlanadi. Eng ko‘pi bilan uchta alohida nomzod sinab ko‘riladi. Tanlangan manbani qidirish va faylini olish uchun avvalgidek tashqi yt-dlp CLI ishlatiladi.
- [MP3 yaratish](src/mp3.rs). «Video audiosi» ham, topilgan to‘liq trek ham Rust’dagi `rusty_mp3` orqali 160 kbit/s MP3 bo‘ladi. Odatdagi AAC, Opus, MP3, WAV va FLAC kirishlarini Symphonia va Opus adapteri o‘qiydi. Davomiylik metama’lumotda bo‘lmasa FFprobe, qo‘llanmaydigan format yoki namuna chastotasi uchun FFmpeg xom PCM beradi. Shazamga yuboriladigan [raqamli iz](src/fingerprint.rs) Rust’da hisoblanadi. Bu iz uchun 16 kHz namuna olishda FFmpeg ishlatiladi.
- **Xotira va sifat.** Kamida 60 soniyalik to‘liq trekda tizim bir nechta yadro ajrata olsa, dekoder va MP3 kodlovchisi parallel ishlaydi. Oraliq navbat ikki PCM paketi bilan cheklangan. Bitta yadro yoki qo‘shimcha oqim ochilmaganda ishlov ketma-ket bajariladi. Faylning hajmi, to‘liq trekning e’lon qilingan davomiyligi bilan farqi (0,25 soniyadan kichik) va yakuniy MP3 to‘liq o‘qilishi tekshiriladi. Vaqt tugashi yoki bekor qilish signali ishlovni to‘xtatadi. [Telegramga uzatish](src/telegram.rs) fayldan oqim orqali bajariladi.

## Qo‘shimcha tekshiruvlar

* Eski FFmpeg yo‘li aynan shu uch daqiqalik audioda yetti marotaba alohida o‘lchandi. Kirishni ochish va MP3 yozish medianasi 1 389 ms, tekshirish 249 ms bo‘ldi. Rust versiyasining boshqa to‘rtta juft sinovida dekodlash va MP3’ga o‘tkazish ketma-ket 1 422 ms, parallel 824 ms oldi. Ikki Rust yo‘li bir xil 3 601 440 baytli fayl berdi. Mustaqil FFprobe 48 kHz, stereo va 160 kbit/s ko‘rsatdi. FFmpeg `-xerror` bilan faylni oxirigacha o‘qidi.
* Birinchi namuna topilmagan va `MUSIC_FULL_VERIFY_IDENTITY=true` bo‘lgan ikkita qo‘shimcha sinovda har safar 4 ta iz tekshirildi. Ikki versiyada ham izlar bir xil chiqdi va video uchun bittadan asosiy HTTP so‘rov ketdi. Vaqt medianasi 6 063 ms dan 5 229 ms ga tushdi. Bu rejimda qo‘shiqning choragi va o‘rtasidan yana namuna olinadi. Tekshirilgan AlwaysData versiyasida `full_music_verification=metadata` bo‘lgan.
* 40 soniyalik «Video audiosi» uchun uchta yakuniy takrorda birinchi yuborish 2 044 ms dan 1 873 ms ga, keshdan qaytarish 290 ms dan 29 ms ga tushdi. Unga Shazam va YouTube kerak bo‘lmadi.
* Asosiy tajribada Rust jarayonining eng yuqori rezident xotirasi avval 16 540 KiB, yangi versiyada 19 888 KiB bo‘ldi. Bunga alohida FFmpeg, yt-dlp, PostgreSQL yoki operatsion tizim keshining xotirasi kirmaydi. Serverdagi parallel so‘rovlar chegaralari o‘zgartirilmadi.
* Rust 1.95 ning `debug` sinovida kodlovchi holatini Telegram vazifasida olib yurish video sinovida stekni to‘ldirdi. Kodlovchi endi `spawn_blocking` ichida yaratiladi. `mp3` funksiyasining asinxron holati 19 696 baytdan 1 160 baytga, umumiy ishchi holati 97 528 baytdan 51 576 baytga tushdi. Stek chegarasi oshirilmadi. Bu o‘lchamlar aynan shu kompilyator va sinov rejimiga tegishli.

* Yakuniy tuzatishdan keyingi ikki alohida taqqoslashda raqamli izlar yana bir xil chiqdi. Yangi versiyada ilk yuborish medianasi 3 205,5 ms, keshdan yuborish 33 ms bo‘ldi. Ular yuqoridagi 14 ta asosiy o‘lchovga qo‘shilmagan. Alohida `taskset -c 0` sinovida bitta yadro bilan `parallel=false` qayd etildi. Konvertatsiya 1 412 ms oldi. MP3 faylining SHA-256 qiymati parallel nusxaga mos keldi.

## Serverda kechikish sababini o‘qish

[Musiqa jurnali](src/music_timing.rs) ochiq postga ruxsat tasdiqlangan so‘rov uchun `music timing` yozadi. `mode="song"` to‘liq qo‘shiq qidiruvini, `mode="post"` video audiosini bildiradi. Ularni hamda `route="upload"`, `"file_id"`, `"text"` va `"failed"` natijalarini alohida guruhlash kerak. Har bir guruhda mediana va eng sekin 5 foiz chegarasini (p95) solishtirish foydali. Jurnalga foydalanuvchi, trek nomi, manzil, audio izi yoki Telegram fayl identifikatori yozilmaydi. Sessiya orqali olingan media uchun bunday yozuv chiqarilmaydi.

| Maydonlar | Vaqt katta bo‘lsa nimani tekshirish kerak |
| --- | --- |
| `webhook_to_api_ms`, `before_audio_ms`, `inbox_ms`, `access_ms` | Birinchisi webhookni bazaga saqlash boshlanishidan Telegram tasdig‘igacha. Audio boshlanishigacha bo‘lgan vaqtni PostgreSQL va update ishchisini kutish hamda foydalanuvchi va obuna tekshiruvi bo‘yicha ajratish mumkin. Boshlang‘ich vaqt saqlanmagan bo‘lsa, tegishli maydon chiqmaydi. |
| `admission_ms`, `queue_ms`, `heavy_queue_ms`, `youtube_queue_ms` | Sozlamalar va band ishchilar. Standart `music_concurrency`, `audio_concurrency`, `music_full_concurrency` qiymatlari 5 tadan. Avval CPU, xotira va bir paytda kelgan so‘rovlar sonini tekshirish kerak. |
| `resolve_ms`, `metadata_hit`, `source_lock_ms`, `result_cache_ms`, `result_hit` | Instagramdan qayta ma’lumot olish, o‘sha manbani kutish va oldingi tanish natijasi. Ruxsat tekshiruvi saqlanadi. |
| `video_ms`, `video_bytes`, `sample_ms`, `samples` | CDN tezligi, yetarli namuna uchun o‘qilgan hajm va necha marta namuna olingani. Qo‘shimcha urinish yoki tekshiruv bo‘lsa vaqtlar jamlanadi. |
| `fingerprint_ms`, `shazam_ms`, `shazam_calls`, `verify` | Mahalliy raqamli iz va tashqi javob alohida. Ikkinchi parcha hamda qo‘shimcha tasdiqlar so‘rovlar sonini ko‘paytiradi. |
| `song_lock_ms`, `file_cache_ms`, `file_api_ms` | O‘sha qo‘shiq tayyor bo‘lishini kutish, fayl keshini tekshirish, `file_id` bilan yuborish. `post` rejimida keshdan yuborish vaqti `file_cache_ms` ichida. |
| `search_ms`, `download_ms`, `candidates`, `attempts` | yt-dlp ishga tushishi, qidiruv va haqiqiy tarmoqda manba javobi. Bir necha nomzod sinalgan bo‘lsa, har birining vaqti qo‘shiladi. |
| `probe_ms`, `transcode_ms`, `decode_ms`, `mp3_ms`, `validate_ms` | Davomiylikni topish, audio tayyorlash va tekshirish. `decode_ms` va `mp3_ms` muvaffaqiyatli konvertatsiyaning ichki o‘lchovlari. `parallel=true` bo‘lsa ular ustma-ust tushadi. `probe_fallback` va `decoder_fallback` tashqi o‘qish vositasi kerak bo‘lganini bildiradi. |
| `upload_ms`, `text_ms`, `total_ms`, `failure` | Fayl uzatish, faqat nom qaytarish, audio amalining vaqti va xato bosqichi. API tasdig‘idan keyingi kesh yozish va oraliq xabarni o‘chirish foydalanuvchining audio kutish vaqtiga qo‘shilmaydi. |

## Jurnalni Rust orqali tahlil qilish

[music_stats](examples/music_stats.rs) jurnalni standart kirishdan o‘qiydi. Ishlayotgan botning tokeni yoki bazaga ulanish talab qilinmaydi. Quyidagi buyruqda `bot.log` o‘rniga yangi versiya jurnalining mahalliy nusxasini ko‘rsating.

```sh
cargo run --quiet --locked --example music_stats < bot.log
```

PowerShell’da `Get-Content -Encoding UTF8 bot.log | cargo run --quiet --locked --example music_stats` ishlaydi.

Dastur rejim, yuborish usuli va qo‘shimcha tekshiruv sozlamasini ajratadi. Har bir satrda o‘lchovlar soni, mediana va p95 millisoniyada ko‘rsatiladi. Masalan, 100 ta so‘rovda p95 eng tezidan boshlab sanalganda 95-o‘rindagi vaqt. 20 tadan kam so‘rovda p95 eng katta qiymatga teng. Yetishmagan maydon hisobga kirmaydi. Faqat nollardan iborat ichki bosqichlar ko‘rsatilmaydi. Avval `webhook_to_api_ms`, keyin `queue_ms`, `video_ms`, `shazam_ms`, `search_ms`, `download_ms`, `transcode_ms` va `upload_ms` ni solishtiring. Ichki va umumiy vaqtlarni bir-biriga qo‘shmang.

## Tajriba shartlari

Linux `release`, PostgreSQL va haqiqiy Rust webhook ishladi. Sinov videosi 40 soniyalik, boshida `moov` bo‘lgan MP4, AAC audio va sun’iy tasvirdan iborat. Uch daqiqalik stereo WebM Opus fayli uchun 48 kHz chastotada 777 urug‘i bilan sun’iy pushti shovqin yaratildi. Har bir yangi so‘rov uchun video kodi va trek kaliti yangilandi. Unga boshqa sinov foydalanuvchisi nomidan darhol kesh so‘rovi berildi.

Ikki alohida sinov nusxasida Instagram CDN va Shazam manzillari mahalliy serverga yo‘naltirildi. Telegram ham mahalliy server bo‘ldi. Instagram metama’lumotlari tayyor javobdan olindi. Haqiqiy yt-dlp 2026.08.19 ishga tushdi, qidiruv va HTTP yuklash o‘rniga o‘nta sun’iy natija hamda mahalliy fayl ishlatildi. Ommaviy tarmoqdan musiqa olinmadi va Telegram foydalanuvchilariga xabar yuborilmadi. Sinov manzillari ishlaydigan bot kodiga kiritilmadi.

Server video uchun har 64 KiB da 12 ms kutdi. Tugma tasdig‘i 60 ms, oraliq xabar 200 ms, uni tahrirlash 120 ms, Shazam javobi 180 ms, yangi audio tasdig‘i 110 ms va tayyor `file_id` javobi 15 ms qilib berildi. Haqiqiy server va foydalanuvchi telefonidagi vaqtlar boshqacha bo‘lishi mumkin.

[Sinovlar hisoboti](TESTS.md) to‘liq to‘plamni tavsiflaydi. Alohida sinov PostgreSQL bazasi `TEST_DATABASE_URL` orqali berilganda quyidagi buyruqlar audio, kesh va MP4 yo‘llarini tekshiradi.

```sh
cargo test --release --locked --bin mediahub -- --include-ignored --test-threads=1 audio:: db::database::music:: mp4::headers::mp4_music
cargo test --release --locked --bin mediahub -- --ignored --nocapture db::database::music::loopback_music_cache_latency
```
