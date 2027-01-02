# MediaHub

[Rust botini ishga tushirish va Telegramga yetkazish vaqtini o‘lchash](RUST_SPEED.md) · [Rust sinovlari](TESTS.md)

**Rust botida** `/admin → ⚙️ Limitlar → 🎵 Bir vaqtdagi qo‘shiqlar` orqali 1 dan 5 gacha tanlang. Standart holatda bir vaqtda 5 ta audio so‘rovi bajariladi. Oltinchisi bo‘sh joyni kutadi. Oldin bazaga saqlangan limitlar bo‘lsa, yangi qiymatni panelda bir marta tanlang.

Rust ikkala audio tugmasi uchun MP3 faylni kodlaydi va tekshiradi. Linux’da audio uchun vaqtinchalik fayllar ko‘pi bilan 192 MiB RAM band qilishi mumkin. Joy yetmasa disk ishlatiladi. [O‘lchovlar va sozlash](MUSIC_SPEED.md) · [Jurnal tahlili](examples/music_stats.rs)

## Ochiq Reel uchun avtomatik MP3

Shaxsiy chatga ochiq Reel havolasi yuborilganda, bot avval videoni yetkazadi.
Agar serverda tarqatishga ruxsatli MP3 to‘plami ulangan bo‘lsa, bot videodagi
qo‘shiqni aniqlaydi va mos faylni shu chatga yuboradi. Tugma bosish shart emas.

Serverdagi `MUSIC_LIBRARY_DIR` veb orqali ochiq bo‘lmagan papkani ko‘rsatadi.
Har bir fayl Shazam’ning raqamli trek identifikatori bilan nomlanadi, masalan
`123456789.mp3`. Papka bo‘sh sozlanganida avtomatik qidiruv o‘chiq qoladi.
`MUSIC_ENABLED` va `MUSIC_FULL_ENABLED` ham yoqilgan bo‘lishi kerak.
Odatiy chegaralar 60–600 soniya va 24 MiB. Faylning to‘liq ijro ekanini
to‘plam egasi tekshiradi. `MUSIC_FULL_VERIFY_IDENTITY=true` qo‘shiqning
ikki joyidan qo‘shimcha tekshiruv o‘tkazadi.

Avtomatik rejim faqat ulangan to‘plamdan foydalanadi. Mos fayl yo‘q bo‘lsa
video o‘z tugmalari bilan qoladi. Yopiq va sessiya talab qilgan postlarda,
albomlarda va guruh chatlarida avtomatik qidiruv ishlamaydi.

## Avvalgi Python versiyasi

[Python va Rust versiyalari, tezlikni o‘lchash va xavfsiz sinov](PERFORMANCE.md)

Qo‘shiqni tayyorlashda YouTube ishchi jarayoni parallel tayyorlash limiti 1
bo‘lsa qisqa muddat qayta ishlatiladi. Bu qo‘shiq fayli keshi emas: har bir
so‘rov yana haqiqiy qidirish/yuklash va yakuniy audio tekshiruvidan o‘tadi.
Worker 8 soniya bo‘sh tursa yoki 8 ta buyruq bajarsa yopiladi;
xotira hisobida uning sarfi ko‘rinadi. Limit 1 dan katta bo‘lsa, avvalgi alohida
jarayonlar yo‘li saqlanadi. YouTube format tekshiruvi, TLS, hajm/davomiylik
chegaralari va butun faylni dekodlab tekshirish o‘zgarmaydi.

MediaHub — Telegram bot orqali public Instagram Reel, video, rasm va carousel media’larini yuklab beruvchi MVP.

## Hozirgi imkoniyatlar

- Instagram URL validatsiyasi; **bitta xabarda bir nechta havola** yuborilsa,
  har biri mustaqil, alohida rate-limit/navbat orqali qayta ishlanadi;
- **`🎵 Find music`** — shaxsiy chatda yuborilgan Instagram post/Reel
  videolari ostidagi tugma qo‘shiqni aniqlab, darhol audiosini yuboradi.
  Audio nomi `Qo‘shiq - Ijrochi` bo‘ladi; qo‘shimcha yuklash yoki Shazam
  tugmasi chiqmaydi. Qidirish faqat tugma bosilganda boshlanadi; rasm,
  ovozsiz video, story va guruhdagi media uchun tugma ko‘rsatilmaydi.
  ShazamIO loyihasining Rust yadrosi va norasmiy bepul interfeysidan foydalanadi: API kaliti, pullik
  tarif yoki pullik fallback yo‘q. Xizmat cheklashi yoki o‘zgarishi mumkin;
  bot serverining trafik, CPU va hosting limitlari saqlanadi.
  Server videodan 12 soniyalik ovoz ajratadi, topilmasa keyingi 12 soniyani
  tekshiradi. Shazam’ga qisqa audioning raqamli izi (fingerprint) yuboriladi;
  Telegram bot tokeni va fayl manzili yuborilmaydi. Vaqtinchalik video va
  audio fayllar qidirish tugaganda o‘chiriladi.
  Barcha og‘ir audio ishlari standart holatda bitta umumiy slotdan foydalanadi.
  Band paytda so‘rov avtomatik navbatda kutadi: standart 1 ta bajarilayotgan
  va 10 ta kutayotgan foydalanuvchi. Bir foydalanuvchining takroriy bosishi
  yangi ish yaratmaydi. Navbat to‘lsa, tushunarli xabar qaytariladi.
  Foydalanuvchiga qidirish uchun daqiqasiga 3 urinish,
  topilgan natija uchun 24 soatlik doimiy kesh va RAM’da ko‘pi bilan 128 element.
  `MUSIC_ENABLED=false` funksiyani o‘chiradi; qolgan `MUSIC_*` sozlamalari
  `.env.example`da. `/admin` → «Rate limit sozlamalari» orqali qidirish
  limiti (1–10), audio yuklash limiti (1–30), parallel foydalanuvchilar
  (1–4), parallel YouTube tayyorlash (1–4), umumiy og‘ir audio ishlari
  (1–4) va kutish navbati (0–100) restartsiz o‘zgartiriladi.
  Video audiosi va eski qo‘shiq yuklash tugmalari alohida audio limitidan
  foydalanadi; Find music’dan keyingi avtomatik audio shu qidirish urinishiga kiradi.
  Limit oshirilsa, navbatdagi ishlar darhol bo‘shagan joylarga o‘tadi;
  kamaytirilsa, bajarilayotgan ishlar bekor qilinmaydi.
  256 MiB hostingda og‘ir audio ishlari sonini 1 qoldirish tavsiya qilinadi.
  Admin belgilagan qiymat bazada saqlanadi; sozlanmagan bo‘lsa
  `MUSIC_REQUESTS_PER_MINUTE` ishlatiladi. Topilgan qo‘shiq natijasi Postgres’da
  saqlanadi; urinishlar hisobi restartda yangilanadi. Katta Telegram videosida
  avval ko‘pi bilan 4 MiB boshlang‘ich qismdan to‘liq 12 soniyalik namuna olinadi.
  Fast-start bo‘lmagan MP4 yoki qisqa namuna uchun to‘liq yuklash yo‘li qoladi;
  dastlabki o‘qish/ajratishga ko‘pi bilan 8 soniya beriladi.
  20 MB’dan katta yoki Telegram’dan olinmagan video uchun faqat bitta
  videoli Reel/TV manbasidan qayta olishga uriniladi. Carousel yoki `/p/`
  postida boshqa slaydning musiqasini qaytarmaslik uchun bu fallback yo‘q;
- **Qo‘shiq audiosi** — `Find music` public YouTube’dan faqat audio oqimini
  oladi. Qo‘shiq aniqlangach, mavjud holat xabarida uning nomi va ijrochisi
  darhol ko‘rinadi; audio avtomatik tayyorlanadi. Holatni yangilash yuborishni
  ushlab turmaydi va kechikib yakuniy xabarni almashtirmaydi.
  Standart tezkor rejimda to‘liq audio Shazam’da qayta tanilmaydi.
  Qidiruvda `(feat. …)` qismi olib tashlanadi; ijrochi va asosiy nom ishlatiladi.
  Mos to‘liq audio topilmasa, aniqlangan nom va ijrochi xabarda saqlanadi.
  Yengil qidirish natijalari nom, ijrochi, kanal va mavjud
  davomiylikka qarab saralanadi. Qidirish va birinchi mos faylni olish bitta
  izolatsiyalangan YouTube workerida bajariladi; keyin ko‘pi bilan uchta fayl
  yuklanadi. Alohida worker yo‘lida jarayon FFmpeg va tanishdan oldin tugaydi;
  qayta ishlatiladigan worker esa belgilangan bo‘sh turish muddatigacha saqlanadi.
  Nomning kamida 75 foiz so‘zi va ijrochining kamida 50 foiz so‘zi mos bo‘lishi
  kerak; so‘ralmagan cover/remix/live belgilari rad etiladi. Bu aynan bir
  studiya nashri ekanini kafolatlamaydi.
  Apple Music ID yoki alohida katalog so‘rovi talab qilinmaydi. Butun fayl
  dekodlanib tekshiriladi; tayyor M4A/AAC audiosi qayta kodlanmaydi.
  Tezkor rejim WAV namuna yoki qo‘shimcha tanish worker’i yaratmaydi.
  Oxirgi AAC freymidagi juda kichik padding alohida hisobga olinadi.
  Ichki nom va bot username’i tez qayta qadoqlash orqali yoziladi.
  Telegram audio nomi `Qo‘shiq - Ijrochi`; metadata ijrochisi bot username’i.
  Caption shu nom, qo‘shiqni topishda ishlatilgan Instagram postining havolasi
  yashirilgan `Manba havolasi`, `ㅤ` qatori va `@bot_username` imzosidan iborat.
  Bu ko‘rinish tayyor Telegram `file_id` nusxalarida ham saqlanadi.
  Bir xil qo‘shiq turli postlarda topilsa, har bir audio xabari o‘z so‘rovidagi
  Instagram havolasini oladi; umumiy fayl keshi uni boshqa post bilan almashtirmaydi.
  Qo‘shiq audiosi ham Video audiosi kabi bot avatari bilan yuboriladi;
  avatar olinmasa, audio yuborilishi davom etadi.
  Telegram’ga yuklash paytida umumiy og‘ir audio sloti bo‘shaydi.
  Haqiqiy hajm va YouTube bildirgan davomiylikka
  mosligi tekshiriladi. Tanish natijasida davomiylik mavjud bo‘lsa, u ham
  tekshiriladi. `MUSIC_FULL_VERIFY_IDENTITY=true` bilan ixtiyoriy qat’iy
  tekshiruv yoqiladi: ikkita namuna bitta HTTP client’da navbat bilan Shazam’ga
  yuboriladi. Standart qiymat `false`; tanilgan qo‘shiq audiosini tayyorlash
  Shazam cheklovi sababli to‘xtamaydi. Dastlabki qo‘shiq tanishning o‘zi tashqi
  xizmatga bog‘liq. Qat’iy va tezkor audio keshlari alohida; tezkor rejim eski
  qat’iy tekshirilgan fayllarni ham qayta ishlatadi.
  Standart chegaralar: 60–600 soniya, manba uchun 24 MiB, bitta tayyorlash,
  180 soniyalik umumiy muddat. Noto‘g‘ri, qisqa, yopiq yoki tekshirilmagan
  natija uchun tushunarli xabar chiqadi. Barcha nashr/remikslarni qamrash
  kafolatlanmaydi.
  API kaliti, cookie va pullik proxy ishlatilmaydi. 256 MiB hostingda
  qo‘shimcha JS jarayoni ishga tushirilmaydi. JS talab qiladigan formatlar
  mavjud bo‘lmasa, tushunarli xato qaytariladi. Audio fayllar RAM’da
  yig‘ilmaydi, vaqtinchalik diskka oqim bilan yoziladi. FFmpeg va native
  hisoblash bitta thread ishlatadi; jarayonlar muddat tugaganda bekor qilinadi.
  Tanish workerida faqat kichik Rust yadrosi ishlaydi; NumPy, pydub va katta
  ShazamIO SDK yuklanmaydi. YouTube workerida `-I -S` orqali faqat o‘rnatilgan
  yt-dlp paketi va faqat YouTube extractor’lari yuklanadi; keraksiz
  requests/curl kutubxonalari takrorlanmaydi.
  Ixtiyoriy qat’iy rejimdagi ikki namuna bitta HTTP client/pool’dan foydalanadi;
  har bir javob hajmi va muddati chegaralangan.
  Oddiy post, audio retry va story uchun ham faqat kerakli Instagram
  extractor’i ro‘yxatga olinadi; boshqa saytlar bot xotirasiga yuklanmaydi.
  RAM ko‘rsatkichi sababli yangi audio ish rad etilmaydi va ishlayotgan
  jarayon to‘xtatilmaydi. Cgroup yoki bot va bolalarining xotira sarfi
  faqat diagnostika uchun hisoblanadi; parallel ishlar soni, hajm va
  muddat chegaralari saqlanadi.
  Telegram kutubxonasi va transportining tekshirilgan versiyalari requirements’da
  mahkamlangan: importlarning o‘zi barcha xotirani band qilib qo‘ymaydi.
  `/health`dagi `audio_memory` hisoblash usuli, ishlatilgan xotira va
  diagnostik budjetni ko‘rsatadi; `enforced=false`.
  Platforma xotira metrikalarini yashirsa,
  bitta slot, hajm/muddat va JS jarayonini o‘chirish chegaralari saqlanadi.
  `MUSIC_FULL_ENABLED=false` bevosita qo‘shiq yuklashni o‘chiradi. YouTube server
  IP’ni cheklashi yoki faylni hudud bo‘yicha yopishi mumkin; bunday holatda
  bot tekshirilmagan manbaga o‘tmaydi. Hostingning trafik/CPU limitlari saqlanadi.
  Tasdiqlangan Telegram audio `file_id`, YouTube ID, hajm va davomiylik Postgres’da
  TTL tugaguncha saqlanadi; restart qayta qidirish/yuklashni majburlamaydi.
  `file_id` bot, recording ID, katalog nashri va ma’lum davomiylikka bog‘langan;
  har bir xabar o‘z caption/manba havolasini oladi. Tayyor kesh band audio
  navbatini kutmaydi. Yaroqsiz ID o‘chiriladi; noaniq upload xatosida qayta
  yuklash avtomatik boshlanmaydi;
- **`🎧 Video audiosi`** — har bir ovozli post/Reel videosi ostidagi tugma
  aynan shu video ovozini ajratadi: mos kodek M4A’ga qayta kodlanmasdan olinadi,
  audio paketlari shu jarayonda dekodlanib tekshiriladi; boshqalari MP3 192k’ga
  o‘tadi. Alohida audio rejimi va Stop kerak emas;
  audio rasmi bot avatarining kichik JPEG nusxasi, nomi haqiqiy
  `@bot_username` bo‘ladi, takroriy ijrochi maydoni berilmaydi. Qo‘shiq uchun
  `Qo‘shiq - Ijrochi.m4a` nomi ishlatiladi, fayl va Telegram ijrochi metadatasiga
  avtomatik bot username’i qo‘shiladi. Muvaffaqiyatda holat xabari o‘chiriladi;
  keyingi havolalar doim odatiy post bo‘lib keladi. Eski `/audio` buyrug‘i
  endi video ostidagi tugmaga yo‘naltiradi. Oldingi navbatdagi ishlar tugaydi;
- **inline rejim** — boshqa chatda `@hubm_bot <Instagram havolasi>` yozilganda
  public video va rasmlar tanlash uchun chiqadi. Natija bosilganda o‘sha
  chatga media yuboriladi; carousel elementlari alohida tanlanadi.
  `/start`, story va admin panel odatdagidek ishlaydi;
- public Reel, video, rasm va carousel uchun downloader adapteri —
  `yt-dlp` orqali, `ignore_no_formats_error=True` bilan carousel’dagi har
  bir slaydni alohida qayta ishlaydi; format topilmagan (rasm) slaydlar
  yt-dlp’ning o‘z `thumbnails` ma’lumotidan tiklanadi — carousel’ning
  **barcha** elementlari (Instagram’ning tashqi GraphQL’iga
  murojaat qilmasdan) qaytariladi. Yagona-rasmli post rad etilganda yoki
  Instagram bo‘sh media javobi yoki API `400` qaytarganda, cookiesiz
  `yt-dlp`, keyin `instaloader` va Open Graph scrape fallback sifatida ishlatiladi.
  Reel va post so‘rovlariga admin cookie sessiyasi hech qachon qo‘shilmaydi;
- har bir yuborilgan media’ning tagyozuvi (caption) ikki qismli: original
  postga yashiringan havola (matni tahrirlanadi, admin panel orqali
  butunlay yoqib/o‘chirib qo‘yish ham mumkin) + pastda oddiy caption matni;
- video, rasm va hujjatlar **faqat oqim orqali** Instagram’dan Telegram’ga
  uzatiladi: diskka media yozilmaydi, to‘liq fayl RAM’da yig‘ilmaydi,
  FFmpeg/ffprobe va qayta kodlash ishlatilmaydi;
- video manbadagi baytlar bilan yuboriladi: bot sifatni pasaytirmaydi,
  sun’iy ravishda oshirmaydi va mos kelmaydigan kodekni tuzatmaydi;
- **story yuklash** — akkauntsiz public storylar uchun ixtiyoriy StorySaver
  provayderi; eski admin cookie yo‘li standart holatda o‘chiq;
- `/help`ning to‘liq matni, shu jumladan story izohi, admin paneldagi
  «Yordam (/help)» orqali tahrirlanadi. Tahrirlash oynasida joriy shablon
  ko‘rinadi; saqlangandan keyin yashirin qo‘shimcha matn qo‘shilmaydi.
- mustaqil PostgreSQL asosidagi queue va cheklangan worker pool — Redis kerak emas;
- standart holatda 10 ta media worker va 4 ta webhook update worker; asyncpg
  pool’i barcha worker, ingress va maintenance vazifalariga mutanosib auto-size qilinadi;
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
  saqlanadi; webhook serveri signal kutayotgan workerlarni darhol uyg‘otadi;
- **tezlik optimallashtirishlari**: daqiqalik va kunlik rate-limit
  tekshiruvlari bitta atomik Postgres statementida bajariladi (minute-limit
  rad etsa kunlik kredit sarflanmaydi va alohida rollback query kerak emas);
  majburiy obuna bir nechta kanal bo‘lsa, ularning barchasi ham parallel
  tekshiriladi (avval ketma-ket, har biri alohida Telegram so‘rovi edi);
  rate-limit jadvalini tozalash endi har bir xabarda emas, background
  tsiklda (2 daqiqada bir marta) bajariladi; kunlik hisoblagichlardan joriy
  UTC kuni va oldingi ikki kun saqlanadi, eskilari o‘chiriladi; matn/limit/kanal keshlari
  60 soniyagacha uzaytirildi, admin tahrirlasa esa darhol (keshni
  kutmasdan) bekor qilinadi; kanal a’zoligining ijobiy natijasi ham 60
  soniya saqlanadi, «Tekshirish» esa eski salbiy natijani chetlab o‘tadi;
  broadcast xabarlari endi partiya ichida
  parallel yuboriladi (avval bittalab, endi 20 tadan bir vaqtda);
- takror yuborilgan public single-item post/Reel uchun qisqa Instagram
  resolve keshi va Telegram `file_id` keshi mavjud; yaroqsiz `file_id`
  avtomatik o‘chirilib, odatiy Instagram → Telegram oqimiga qaytiladi;
- story uchun ham qisqa resolve va Telegram `file_id` keshi mavjud:
  aniq story havolasi takror yuborilsa manbadan qayta uzatilmaydi;
  username havolasi joriy ro‘yxatni aniqlab, har bir story faylini alohida
  qayta ishlatadi. `STORY_CACHE_TTL_SECONDS=30` (0 — o‘chiq, eng ko‘pi 300 s);
  storyning haqiqiy muddati tugasa cache ham darhol yaroqsiz bo‘ladi.
  Public va admin sessiyasi orqali olingan fayllar hamda botlar alohida
  keshlanadi; yaroqsiz fayl ID’sida faqat o‘sha story qayta uzatiladi;
- **bitta process ichida webhook + workerlar** (`app/webhook.py`) —
  kiruvchi update bazaga saqlangach Telegram’ga javob qaytadi; takrorlar
  `update_id` bo‘yicha cheklanadi. Polling olib tashlangan;
- worker xato bo‘lsa to‘xtamaydi — har bir tsikl va har bir worker
  supervisor bilan o‘ralgan, muammo faqat log’ga yoziladi;
- baza ulanishi Supabase pooler tomonidan uzilib qolsa, avtomatik bir marta
  health tekshiruvida o‘qishni yangi ulanish bilan qayta urinadigan
  `fetchval_with_retry` yordamchisi;
- `/health` endpoint (webhook rejimida);
- Telegram webhook va webhook-secret validation.

`STORY_ANONYMOUS_PROVIDER=storysaver` yoqilsa, barcha foydalanuvchilar public
storylarni Instagram akkaunti/cookie/API kalitisiz yuklay oladi. Username
StorySaver’ga yuboriladi; metadata va media manzillarini tashqi servis beradi.
Bu bepul web interfeysi, barqarorligi yoki cheksiz ishlashi kafolatlanmaydi.
Chrome/Selenium yoki qo‘shimcha paket o‘rnatilmaydi. Yopiq, o‘chirilgan yoki
muddati tugagan story qaytarilmaydi; so‘ralgan ID o‘rniga boshqa story yuborilmaydi.
Provayder o‘chirilsa, story uchun cookie avtomatik ishlatilmaydi.
Eski admin yo‘lini alohida `INSTAGRAM_STORY_COOKIES_ENABLED=true` bilan
yoqish mumkin; standart qiymati `false`. Reel va postlar bu sozlamadan
qat’i nazar cookiesiz olinadi. Cookie faylini hech kimga yubormang va Git’ga qo‘shmang.

### Story va video sozlamalari

Inline’ni yoqish uchun BotFather’da `/setinline` → bot username’i →
`Instagram havolasini yuboring` placeholder’ini yuboring. Webhook ro‘yxatiga
`inline_query` update’i avtomatik qo‘shiladi. Majburiy obuna va rate limitlar
inline so‘rovlarda ham tekshiriladi. Faqat public media ishlatiladi;
post ochiqligi avval cookiesiz tekshiriladi. Instagram anonim so‘rovga faqat
ovozsiz nusxa bersa, shu public postning avval tekshirilgan Telegram fayli
yoki odatiy yuklash yo‘lidagi ovozli nusxasi ishlatiladi. Login talab qilingan
yoki private post bu yo‘lga o‘tmaydi.

Tayyor Telegram fayli publicligi tekshirilgach qayta ishlatiladi. Yangi media
qisqa muddatli imzolangan URL orqali serverdan oqimda uzatiladi; diskka
yozilmaydi. Rasmlar uchun Telegram inline JPEG/5 MB cheklovi qo‘llanadi.
Har bir process’da eng ko‘pi 2 ta inline aniqlash va 2 ta inline oqim ishlaydi;
uzoq davom etgan yoki qo‘llanmagan natija uchun «Botda yuklash» tugmasi bor.
Inline matn o‘zgarganda faqat oxirgi so‘rov ishlanadi, oddiy xabarlar
navbatini kutmaydi. Bir foydalanuvchining bir havolani 60 soniya ichida
qayta tekshirishi limitdan bir marta sarflaydi. Video preview’i Instagram
muqovasidan olinadi; JPEG muqovalar RAM’da jami 4 MB gacha saqlanadi.
Natijani bosib yuborish yoki klaviatura bilan tanlash Telegram ilovasiga bog‘liq.
Tayyor havola yozish kechikishini kutmaydi. Muvaffaqiyatli post natijasi
Telegram’da faqat o‘sha foydalanuvchi uchun 5 soniyagacha keshlanadi; story
va bo‘sh javob keshlanmaydi. Yangi ovozli MP4 metadata’si qayta olinmaydi.
Aniq public story keshda bo‘lsa, provider’ga qayta so‘rov berilmaydi;
botning shaxsiy chati va inline bir public story metadata keshini ishlatadi.
Tashqi pullik API kerak emas; server trafik va CPU limitlari saqlanadi.

Oddiy media stream rejimida ishlaydi, tizim FFmpeg/ffprobe vositalari kerak emas.
Video audiosi uchun standartda `imageio-ffmpeg` wheel bilan keladigan kichikroq
FFmpeg ishlatiladi; serverdagi tizim FFmpeg’i tanlanmaydi. Serverda alohida
`apt install` kerak emas. Boshqa FFmpeg’ni ataylab ishlatish kerak bo‘lsa,
`FFMPEG_BINARY=/to‘liq/yo‘l/ffmpeg` beriladi. Audio tayyorlashda manba vaqtincha `TEMP_DIR`
ichiga yoziladi, hajm va vaqt cheklanadi, so‘ng manba va tayyor audio o‘chiriladi.
Qo‘shiqni topish, to‘liq M4A va videodan audio ajratish bitta umumiy slotdan
foydalanadi; oddiy video oqimlari bu slotni kutmaydi. Yuborilgan audio Telegram
`file_id` orqali qayta ishlatiladi; vaqtinchalik manba va tayyor audio o‘chiriladi.
Bir xil video audiosi uchun parallel so‘rovlar bitta tayyorlashni bo‘lishadi;
har bir chatga alohida caption bilan yuboriladi. Oxirgi kutuvchi bekor qilinsa,
tayyorlash ham to‘xtatiladi. Kesh jadvali `mediahub_audio_result_cache` startup’da
avtomatik yaratiladi; yangi paket, API kaliti yoki alohida server kerak emas.
Jadvalda media baytlari yo‘q. `MUSIC_CACHE_TTL_SECONDS` tanish natijasiga,
`MUSIC_FULL_CACHE_TTL_SECONDS` tayyor audio nusxalariga tegishli; `0` o‘chiradi.
Kesh so‘rovi 0.5 soniyada cheklanadi; baza vaqtincha ishlamasa odatiy yo‘l qoladi.
Eski fayl ID’sining kechikkan xatosi yangiroq tasdiqlangan nusxani o‘chirmaydi;
RAM va bazadagi invalidation aynan rad etilgan ID’ga tegishli bo‘ladi.
Eskirgan yozuvlar indeks orqali, har yangi yozishda ko‘pi bilan 64 tadan tozalanadi.

Bosqich vaqtlarini `audio_stage kind=... stage=... elapsed_ms=...` loglari
ko‘rsatadi: navbat, namuna/manba olish, YouTube qidirish/yuklash, audio ajratish,
tekshiruv va Telegram upload. Loglarga URL, token, fayl ID yoki qidiruv matni yozilmaydi.
Mahalliy, akkauntsiz audio tayyorlash taqqoslashini takrorlash:

```powershell
python scripts/benchmark_audio.py --duration 120 --rounds 3 --output artifacts/audio-speed.json
python scripts/benchmark_full_music.py --duration 120 --rounds 3 --output artifacts/full-audio-speed.json
```

Bu benchmark yaratilgan faylda MP3 va M4A tayyorlashni o‘lchaydi; YouTube,
Shazam, Telegram tarmog‘i yoki production tezligini o‘lchamaydi. AAC paketlari
o‘zgarmaganligi va natijaning dekodlanishi ham tekshiriladi.
Ikkinchi benchmark eski `ae9ee46` versiyadagi to‘liq audio tekshiruvi va ikki
namuna olishni yangi yo‘l bilan solishtiradi. Linux’da har ikki variant alohida
jarayonda o‘lchanadi: FFmpeg CPU va eng yuqori RSS ham hisobotga kiradi.
Task xatosi qolgan yuklashlarni to‘xtatmaydi. Kutilmagan texnik xatolar yagona `ADMIN_IDS`
hisobiga yoki `ERROR_NOTIFY_CHAT_ID` bilan belgilangan bitta oluvchiga
yuboriladi. Takroriy ogohlantirishlar cheklanadi, token va manba URL yuborilmaydi.
O‘chirilgan, yopiq yoki olinmaydigan media oddiy so‘rov natijasi hisoblanadi;
foydalanuvchiga tushuntirish qaytariladi, adminga texnik xato ogohlantirishi yuborilmaydi.
Ikkinchi bot process’i Linux lock orqali rad etiladi. Keskin uzilish bo‘lsa,
keyingi startda ogohlantirish yuboriladi; yuborilishi noma’lum media avtomatik
takrorlanmaydi.
Media to‘liq yuborilgach, kiruvchi havolali xabar o‘chiriladi. Bir xabardagi
barcha havolalar muvaffaqiyatli yuborilishi kerak; qisman yuborish, xato yoki
qabul qilinmagan havola bo‘lsa, kiruvchi xabar saqlanadi. Guruhlarda botga
xabar o‘chirish huquqi kerak. O‘chirishdagi xato yuborilgan mediani takrorlamaydi.
`TEMP_DIR` yozish mumkin bo‘lgan katalog bo‘lishi kerak; tavsiya:
`TEMP_DIR=/tmp/mediahub`. Audio ajratish muddati `VIDEO_PROCESSING_TIMEOUT_SECONDS`
(standart 180 soniya). Oddiy video yuborish o‘zgarmaydi.
Python botini yangilashda `python -m pip install -r requirements.txt` buyrug‘i
`requirements-worker.txt` orqali `yt-dlp 2026.12.12` va `curl-cffi 0.17.0` ni
o‘rnatadi. Rust xizmatida shu paketlar uchun `bash install-extractor.sh` ishlatiladi.
Yangi dastur va yordamchini birga tekshirib, xizmatni qayta ishga tushiring.

```env
INSTAGRAM_COOKIES_FILE=/srv/secrets/instagram-cookies.txt
INSTAGRAM_STORY_COOKIES_ENABLED=false
STORY_ANONYMOUS_PROVIDER=storysaver
WORKER_CONCURRENCY=2
AUDIO_CONCURRENCY=1
WEBHOOK_UPDATE_WORKERS=4
DATABASE_POOL_MIN_SIZE=2
# 0 = avtomatik hisoblash; ko‘pi bilan 20 ulanish.
DATABASE_POOL_MAX_SIZE=0
INSTAGRAM_RESOLVE_CACHE_TTL_SECONDS=30
TELEGRAM_FILE_CACHE_TTL_SECONDS=86400
STUCK_JOB_TIMEOUT_SECONDS=120
PUBLIC_BASE_URL=https://your-domain.example
WEBHOOK_PATH=/telegram/webhook
# Tasodifiy kalit yaratish buyrug‘i deploy yo‘riqnomasida.
TELEGRAM_WEBHOOK_SECRET=
MAX_MEDIA_SIZE_MB=50
FFMPEG_BINARY=bundled
DOWNLOAD_TIMEOUT_SECONDS=120
UPLOAD_TIMEOUT_SECONDS=180
```

```bash
python -m app.check_runtime
```

Bu tekshiruv maxfiy qiymatlarni chiqarmaydi, tarmoqqa ulanmaydi, video
fayli yaratmaydi va tashqi dastur ishga tushirmaydi. Eski
`python -m app.check_video_tools` buyrug‘i ham odatiy chaqiruvda shu yengil
tekshiruvni bajaradi. AlwaysData yo‘riqnomasi: [deploy](DEPLOY_ALWAYSDATA.md).

Har bir uzatish 64 KiB bo‘laklarda ishlaydi. Bu butun botning RAM sarfi
emas: Python, extractor, TLS va tarmoq buferlari ham xotira ishlatadi.
10 tagacha so‘rov darhol boshlanadi; faqat ortiqcha so‘rovlar navbatda turadi.
Bu bitta foydalanuvchi yuborgan havolalarga ham tegishli: eski 2 ta task
cheklovi asosiy yuklash yo‘lida qo‘llanmaydi. Daqiqalik limit bitta havolali
xabarni bir marta sanaydi; kunlik limit shu xabardagi haqiqiy havolalar sonini
hisoblaydi. Xabardagi barcha havolalarga kunlik limit yetishi kerak.
Bo‘sh media navbati va webhook inbox bazadan davriy o‘qilmaydi: yangi ish
kelganda uyg‘onadi. Restartda ishlar yo‘qolmasligi uchun bitta atomar admission
yozuvi saqlanadi. HTTP ulanishlari umumiy, chegaralangan pool’da qayta ishlatiladi.
Bir so‘rov ichida ko‘pi bilan ikkita media uzatiladi. `UPLOAD_TIMEOUT_SECONDS`
bitta media uchun oqim, Telegram so‘rovi va qayta urinish kutishlarini
birga chegaralaydi. Faqat Telegram aniq flood-limit bilan rad etganda
qayta uriniladi; natijasi noma’lum uzilishda avtomatik qayta yuborilmaydi.
Diskka yozish zaxira yo‘li yo‘q.

Video o‘lchami, fps va kodek manbadagidek qoladi; `supports_streaming=True`
faylni konvertatsiya qilmaydi. Telefonga mos kelmaydigan manbani ushbu
rejim tuzata olmaydi. Yuqori sifatli alohida DASH video/ovoz oqimlari
serverda birlashtirilmaydi; tayyor, to‘liq MP4 afzal ko‘riladi.
Server logida `delivery=stream disk_cache=False transcode=False
yt_dlp=2026.12.12 media_workers=10 update_workers=4 db_pool_min=2 db_pool_max=20`
va media uchun `stream_upload_started` / `stream_upload_completed` chiqadi.

Ovoz yo‘qolishidan himoya: Instagram CDN’dagi MP4 yuborilishidan oldin
fayl sarlavhasidagi haqiqiy audio yo‘lagi kichik HTTP Range so‘rovlari bilan
tekshiriladi (har bir tekshiruvda ko‘pi bilan 512 KiB). `acodec=unknown`
ovoz borligining isboti hisoblanmaydi. Ovozsiz nusxa aniqlansa, bot boshqa
tayyor formatni, so‘ng public post uchun cookiesiz IPv4 so‘rovini sinaydi.
Instagram’ning `dash-` formatlari oddiy HTTPS MP4 bo‘lsa ham faqat video
saqlashi mumkin: bir xil audio belgisidagi tayyor progressive MP4 avval
tekshiriladi. Ovoz tiklanmasa, aniq xabar qaytaradi. `acodec=none` va alohida audio formatining yo‘qligi ham
originalning ataylab ovozsizligini isbotlamaydi; bunday video ham qayta
tekshiriladi va ovozli nusxa topilmasa yuborilmaydi. Tekshiruv natijasi
noaniq bo‘lsa, odatiy stream ishlaydi, lekin video Telegram `file_id`
keshiga yozilmaydi. Eski, audio tekshiruvisiz saqlangan kesh nusxalari
yangi versiyada qayta ishlatilmaydi. Bu tekshiruv audio ichidagi haqiqiy
ovoz balandligini yoki telefonda ijro etilishini tekshirmaydi.

Worker har 20 soniyada ish tirikligini bazaga yozadi. Heartbeat 120 soniya
kelmasa (sozlanadi), har 30 soniyalik tekshiruv uni `interrupted` deb belgilaydi.
Keyingi bo‘sh worker eski holat xabariga uzilish ogohlantirishini yozib,
ishni yakunlaydi. Media avtomatik qayta yuborilmaydi: qaysi fayl Telegram’ga
yetib borganini SIGKILL’dan keyin aniq bilib bo‘lmaydi. Eski, bazaga yozilmagan
fast-path ishining xabar ID’si tiklanmaydi; bunday eski so‘rovni qayta yuborish
kerak. Navbatsiz qolgan eskirgan limit slotlari avtomatik bo‘shatiladi.

Cookie ishlatish standart holatda o‘chiq. Faqat eski admin story yo‘li
alohida yoqilsa, cookie fayli Netscape formatida, amaldagi `sessionid` bilan bo‘lishi kerak.
Bot cookie faylini faqat o‘qiydi; parallel workerlar uni o‘zgartirmaydi.
Docker’da worker uchun faylni read-only volume bilan ulang va konteyner
ichidagi yo‘lni `INSTAGRAM_COOKIES_FILE` ga yozing; tekshiruv uchun bot
konteyneriga ham shu faylni shu yo‘lda ulash kerak. Fayl image’ga kiritilmaydi.

Akkauntsiz provayder o‘chirilgan va `INSTAGRAM_STORY_COOKIES_ENABLED=true`
bo‘lsa, admin hisobidan havolani yuboring. Cookie faylining
mavjudligi va muddati so‘rov qabul qilinishidan oldin tekshiriladi; Instagram
sessiyani amalda qabul qilishi esa yuklash paytida tekshiriladi. Story uchun
avval yt-dlp web transporti, kerak bo‘lsa Instaloader ishlatiladi:

- `https://www.instagram.com/stories/username/123456/` — aynan shu story;
- `https://www.instagram.com/stories/username/` — barcha ko‘rinadigan faol storylar.

Oddiy foydalanuvchilar faqat akkauntsiz provayder yoqilganda public story
yuklay oladi; worker egasining cookie sessiyasini ularga bermaydi. Provayder
yoqilganda admin uchun ham public yo‘l ishlatiladi, cookie’ga avtomatik fallback
qilinmaydi. Profil metadata keshi 30 soniya, jami ko‘pi bilan 2 MiB; bitta
profilga parallel so‘rovlar bitta HTTP so‘rovini bo‘lishadi. Highlights bu oqimga kirmaydi.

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
Admin amallari bot bilan shaxsiy chatda bajariladi. Paneldagi orqaga qaytish
yoki `/start`, `/help` kabi buyruqlar kutilayotgan matn kiritishni bekor qiladi;
guruhdagi xabar shaxsiy chatda boshlangan xabar tarqatishni ishga tushirmaydi.

- **📊 Statistika** — jami/faol/so‘nggi 24 soatdagi foydalanuvchilar soni.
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
- **✏️ Matnlarni tahrirlash** — foydalanuvchiga chiqadigan asosiy xabarlarni
  (salomlashuv, yordam, limit xabarlari, yuklash holati va h.k.)
  **Umumiy**, **Video va yuklash**, **Qo‘shiq**, **Video audiosi**,
  **Majburiy obuna** bo‘limlaridan tanlab, joriy matnini ko‘rib, ✏️ orqali yangi matn yozib almashtirish yoki
  ↩️ orqali standart matnga qaytarish mumkin. O‘zgarishlar bazada saqlanadi
  va darhol kuchga kiradi — kodni qayta deploy qilish shart emas.
  Qo‘shiq aniqlanmagani va mos to‘liq audio topilmagani haqidagi xabarlar
  ham alohida tahrirlanadi. Eskirgan audio rejimi yozuvlari olib tashlangan.
  «Bu qo‘shiqning nomi va ijrochisi mos to‘liq audiosi YouTube’da topilmadi»
  xabarini o‘zgartirish: **/admin → Matnlarni tahrirlash → Qo‘shiq →
  YouTube’da to‘liq audio topilmadi → Tahrirlash**. Bu tugma bo‘lim boshida;
  uning namunasidagi matn bot yuboradigan standart xabarga mos.
  Juda uzun matn bo‘laklab ko‘rsatiladi; noto‘g‘ri o‘rinbosar yoki uzunlik
  kiritilsa, tahrirlashni qayta ochmasdan tuzatib yuborish mumkin.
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
  standart qiymatga qaytarish mumkin. Admin tahrirlagach eski kesh bekor
  qilinadi va yangi qiymat keyingi o‘qishda kuchga kiradi.
- **Maxfiylik:** foydalanuvchini kuzatuv ro‘yxatiga qo‘shish va uning yuborgan
  havolalarini arxivlash funksiyasi olib tashlangan. Yangilanish eski arxiv
  jadvallari va yozuvlarini o‘chiradi. Qaysi texnik ma’lumotlar vaqtincha yoki
  boshqa maqsadda saqlanishi [PRIVACY.md](PRIVACY.md)da ochiq yozilgan.

Panel ichidagi barcha tugmalar **shu xabarning o‘zini** (`edit_message_text`
orqali) yangilaydi — har bosishda yangi xabar kelib, chatni to‘ldirmaydi.
Eski `/stats` va `/channels` matn-buyruqlari ham qisqa yo‘l sifatida ishlaydi.

## Webhook orqali ishga tushirish

Asosiy buyruq:

```bash
python -m app.webhook
```

Python 3.12, PostgreSQL, public HTTPS manzil va maxfiy webhook
kaliti kerak. `.env.example` — xavfsiz namuna; haqiqiy token/cookie Git’ga
kiritilmaydi. `python -m app.check_runtime` sozlamalarni offline tekshiradi;
`python -m app.check_webhook` ishga tushgan serverni faqat o‘qib tekshiradi.

**AlwaysData:** `/home/zubayr/mediahub`dagi kod bitta **Web > Sites > User program**
sifatida ishlaydi. Baza AlwaysData PostgreSQL’da; Supabase hisobiga bog‘liqlik
yo‘q. Alohida polling, worker yoki API process’i yo‘q. Sozlash va keyingi
deploylar: [ALWAYSDATA.md](ALWAYSDATA.md).

Docker’da `docker compose up --build -d --remove-orphans` bitta `bot` va lokal
Postgres’ni ko‘taradi (oldingi worker/api konteynerlari olib tashlanadi;
baza volume’i saqlanadi). `localhost:8080` Telegram uchun public webhook
manzili emas; HTTPS reverse proxy yoki tunnel kerak. AlwaysData’ning boshqariladigan
PostgreSQL bazasi bilan ishlaganda Docker/lokal Postgres talab qilinmaydi.

`/health` — baza va fon vazifalarining holati; `/live` — HTTP tirikligi.
`app.bot`, `app.standalone` va alohida `app.worker` buyruqlari endi tushuntirish
bilan to‘xtaydi; ular Telegram polling’ini yoqa olmaydi. Webhook har startup’da
avtomatik ro‘yxatdan o‘tadi, shutdown’da o‘chirilmaydi.

## Testlar

```powershell
pytest
```

## Muhim arxitektura qarori

HTTP handler maxfiy kalit va hajmni tekshirib, Telegram update’ini avval
Postgres inbox’iga yozadi. Shundan keyin 200 qaytadi; baza/navbat muammosida
503 Telegram’dan qayta yuborishni so‘raydi. Ikki cheklangan async handler
inbox’ni ishlaydi; bitta chat bir vaqtda bitta handlerga beriladi.

Media so‘rovi alohida durable job navbatiga o‘tadi; media worker shu Python
jarayonida ishlaydi. Takroriy Telegram update’lari ikki kun davomida qayta
ishlanmaydi, ishlangan payload JSON tozalanadi. Restartda boshlanmagan
ishlar davom etadi; boshlangan handler uzilsa, yon ta’sirlar takrorlanmasligi
uchun avtomatik replay o‘rniga uzilish bildiriladi.

`StreamingInputFile` Instagram javobini HTTP oqimi sifatida ochadi va
Telegram multipart so‘roviga kichik bo‘laklarda beradi. Telegram keyingi
bo‘lakni olmaguncha to‘liq faylni yig‘ish davom etmaydi. Hajm limiti avval
metadata/HTTP sarlavhasi orqali, keyin o‘qilgan baytlar bo‘yicha tekshiriladi.
HTML/JSON, bo‘sh, qisman va noto‘liq HTTP javoblar uzatishni xato bilan
bekor qiladi. Bu konteyner/kodek yoki barcha kadrlar tekshiruvi emas;
bitstream buzilishini FFmpeg bilan tekshirish olib tashlangan.

Muvaffaqiyatsiz uzatishda media diskka saqlanmaydi va konvertatsiya qilinmaydi.
Carousel xatosida boshqa uploadlar bekor qilinib, ulanishlar yopiladi;
kechikkan progress xabari yakuniy holatni almashtirmaydi. Navbatda faqat
ish metadata’si saqlanadi, video baytlari bazaga ham yozilmaydi.

**Worker chidamliligi:** har bir worker tsikli (`queue.claim()` va
`process_job()`) o‘zining try/except bilan o‘ralgan — vaqtinchalik baza yoki
tarmoq xatosi butun worker process’ini o‘ldirmaydi, faqat log yozib, keyingi
tsiklda davom etadi. Bundan tashqari Postgres pool uzoq turgan (idle)
ulanishlarni har 5 daqiqada avtomatik yangilaydi
(`max_inactive_connection_lifetime=300`), chunki Supabase pooler orqali
uzoq vaqt ishlatilmagan ulanish jim uzilib qolishi mumkin.

Sekin yoki xatoli asyncpg query argumentlarsiz `database_query ... elapsed_ms`
sifatida loglanadi. Qisqa profiling paytida barcha query vaqtini ko‘rish uchun
`DATABASE_QUERY_LOG_ALL=true` qo‘yish mumkin; diskni to‘ldirmasligi uchun keyin
yana `false` qiling. Pool kutishi `database_pool_acquire`, barcha connection bandligi
`database_pool_saturated`, media/update slotlari band paytda yangi ish kelishi
`work_queued_while_saturated` bilan ko‘rinadi. `/health` worker slotlari va
pool’ning `size/idle/max_size` qiymatlarini ham qaytaradi.

## Keyingi bosqichlar

- media group uchun optimallashtirilgan yuborish;
- monitoring va alertlar;
- yanada to‘liq integration testlar;
- downloader adapterlarini alohida provider interfeysiga ajratish.

AlwaysData’ga joylashtirish bo‘yicha batafsil ko‘rsatma: [DEPLOY_ALWAYSDATA.md](DEPLOY_ALWAYSDATA.md)
