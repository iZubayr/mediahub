# Maxfiylik va ma’lumotlarni saqlash

MediaHub foydalanuvchilar yuborgan Instagram havolalaridan shaxsiy yuklash
tarixi tuzmaydi. Admin foydalanuvchini kuzatuv ro‘yxatiga qo‘shishi, uning
havolalarini arxivlashi yoki tarixini ko‘rishi uchun funksiya yo‘q.

2026-10-26 dagi o‘zgarish ushbu eski funksiyani olib tashlaydi. Yangilanish
ishga tushganda `mediahub_download_history` va `mediahub_watched_users`
jadvallari ulardagi mavjud yozuvlar bilan birga o‘chiriladi. O‘chirilgan
arxivdan zaxira nusxa yoki yangi nusxa yaratilmaydi. Eski admin tugmalari
kuzatuvni qayta yoqa olmaydi. O‘zgarish foydalanuvchi maxfiyligini saqlash
va keraksiz ma’lumot yig‘ishni to‘xtatish uchun kiritilgan.

## Qaysi ma’lumotlar nima uchun ishlatiladi?

- **Yuklash va tiklash navbati:** so‘rov bajarilayotgan paytda havola,
  Telegram foydalanuvchi/chat/xabar identifikatorlari kerak bo‘ladi.
  Yakunlangan vazifa navbatdan o‘chiriladi. Baza javobi uzilib qolsa,
  qabul qilingan ishni takrorlamaslik uchun tasodifiy UUID va qabul qilish
  vaqti alohida saqlanadi. Bu yozuvda havola yoki foydalanuvchi ID’si yo‘q.
  U 15 daqiqadan keyingi navbatdagi tozalashda o‘chiriladi.
- **Maxsus ulashish havolalari** faqat botning shaxsiy chatida ishlaydi.
  Bot har safar Instagram aynan shu to‘liq havolaga akkauntsiz kirishga
  ruxsat berishini tekshiradi. U holda videoni bevosita Telegramga yuklaydi.
  Havola tagyozuvga qo‘shilmaydi, audio qidiruviga berilmaydi. Fayl ID’si
  va manba ma’lumoti umumiy keshga yozilmaydi.
- **Webhook:** xabar bajarilguncha vaqtinchalik saqlanadi. Ishlov berilgach
  yoki uzilgan ish tiklashga belgilanganida to‘liq xabar payload’i tozalanadi.
  Takroriy yetkazishni aniqlash uchun update identifikatori/statusi ikki
  kunlik tozalash oynasida saqlanishi mumkin.
- **Texnik media keshi:** qayta yuklamaslik uchun havolaga tegishli Telegram
  fayl identifikatori va media metama’lumotlari saqlanishi mumkin. Unda
  foydalanuvchining yuklash tarixi yoki kuzatuv ro‘yxati yo‘q. Kesh muddati
  konfiguratsiyaga bog‘liq; muddati o‘tgan yozuvlar tozalashda olib tashlanadi.
- **Reel musiqasini avtomatik aniqlash** ruxsatli audio to‘plami ulanib,
  musiqa sozlamalari yoqilganda ishlaydi. Shaxsiy chatdagi ochiq Reel uchun
  Shazam qisqa audio parchasining raqamli izini oladi. Avvalgi mos natija
  keshda bo‘lsa, aniqlash so‘rovi takrorlanmaydi. Telegram fayl
  identifikatoridan foydalanishdan oldin bot to‘plamdagi faylni qaytadan
  tekshiradi. Olib tashlangan faylning eski nusxasi shu yo‘l bilan yuborilmaydi.
- **Hisob va limitlar:** Telegram ID, ko‘rinadigan ism/username, faollik,
  bloklanganlik va limit hisoblagichlari statistika, spamdan himoya va
  admin yuboradigan umumiy xabarlar uchun saqlanadi. Havola arxivi bilan
  birlashtirilmaydi. «Hech qanday shaxsiy ma’lumot saqlanmaydi» degan da’vo
  qilinmaydi.
- **Diagnostika:** dastur havolalarni retry/fallback loglariga yozmaydi.
  Texnik xato turi, vaqt, job/update identifikatorlari kabi diagnostika
  yozuvlari qolishi mumkin.

Media olishda Instagram va sozlangan public media provayderlari, qo‘shiq
aniqlashda Shazam, to‘liq audio olishda YouTube, yuborishda Telegram qatnashadi.
Ularning ma’lumot saqlash tartibi MediaHub tomonidan boshqarilmaydi.

Joriy bazadan arxivni o‘chirish avval yuborilgan Telegram xabarlarini,
oldingi eksportlarni, tarixiy server loglarini yoki hosting provayderining
avtomatik zaxira nusxalarini avtomatik ravishda o‘chirmaydi. Operator eski
nusxalarning alohida saqlash/tozalash tartibini ham boshqarishi kerak.
