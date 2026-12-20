# MediaHub

Instagram postlari, Reels, karusel va faol storislarni Telegram orqali yuboradigan Rust boti. Webhook, PostgreSQL navbati, admin paneli, inline rejim, yuklash va musiqa aniqlash bitta `mediahub` dasturida ishlaydi.

## Ishga tushirish

Rust 1.100, PostgreSQL, `yt-dlp` 2026.08.19 yoki yangiroq, FFmpeg va FFprobe kerak. Instagram uchun `curl_cffi` mavjud bo‘lgan yt-dlp distributivini tanlang. Loyihaning o‘ziga Python muhiti kerak bo‘lmaydi.

1. [.env.example](.env.example) asosida `.env` tayyorlang. `TELEGRAM_BOT_TOKEN`, `DATABASE_URL`, `PUBLIC_BASE_URL`, `TELEGRAM_WEBHOOK_SECRET` va adminlar uchun `ADMIN_IDS` ni belgilang. Webhook siri 16–256 ta harf, raqam, pastki chiziq yoki defisdan iborat bo‘lsin.
2. Linux’da `bash install-yt-dlp.sh` tekshirilgan binar faylni `bin/` ga joylaydi. Windows’da `yt-dlp_win.zip` arxivini `bin/windows/` ga oching yoki `bin/yt-dlp.exe` ni qo‘ying. `YT_DLP_BINARY` orqali aniq fayl yo‘lini ham berish mumkin. FFmpeg va FFprobe uchun PATH yoki aniq fayl yo‘lini ko‘rsating.
3. HTTPS proksini `WEBHOOK_HOST` va `WEBHOOK_PORT` ga ulang. U webhook, `/health`, `/live` va `/inline/media/` yo‘llarini uzatishi kerak.
4. Loyiha katalogida quyidagi buyruqlarni bajaring.

```sh
cargo build --release --locked
./target/release/mediahub check
./target/release/mediahub serve
```

Windows’da dastur `target\release\mediahub.exe`. `check` konfiguratsiya, tashqi vositalar va yoqilgan sessiya faylini oflayn tekshiradi. `serve` jadval va funksiyalarni tayyorlaydi, Telegram menyusi va webhook’ni ro‘yxatdan o‘tkazadi. Bir token uchun bitta xizmat ishlating. Migratsiyadan avval bazaning zaxira nusxasini oling va [maxfiylik hujjatini](PRIVACY.md) ko‘ring.

Kiri’da sozlamalarni `kiri compose config --quiet` bilan tekshiring. Kiri xizmati ishlayotganida `kiri compose up -d --build` bazani va botni ishga tushiradi. Konteynerga cookie faylini kerak bo‘lsagina faqat o‘qish huquqi bilan alohida ulang. AlwaysData uchun [joylashtirish qo‘llanmasi](ALWAYSDATA.md) mavjud.

## Kompyuterga video yuklash

Windows paketida `Yuklash.cmd` ni ochib, Instagram havolasini kiriting. Dastur MP4 fayllarini `Videolar` papkasiga saqlaydi. Buyruq satrida boshqa papkani tanlash mumkin.

```powershell
.\mediahub.exe download "https://www.instagram.com/reel/Da7QuGHMIRa/" ".\Videolar"
```

`download`, `probe` va `probe-bench` uchun Telegram tokeni, PostgreSQL yoki Instagram sessiyasi talab qilinmaydi. Yuklash Instagram anonim foydalanuvchiga ochgan videolar bilan ishlaydi. Karuselda har bir videoning asl tartib raqami fayl nomiga qo‘shiladi. Mavjud fayllar saqlanadi.

## Storis va yosh cheklovi

| Sozlama | Vazifasi |
| --- | --- |
| `STORY_ANONYMOUS_PROVIDER=insnoop` | Ochiq storislarni InSnoop orqali tekshiradi. Profil nomi xizmatga yuboriladi. Standart qiymat. |
| `STORY_ANONYMOUS_PROVIDER=instagram` | Ochiq profilni Instagram orqali sessiyasiz tekshiradi. |
| `STORY_ANONYMOUS_PROVIDER=storysaver` | Profil nomini StorySaver xizmatiga yuboradi. Bu ixtiyoriy tashqi xizmat. |
| `STORY_ANONYMOUS_PROVIDER=disabled` | Ochiq storislarni qidirishni o‘chiradi. |
| `INSTAGRAM_STORY_COOKIES_ENABLED=true` | Adminning shaxsiy chatida storis uchun ruxsatli sessiyadan foydalanadi. |
| `INSTAGRAM_RESTRICTED_COOKIES_ENABLED=true` | Instagram yoshni tasdiqlash yoki login talab qilganida shu adminning shaxsiy chatida qayta tekshiradi. |

Ikkala sessiya rejimi ham dastlab o‘chiq. Ularni ishlatish uchun `ADMIN_IDS` va `INSTAGRAM_COOKIES_FILE` kerak. Fayl Netscape formatida bo‘lishi, haqiqiy `sessionid` va Instagram tasdiqlagan kirish huquqiga ega akkauntga tegishli bo‘lishi kerak. `check` sessiyaning serverda bekor qilinganini aniqlay olmaydi. Sessiya hech qachon guruh, inline so‘rov, boshqa foydalanuvchi, uchinchi tomon yoki CDN’ga berilmaydi. Yopiq profil va yaqin do‘stlar uchun belgilangan storislar rad etiladi.

`/stories/ism/ID/` faqat shu elementni qaytaradi. `/stories/ism/` esa faol elementlarni tartib bilan oladi. Profil nomi, ID va muddati tekshiriladi. Storis 24 soatdan keyin yoki Instagram belgilagan ertaroq muddatda eskiradi. Instagram va tashqi xizmatlar anonim so‘rovni cheklashi mumkin.

## Botdan foydalanish

- Bir xabarda bir nechta Instagram havolasini yuborish mumkin. Takrorlari ajratiladi. Asl xabar barcha havolalar muvaffaqiyatli yuborilganda o‘chiriladi.
- Shaxsiy chatda video ostidagi **Video audiosi** MP3 tayyorlaydi. **Find music** 12 soniyalik ovozdan Rust’da raqamli iz yaratib, Shazam orqali qo‘shiqni aniqlaydi. Kerak bo‘lsa keyingi 12 soniya ham tekshiriladi. To‘liq qo‘shiq yoqilganida yt-dlp orqali YouTube’dan ijrochi va nomi mos audio qidiriladi. Yuklash imkoni bo‘lmasa, topilgan nom ko‘rsatiladi.
- **Inline** rejimi uchun BotFather’da inline so‘rovlarni yoqing. Boshqa chatda bot username’i va havolani yozing. Vaqtinchalik manzil 120 soniya yoki storisning qolgan muddatigacha amal qiladi.
- `/admin` shaxsiy chatda statistika, majburiy obuna, matnlar, limitlar va umumiy xabar yuborishni boshqaradi. `/cancel` tahrirlashni bekor qiladi.

Bot tekshirilgan, hajmi 20 MB gacha bo‘lgan ochiq MP4 videolarni Telegram’ga CDN manzili orqali yuboradi. Telegram manzilni HTTP 400 bilan rad etsa yoki hajm kattaroq bo‘lsa, fayl oqim orqali uzatiladi. Bir xil videoni bir vaqtda so‘ragan chatlar uchun bot Telegram tasdiqlagan fayl ID’sini keshdan oladi. Audio ishlovi vaqtinchalik fayllardan foydalanadi. Javob uzilib qolsa, bot takroriy yuborishdan saqlanadi. PostgreSQL’da tugagan update matni tozalanadi va job navbatdan olib tashlanadi.

## Tekshirish

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
TEST_DATABASE_URL=postgres://user:password@localhost/mediahub_test cargo test --locked -- --include-ignored
```

Sinovlar uchun FFmpeg va FFprobe `PATH` orqali topilishi kerak. Oddiy `cargo test --locked` 1059 ta sinovni bajaradi. Oxirgi buyruq qolgan 287 ta PostgreSQL sinovini ham qo‘shib, jami 1346 ta testni bajaradi. Buning uchun alohida test bazasi va sxema yaratish huquqi kerak. Integratsion testlar tasodifiy nomli sxemalar va mahalliy Telegram API serveridan foydalanadi.

[Sinovlar hisoboti](TESTS.md) Python’dagi 1312 ta natijani, Rustga qo‘shilgan testlarni va alohida guruhlarni qanday ishga tushirishni ko‘rsatadi.

`mediahub probe <Instagram-URL>` ochiq havolani tekshiradi, CDN’dan kichik bo‘lak so‘raydi va media turi, HTTP holati hamda audio mavjudligini chiqaradi. U Telegram’ga hech narsa yubormaydi va admin sessiyasidan foydalanmaydi. `mediahub verify` joylashtirilgan versiya hamda Telegram webhook manzilini solishtiradi.
