# MediaHub tezligi va sinov tartibi

Python uchun kirish nuqtasi `python -m app.webhook`. Rust kodi `src/` va `assets/` ichida.
Rust uchun [tezlik sozlamalari](RUST_SPEED.md) va `docker-compose.rust.yml` bor. Asosiy `docker-compose.yml` va `deploy.sh` Python uchun.
Bitta bot tokeni bilan ikkala versiyani bir vaqtda ishlatmang.

## Yuklash yo‘li

- Python ochiq Reel va postlar uchun ko‘pi bilan ikkita bo‘sh anonim yt-dlp ulanishini saqlaydi.
  Har bir ulanishdan bir paytda bitta ish foydalanadi. 10 daqiqa ishlatilmagan, xato bergan
  yoki akkaunt cookie fayliga ega bo‘lgan ulanish qayta ishlatilmaydi. Yangi havola uchun
  manba yana tekshiriladi. Story sessiyalari alohida qoladi.
- Rust yuklash jarayonidagi yordamchi xabarni tahrirlash tugashini kutib qolmaydi.
  Fayl yuborilganiga ishonch bo‘lmasa, avtomatik qayta yuborish yo‘q.
- Rust botida `INSTAGRAM_STREAM_FIRST=true` standart qiymat. Python’da `false`. `true`
  qiymatini tanlasangiz, mos ochiq bitta MP4 uchun birinchi javobdagi baytlar
  tekshiriladi va shu oqim davom ettiriladi. Fayl oxiridagi treklar uchun qo‘shimcha
  chegaralangan so‘rov kerak bo‘lishi mumkin. Audio, Story va albomlar odatdagi
  tekshiruvlardan o‘tadi. Ochiq oqim umumiy keshga yozilmaydi.
- Rust versiyasida Telegram URL orqali faylni o‘zi olishi mumkin bo‘lgan holatlarda
  oqim rejimi server trafikini ko‘paytirishi mumkin. Trafik va vaqtni alohida solishtiring.
  Birinchi o‘qish uchun eng ko‘pi 25 soniya ajratiladi. Bundan kichik
  `DOWNLOAD_TIMEOUT_SECONDS` qiymati ustun turadi. Keyingi MP4 sarlavha
  tekshiruvi uchun 8 soniyalik chegara bor.

Rust `INSTAGRAM_STREAM_FIRST=false` rejimida MP4 boshini tekshirayotganda `mdat` bloki
262 144 baytlik chegaragacha yoki undan keyingacha cho‘zilishini aniqlasa,
shu joyda tekshiruvni tugatadi. Bu oraliqda `moov` uchun joy qolmaydi.
Avvalgidek treklar nomaʼlum bo‘lib qoladi va kerak bo‘lsa bot videoni
alohida GET orqali oqimda yuboradi. `moov` shu chegaraga sig‘ishi mumkin
bo‘lsa, tekshiruv davom etadi. URL orqali yuborish shartlari o‘zgarmaydi.

Python’da `INSTAGRAM_STREAM_FIRST=true` bo‘lsa, katta `mdat` oxirida
yana kamida 8 bayt borligi aniqlangach, bot 262 144 bayt to‘planishini
kutmaydi. Mavjud oqimni saqlab, odatdagi `Range` so‘rovi bilan treklarni
tekshiradi. Tekshiruv natijasi nomaʼlum bo‘lsa, shu oqim yuborilmaydi.

Rust albomdagi videolar sarlavhasini bir paytda ko‘pi bilan uchtadan
tekshiradi. Bitta tekshiruv tugashi bilan bo‘sh joyni keyingi video oladi.
Rasm uchun joy band qilinmaydi. Yuborish tartibi o‘zgarmaydi.

`INSTAGRAM_STREAM_FIRST=true` bo‘lsa, Rust MP4 boshidan ko‘pi bilan
262 144 baytni tahlil qiladi. Tarmoqdan kattaroq bo‘lak kelsa, qolgan
baytlar ham faylga aynan bir marta qo‘shiladi. O‘lchamlari aniqlangan
ovozsiz video uchun audio qidirishning boshqa imkoni bo‘lmasa, shu oqim
davom ettiriladi. Ovozsizligi oqimda tasdiqlangan va boshqa variant bor
bo‘lsa, dastlabki oqim yopiladi va faqat muqobil manbalar tekshiriladi.
To‘liq o‘qilmagan sarlavha ovoz yo‘qligiga dalil bo‘lmaydi.

Taqqoslashda Telegram URLni qabul qilgan va rad etgan holatlarni ajrating.
Sinov qabul qiluvchisida `Range` va to‘liq GET sonini, o‘lchamlarni, audio
tugmasini, har bir MP4 xeshini va albomning oxirgi javobigacha vaqtni yozing.
Ovozsiz video va 262 144 baytdan katta birinchi bo‘lakni ham tekshiring.
`cargo test --locked mp4::tests` fayl chegarasi, treklar va baytlar tartibini
tarmoqsiz tekshiradi.

## Telegram orqali o‘lchash

Maqsad — har bir odatiy keshlanmagan so‘rovda havolani yuborishdan boshlab
video Telegram mijozida ijroga tayyor bo‘lguncha ko‘pi bilan 5 soniya.
Har bir sinovning UTC vaqti, turi, formati, baytlar soni va natijasini yozing.
Alohida guruhlarda p50, p95, eng uzoq vaqt, 5 soniyadan oshganlar, xatolar va
javobsiz urinishlar sonini ko‘rsating. Albomda oxirgi faylni ham kuting.

Rust ishchisi ochiq media uchun Telegram Bot API muvaffaqiyatli javob berganida
har bir faylga bitta `media accepted` hodisasini yozadi. Unda havola, xabar
matni, foydalanuvchi yoki chat raqami bo‘lmaydi.

- `route=file_id` tayyor fayldan foydalangan. `metadata_hit=true` bo‘lsa,
  manba maʼlumoti keshdan olingan. Ikkalasini ham yangi yuklashlardan ajrating.
- `url` — faylni Telegram olgan. `primed` — tekshirilgan oqim davom ettirilgan.
  `multipart` — server faylni uzatgan. `url_rejected=true` Telegram avval
  URL so‘rovini rad etganini bildiradi. `bytes` faqat hajm maʼlum bo‘lsa yoziladi.
- `ready_ms` manba va tagyozuv tayyor bo‘lgan vaqt. `first_body_ms` yuklashda
  ishlatilgan to‘liq javobning birinchi bayti o‘qilgan vaqt. Bu maydon Telegram
  faylni o‘zi olganda yoki keshdan yuborganda yo‘q.
- `worker_ms` ishchi boshlaganidan API javobigacha o‘tgan vaqt. `api_start_ms`
  shu boshlanishga nisbatan o‘lchanadi. `api_ms` yakuniy `url`, `file_id` yoki
  fayl uzatish so‘rovi davomiyligi. `rejected_url_ms` rad etilgan URLga ketgan vaqt.
- `webhook_to_api_ms` webhookni saqlash boshlanishidan Telegram tasdig‘igacha
  ketgan vaqtni, shu jumladan ishchigacha kutishni qamraydi. Vaqt belgisi
  yo‘qolsa, bu maydon berilmaydi. Parallel bosqichlar vaqtlarini qo‘shmang.

Videoning Telegram mijozida ijroga tayyor bo‘lish vaqtini alohida o‘lchang.
Mijozda jo‘natish tasdiqlanmasa yoki bir nechta so‘rovni ishonchli ajratib
bo‘lmasa, natijani tasdiqlanmagan deb belgilang.

## Mahalliy sinov

Asosiy botning sozlamalarini ishlatmang. Python 3.12, Rust 2024 edition, FFmpeg,
ffprobe va faqat sinovga ajratilgan PostgreSQL kerak. Python testlari uchun
`TEST_DATABASE_URL` mahalliy `mediahub_test` bazasiga ishora qilishi kerak.
Rust integratsiya testi uchun alohida mahalliy baza ishlating. Ikkala testni ketma-ket bajaring.

```sh
python -m pip install --pre -r requirements-dev.txt
TEST_DATABASE_URL="$PYTHON_TEST_DSN" python -m pytest -q
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
TEST_DATABASE_URL="$RUST_TEST_DSN" cargo test --locked -- --include-ignored
MEDIAHUB_REVISION="$(git rev-parse HEAD)" cargo build --locked --release
```

`target/release/mediahub check` sozlamalar, yt-dlp (kamida 2026.12.12), FFmpeg,
ffprobe va vaqtinchalik papkani tekshiradi. `serve` Telegram buyruqlari va webhookni
qayta o‘rnatadi, PostgreSQL sxemasini qo‘llaydi va ishchilarni ishga tushiradi.
Sinov uchun alohida baza va sun’iy Telegram qabul qiluvchisidan foydalaning.
Avvalgi Rust versiyasiga qaytishda ishlayotgan faylning SHA-256 qiymati va
sozlamalarini oldindan saqlang. Dastur faylini almashtirish bazadagi yozuvlarni tiklamaydi.

## Natijani talqin qilish

Bir xil ochiq videolarni versiyalar orasida navbat bilan sinang. Har bir yangi havola
uchun manba tekshiruvi, birinchi bayt, to‘liq fayl va Telegram javobi vaqtini
alohida yozing. Takroriy havola va Telegram file_id keshi natijalarini ajrating.
SHA-256, audio, o‘lchamlar va izohni tekshiring. Sun’iy qabul qiluvchiga yetib kelgan
vaqt foydalanuvchi telefonida video ko‘ringan vaqtni bildirmaydi.

## Rust orqali keshsiz ochiq postlarni o‘lchash

`bash install-extractor.sh` doimiy yordamchi uchun ajratilgan Python muhitini o‘rnatadi.
`INSTAGRAM_PUBLIC_PYTHON=auto` hamda bo‘sh qiymat mos muhitni avtomatik topishga
urinadi. Muhit topilmasa ogohlantirish bilan CLI ishlaydi. Mutlaq yo‘l berilsa
`check` yordamchini ishga tushirib, aynan yt-dlp 2026.12.12 mavjudligini talab qiladi.

Har bir keshsiz so‘rovda postga kirish qayta tekshiriladi. Xizmatda band
yordamchi bo‘shashini kutish `queue_ms` bilan o‘lchanadi. Har 24 ta muvaffaqiyatli
so‘rovdan keyin, 10 daqiqa ishlatilmaganda yoki ruxsat rad etilganda anonim
sessiya yangilanadi. Python jarayoni xotirada qoladi. CLI rejimi uchun
`INSTAGRAM_PUBLIC_PYTHON=off` belgilang.

Bir xil ikkita ruxsatli ochiq post bilan sinang. `A` va `B` o‘zgaruvchilariga
to‘liq Reel yoki post havolalarini bering. Keyingi juftlikda tartibni almashtiring.

```sh
export YT_DLP_BINARY="$VIRTUAL_ENV/bin/yt-dlp"
INSTAGRAM_PUBLIC_PYTHON=off ./mediahub probe-cold "$A" "$B"
INSTAGRAM_PUBLIC_PYTHON="$VIRTUAL_ENV/bin/python" ./mediahub probe-cold "$B" "$A"
```

`probe-cold` botni ishga tushirmaydi, bazaga ulanmaydi va metadata
keshini ishlatmaydi. `cli_ms` tashqi buyruq vaqtini bildiradi. Yordamchi
uchun `startup_ms` jarayonni tayyorlash, `init_ms` anonim ulanish o‘rnatish,
`lookup_ms` postni tekshirish va natijani o‘qish vaqtidir. `inspect_ms`
MP4 sarlavhasini tarmoqdan olishni ham qamraydi. `resolve_ms` shu bosqichlar
bilan birga umumiy tayyorlash vaqtidir. Agar o‘lchamlar yoki audio qiymati
`null` bo‘lsa, treklar tasdiqlanmagan. Telegram natijasi uchun havola
yuborilganidan video kadrlari almashguncha bir qurilmada alohida o‘lchang.

## Bir videoning ikki xil havolasi

Rust bir xil kodli `/p/` va `/reel/` havolalarida manbani bir marta
tekshirishi mumkin. Bu faqat anonim tekshiruvdan o‘tgan yagona video
uchun ishlaydi. Videoning identifikatori havola kodi yoki uning raqamli
qiymatiga mos kelishi kerak. Ikkala havola bir vaqtda kelsa, ikkinchisi
birinchi tekshiruv natijasini kutadi. Rasm, albom, kengaytirilgan havola
va akkaunt orqali olingan natijalar bu usulda almashilmaydi.

`INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS` muddati uzaytirilmaydi. Qiymat
`0` bo‘lsa, har ikkala havola alohida tekshiriladi. Yuborilgan havola
izohda saqlanadi. Tasdiqlangan bitta ochiq video uchun `file_id` ham ikkala manzilda ishlaydi. CDN fayl
muddati o‘tganini bildirsa, takroriy tekshiruv oldidan ikkala manzilning
metadata keshi tozalanadi. Birinchi so‘rov tezligini alohida o‘lchang.

## Bot ishga tushgandan keyingi birinchi so‘rov

`INSTAGRAM_PUBLIC_PYTHON` yoqilganda `serve` ishga tushish tekshiruvidan
o‘tgan yordamchi jarayonni birinchi post uchun saqlaydi. Hali hech qanday
havola tekshirilmagan bo‘ladi. Bo‘sh turganda ham jarayon saqlanadi. Uzilib qolsa, Rust uni qayta ishga tushiradi.
Alohida `check` buyrug‘i tugaganda jarayon ham yopiladi.

Jurnalda `process_ready=true` yordamchi oldindan ishga tushganini,
`reused=true` esa avvalgi postni ham shu jarayon tekshirganini bildiradi.
Bu qiymatlar TCP ulanishi saqlanganini yoki post keshdan olinganini
tasdiqlamaydi. Telegram fayl keshi va metadata keshini alohida hisoblang.

## Videoni kompyuterga yuklash

`./mediahub download "$URL" "$DIR"` ochiq post yoki Reel uchun manbani
qayta tekshiradi. Boshqa ovozli nusxa tanlash imkoni bo‘lmasa, dastur
avval MP4 boshini alohida so‘ramay, faylni bitta GET orqali saqlaydi.
Muqobil nusxalar bo‘lsa, treklar avvalgidek tekshiriladi. Bu o‘zgarish
botning Telegram URL va oqim orasidagi tanloviga taʼsir qilmaydi.

JSON natijasidagi vaqtlar millisoniyada. Boshlanish nuqtasi kanonik
havola olinganidan keyin, manba tekshiruvidan oldin.

- `metadata_ms` ochiq postdan media manzillari olinguncha o‘tgan vaqt.
  Story uchun bu qiymat `null`.
- `resolve_ms` zarur bo‘lsa treklarni tekshirishni ham qamrab oladi.
- `first_body_ms` saqlanayotgan faylning birinchi bayti o‘qilguncha,
  `total_ms` esa fayl saqlanguncha o‘tgan vaqt. Albomda ikkala vaqt
  oldingi fayllarga ketgan vaqtni ham o‘z ichiga oladi.
- `download_ms` faqat joriy faylni olish va saqlash davomiyligi.

### Mahalliy taqqoslash

Python `e31c0e5`, Rust `e9ee24e` va yangilangan Rust bir kompyuterda,
keshsiz va navbati almashtirib tekshirildi. Mahalliy tarmoqda bitta
500 118 baytli H.264/AAC video, sunʼiy 30 ms metadata kutishi va har
bir HTTP javobi oldidan 80 ms kutish ishlatildi. Har bir holat 4 marta
o‘lchandi. Jadvalda medianalar yaxlitlangan. Python oqimi xotiraga
o‘qildi, Rust faylga saqladi. Har bir nusxaning baytlari tekshirildi.

| MP4 sarlavhasi | Versiya | CDN so‘rovlari | Metadata, ms | To‘liq GET birinchi bayti, ms | Yakun, ms |
| --- | --- | ---: | ---: | ---: | ---: |
| Boshida | Python | 2 | 31 | 208 | 397 |
| Boshida | Rust e9ee24e | 2 | 33 | 199 | 354 |
| Boshida | Rust yangilangan | 1 | 32 | 115 | 269 |
| Oxirida | Python | 3 | 31 | 302 | 465 |
| Oxirida | Rust e9ee24e | 2 | 33 | 199 | 354 |
| Oxirida | Rust yangilangan | 1 | 32 | 116 | 269 |

Alohida sinovda botning metadata va Telegram fayl keshlari o‘chirildi.
Mahalliy sinov manbasi bilan birinchi post uchun yordamchi jarayonni
ishga tushirishga ketgan vaqt 4 ta sinovda 213–291 ms edi. Tekshiruvdan
o‘tgan jarayon ishlatilganda bu vaqt 4 ta sinovda 0 ms bo‘ldi.
Jarayonni tayyorlash xarajati bot ishga tushgan paytda qoladi.
Ushbu sinovlar Instagram’dan jonli yuklash yoki Telegram’da ijro
boshlanish vaqtini o‘lchamaydi.
