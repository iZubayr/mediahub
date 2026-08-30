# Tekshiruv — 2026-08-31

- `python -m pytest -q`: **185 passed**. Testlar mahalliy `.env` va haqiqiy
  cookie/tokenlarni o‘qimaydi.
- `python -m pip check`: bog‘liqlik xatolari yo‘q.
- `python -m compileall -q app`, `git diff --check`, `bash -n deploy.sh`: o‘tdi.
- Telegram `getMe` ishladi. Webhook sozlanmagan; polling ishga tushirilmadi,
  ishlab turgan botga xalaqit berilmadi va Telegram’ga test xabari yuborilmadi.
- Postgres `SELECT 1` va navbat jadvali mavjudligi tekshirildi; baza
  ma’lumotlari o‘zgartirilmadi.
- Mahalliy cookie yo‘li tuzatildi. Faylda muddati tugamagan `sessionid` bor;
  cookie qiymatlari natijaga chiqarilmadi, fayl o‘zgartirilmadi.
- Haqiqiy [Instagram test Reel](https://www.instagram.com/reel/Chunk8-jurw/)
  yuklab olindi va MP4 fayli to‘liq dekodlandi: H.264, 5 soniya, 1.86 MB.
  Vaqtinchalik fayllar tekshiruvdan keyin o‘chirildi.
- Generatsiya qilingan H.264/AAC va VP9/Opus videolar tekshirildi: natija
  H.264/AAC MP4, ovoz va davomiylik saqlangan, `moov` video ma’lumotidan
  oldinda (`faststart`). Bo‘sh, buzilgan, noto‘liq, HTML va limitdan katta
  fayllar yuborilmaydi.
- Story rasm/video, aniq ID bo‘yicha tanlash, barcha faol storylar, admin
  ruxsati, navbatdagi ruxsatni qayta tekshirish, cookie xatolari va ikkala
  extractor mahalliy testlarda tekshirildi.

## Cheklovlar

Jonli `instagram` akkaunti story sinovida Instagram web extractor uchun
login talabi, Instaloader uchun `429` cheklovi qaytdi. Shuning uchun story
Instagram’dan Telegram’gacha jonli tasdiqlanmadi. Amaldagi story havolasi va
Instagram qabul qiladigan cookie sessiyasi bilan yana tekshirish kerak;
cookie faylidagi kelajakdagi muddat sessiya bekor qilinmaganini kafolatlamaydi.

Serverga deploy yoki ishlab turgan botni restart qilish bajarilmadi.
Serverda FFmpeg/ffprobe va serverga mos cookie yo‘li kerak.

## Telefonda qotadigan Reel — Da7QuGHMIRa

Foydalanuvchi bergan [Reel](https://www.instagram.com/reel/Da7QuGHMIRa/)
aynan yuklab tekshirildi. Instagram bu tekshiruvda H.264 High Level 3.1,
B-kadrli 720×1280/30 fps video va HE-AAC ovoz berdi. Avvalgi kod faqat
`h264` va `yuv420p` ni tekshirgan, natijada ushbu profil va HE-AAC ovoz
o‘zgarmasdan qolgan. Endi telefonlar uchun konservativ profil ishlatiladi.

Tayyor mahalliy fayl: `artifacts/Da7QuGHMIRa-mobile.mp4`.

| Xususiyat | Yangi natija |
| --- | --- |
| Video | H.264 Constrained Baseline, Level 3.1 |
| B-kadrlar | 0 |
| O‘lcham va tezlik | 720×1280, 30 fps |
| Kadrlar | 1318 |
| Ovoz | AAC-LC, 48 kHz, stereo |
| Davomiylik | 43.954 soniya |
| Hajm | 14.23 MiB |
| MP4 boshlanishi | `moov` bloki `mdat` dan oldin |
| PTS/DTS | Ikkalasi ham izchil o‘sadi; eng katta kadr oralig‘i 33.334 ms |
| Harakat tekshiruvi | Har soniyadan olingan 44 kadrning hash qiymatlari turlicha |

H.264 High yoki HE-AAC mavjudligi o‘z-o‘zidan telefon nosozligining qat’iy
isboti emas; zamonaviy telefonlar ko‘pincha ularni qo‘llaydi. Telegram oldin
yuborgan fayl boshqa Instagram variantidan olingan bo‘lishi ham mumkin.
Tayyor video to‘liq dasturiy dekodlandi, ammo foydalanuvchining aniq
telefonida hali sinov o‘tkazilmadi. Yakuniy tasdiq — tayyor faylni o‘sha
telefonda ochish. Diagnostika media fayllari `artifacts/` ichida, Git’dan
chiqarilgan.
