# GitHub Actions orqali yangilash

Birinchi Rust o‘rnatishi [AlwaysData yo‘riqnomasida](ALWAYSDATA.md). GitHub Actions Linux binarini runner’da yig‘adi. Kam xotirali hostingda kompilyatsiya talab qilinmaydi.

- GitHub Secrets ichida `SSH_HOST`, `SSH_USER`, `SSH_PRIVATE_KEY` ni sozlang.
- Serverdagi `.env.deploy` yoki GitHub Secrets’da `ALWAYSDATA_ACCOUNT`, `ALWAYSDATA_API_TOKEN`, `ALWAYSDATA_SITE_ID` ni belgilang. Eski Service uchun `ALWAYSDATA_SERVICE_ID` ham qabul qilinadi. Site ustun turadi.
- `./bin/mediahub check-deploy` sozlamalarni lokal tekshiradi. `restart` buyrug‘i AlwaysData API orqali nishon va ishga tushirish buyrug‘ini tekshirib, xizmatni qayta ishga tushiradi.

`main` branch’iga yuborilgan o‘zgarishlar format, Clippy, FFmpeg va PostgreSQL sinovlaridan o‘tadi. Push va pull request faqat test va build bajaradi. Jonli yangilash uchun dastlabki sozlash tugagach, GitHub Actions ichida **Run workflow** ni tanlang: branch **main**, **deploy_to_alwaysdata** yoqilgan. Shundagina workflow tayyor faylni `.runtime/mediahub-<SHA>` yo‘liga uzatadi. Serverdagi skript Git tarixi va ishchi katalogni tekshiradi, fast-forward qiladi, sozlamalarni tekshiradi va yangi binarni joylaydi. Avvalgi dastur `bin/mediahub.previous` da qoladi. `verify` tashqi health manzili va Telegram webhook holatini tekshiradi.

Tiklash kerak bo‘lsa, avval `bin/mediahub.previous check` orqali eski binar mosligini tekshiring. Uni vaqtinchalik fayl orqali `bin/mediahub` o‘rniga qo‘ying va saytni qayta ishga tushiring. Bu amal PostgreSQL’dagi o‘zgarishlarni qaytarmaydi.
