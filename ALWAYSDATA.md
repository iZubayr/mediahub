# AlwaysData’da MediaHub

1. Alohida PostgreSQL bazasi va obyekt yaratish huquqiga ega foydalanuvchi tayyorlang. Avvalgi bazani yangilashdan oldin nusxa oling. [Maxfiylik qoidalarini](PRIVACY.md) tekshiring.
2. Loyiha katalogini `/home/zubayr/mediahub` qilib sozlang. Boshqa hisobda GitHub workflow, `deploy.sh` va ish katalogi yo‘llarini moslang.
3. [.env.example](.env.example) bo‘yicha `.env` yarating. `WEBHOOK_HOST=::` va platforma bergan `WEBHOOK_PORT` ni kiriting. PostgreSQL URL’iga hosting talab qiladigan TLS parametrlarini qo‘shing. `FFMPEG_BINARY` va `FFPROBE_BINARY` Linux uchun ishlaydigan bajariluvchi fayllarga ishora qilsin.
4. Linux x86-64 uchun tayyorlangan Rust binarini `bin/mediahub` ga o‘rnating. `bash install-yt-dlp.sh bin` yt-dlp faylining SHA-256 qiymatini tekshiradi. Har ikkala dastur bajarish huquqiga ega bo‘lsin.
5. `./bin/mediahub check` ni ishga tushiring. Birinchi o‘tishda eski xizmatni to‘xtating. **Web → Sites → User program** ish katalogini loyiha katalogiga va buyruqni `./bin/mediahub serve` ga almashtiring. Bitta token uchun ikki jarayonni parallel qoldirmang.
6. Saytni ishga tushirib `./bin/mediahub verify` orqali webhook, baza va build versiyasini tekshiring.

[CI orqali yangilash](DEPLOY_ALWAYSDATA.md) uchun birinchi o‘tishdan keyin sayt buyrug‘i shu holatda qolishi kerak.
